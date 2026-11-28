"""Search a complete, caller-scoped document snapshot."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Literal

from ihub_core import Embedder, ProviderError, ResponseFormatError, VectorRecord, VectorStore

_STOP = {"a", "an", "and", "the", "for", "of", "to", "in", "is", "with", "me", "this", "that"}


@dataclass(frozen=True)
class Document:
    id: str
    label: str
    text: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


@dataclass(frozen=True)
class Hit:
    id: str
    score: float
    lexical_score: float
    vector_score: float


@dataclass(frozen=True)
class SearchResult:
    hits: tuple[Hit, ...] = ()
    mode: Literal["lexical", "hybrid"] = "lexical"
    warnings: tuple[str, ...] = ()


def terms(text: str) -> set[str]:
    return set(_tokens(text))


def _tokens(text: str):
    for token in re.findall(r"[^\W_]+", text.lower()):
        if token not in _STOP:
            yield token.rstrip("s") if len(token) > 4 else token


def lexical_scores(documents: Sequence[Document], query: str) -> dict[str, float]:
    query_terms = terms(query)
    counts = [Counter(_tokens(d.text)) for d in documents]
    containing = Counter(term for count in counts for term in count.keys() & query_terms)
    scores = {}
    for doc, count in zip(documents, counts):
        label = terms(doc.label)
        score = sum((1 + math.log(count[t])) * math.log(1 + len(documents) / containing[t]) + 2 * (t in label)
                    for t in sorted(count.keys() & query_terms))
        if score:
            scores[doc.id] = score
    return scores


def reciprocal_rank_fusion(*rankings: Mapping[str, float]) -> dict[str, float]:
    fused = {}
    for scores in rankings:
        for rank, key in enumerate(sorted(scores, key=lambda k: (-scores[k], k)), 1):
            fused[key] = fused.get(key, 0) + 1 / (60 + rank)
    return fused


def collection_name(namespace: str, model_id: str) -> str:
    identity = json.dumps([namespace, model_id], ensure_ascii=False).encode()
    return "retrieval-" + hashlib.sha256(identity).hexdigest()


def sync_index(documents: Sequence[Document], *, embedder: Embedder, store: VectorStore,
               collection: str, dimensions: int) -> dict[str, str]:
    """Synchronize the authoritative scope; each successful wire batch is checkpointed."""
    store.ensure_collection(collection, dimensions, "cosine", embedder.model_id)
    previous = {r.id: r.metadata.get("fingerprint") for r in store.get(collection)}
    expected = {d.id: d.fingerprint for d in documents}
    changed = [d for d in documents if expected[d.id] != previous.get(d.id)]
    size = embedder.max_batch_size
    for start in range(0, len(changed), size):
        batch = changed[start:start + size]
        vectors = embedder.embed([d.text for d in batch], purpose="document").vectors
        if len(batch) != len(vectors):
            raise ResponseFormatError("Embedding count differs from document count")
        store.upsert(collection, [VectorRecord(d.id, v, {"fingerprint": expected[d.id]})
                                  for d, v in zip(batch, vectors)])
    removed = previous.keys() - expected.keys()
    if removed:
        store.delete(collection, sorted(removed))
    return expected


def dense_scores(documents: Sequence[Document], query: str, *, embedder: Embedder, store: VectorStore,
                 namespace: str) -> dict[str, float]:
    collection = collection_name(namespace, embedder.model_id)
    if not documents:
        try:
            records = store.get(collection)
        except KeyError:
            return {}
        store.delete(collection, [r.id for r in records])
        return {}
    probes = embedder.embed([query], purpose="query").vectors
    if len(probes) != 1 or not probes[0]:
        raise ResponseFormatError("Expected one query vector")
    expected = sync_index(documents, embedder=embedder, store=store, collection=collection, dimensions=len(probes[0]))
    hits = store.query(collection, probes[0], len(documents))
    scores = {hit.id: hit.score for hit in hits if hit.id in expected and
              hit.metadata.get("fingerprint") == expected[hit.id]}
    if scores.keys() != expected.keys():
        # Another draft updated this scope during the search. Never score its snapshot as ours.
        raise ValueError("Vector collection changed during search")
    return scores


def search(documents: Sequence[Document], query: str, *, namespace: str = "default", limit: int = 8,
           embedder: Embedder | None = None, store: VectorStore | None = None) -> SearchResult:
    if not terms(query):
        return SearchResult()
    if len(documents) != len({d.id for d in documents}):
        raise ValueError("Document IDs must be unique within a search scope")
    lexical = lexical_scores(documents, query)
    semantic, warnings = {}, ()
    if embedder is not None and store is not None:
        try:
            semantic = dense_scores(documents, query, embedder=embedder, store=store, namespace=namespace)
        except (ProviderError, ValueError, OSError):
            warnings = ("Embedding retrieval unavailable; used lexical search.",)
    fused = reciprocal_rank_fusion(lexical, {k: v for k, v in semantic.items() if v > 0.15})
    best = sorted(fused, key=lambda key: (-fused[key], key))[:max(0, limit)]
    hits = tuple(Hit(key, fused[key], lexical.get(key, 0), semantic.get(key, 0)) for key in best)
    return SearchResult(hits, "hybrid" if semantic else "lexical", warnings)
