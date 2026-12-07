"""Search a caller-scoped document snapshot against a content-addressed vector index.

A vector is stored under the SHA-256 of the text it embeds, so one collection serves every scope, draft and
published version of a corpus: equal text is embedded once, changed text adds a vector beside the old one, and
two callers can never overwrite each other's vectors. Callers filter which documents a search may see; the index
only answers "what is this text's vector".
"""

from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
import re
from threading import Lock
import time
from typing import Literal
import weakref

from ihub_core import (Embedder, InvalidRequestError, ProviderError, ResponseFormatError, VectorRecord,
                       VectorStore)

log = logging.getLogger(__name__)
_STOP = {"a", "an", "and", "the", "for", "of", "to", "in", "is", "with", "me", "this", "that"}

# Embedding input is cut to this many characters (about 2,000 tokens). The fingerprint still covers the full text.
MAX_EMBED_CHARS = 8000
# Index at most this many texts, and this many characters (about 100,000 tokens), per provider call.
INDEX_BATCH = 256
INDEX_BATCH_CHARS = 400_000
# Write vectors at least this often (in records) during a pass, which also bounds what is held in memory.
CHECKPOINT_RECORDS = 2048
# Shown when a search had documents without a vector and was bounded from embedding them itself.
PENDING_WARNING = "Search index is still building; some definitions were matched by words only."


@dataclass(frozen=True)
class Document:
    id: str
    label: str
    text: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.text)


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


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


@dataclass
class IndexResult:
    """What one indexing pass did. `skipped` holds fingerprints the provider refused to embed one by one."""
    documents: int = 0
    present: int = 0
    embedded: int = 0
    skipped: list[str] = field(default_factory=list)


def terms(text: str) -> set[str]:
    return set(_tokens(text))


def _tokens(text: str):
    for token in re.findall(r"[^\W_]+", text.lower()):
        if token not in _STOP:
            yield token.rstrip("s") if len(token) > 4 else token


class _Bounded:
    """A small thread-safe LRU map."""

    def __init__(self, size: int):
        self.size, self.items, self.lock = size, OrderedDict(), Lock()

    def get(self, key):
        with self.lock:
            value = self.items.get(key)
            if value is not None:
                self.items.move_to_end(key)
            return value

    def put(self, key, value):
        with self.lock:
            self.items[key] = value
            self.items.move_to_end(key)
            while len(self.items) > self.size:
                self.items.popitem(last=False)


# Term counts of recently searched texts, keyed by fingerprint: keyword scoring stops re-tokenising the corpus.
_term_counts = _Bounded(32768)


def _counts(doc: Document) -> Counter:
    key = doc.fingerprint
    counts = _term_counts.get(key)
    if counts is None:
        counts = Counter(_tokens(doc.text))
        _term_counts.put(key, counts)
    return counts


def lexical_scores(documents: Sequence[Document], query: str) -> dict[str, float]:
    query_terms = terms(query)
    counts = [_counts(d) for d in documents]
    containing = Counter(term for count in counts for term in count.keys() & query_terms)
    scores = {}
    for doc, count in zip(documents, counts):
        matched = count.keys() & query_terms
        if not matched:
            continue
        label = terms(doc.label)
        score = sum((1 + math.log(count[t])) * math.log(1 + len(documents) / containing[t]) + 2 * (t in label)
                    for t in sorted(matched))
        if score:
            scores[doc.id] = score
    return scores


def reciprocal_rank_fusion(*rankings: Mapping[str, float], weights: Sequence[float] | None = None) -> dict[str, float]:
    fused = {}
    for scores, weight in zip(rankings, weights or [1] * len(rankings)):
        for rank, key in enumerate(sorted(scores, key=lambda k: (-scores[k], k)), 1):
            fused[key] = fused.get(key, 0) + weight / (60 + rank)
    return fused


def collection_name(namespace: str, model_id: str) -> str:
    identity = json.dumps([namespace, model_id], ensure_ascii=False).encode()
    return "retrieval-" + hashlib.sha256(identity).hexdigest()


def _stored(store: VectorStore, collection: str) -> set[str] | None:
    try:
        return set(store.ids(collection))
    except KeyError:
        return None


def missing(documents: Sequence[Document], *, embedder: Embedder, store: VectorStore, namespace: str) -> list[Document]:
    """Documents whose text has no vector yet, one per distinct text."""
    present = _stored(store, collection_name(namespace, embedder.model_id)) or set()
    wanted = {}
    for doc in documents:
        if doc.fingerprint not in present:
            wanted.setdefault(doc.fingerprint, doc)
    return list(wanted.values())


def index_documents(documents: Sequence[Document], *, embedder: Embedder, store: VectorStore, namespace: str,
                    batch: int = INDEX_BATCH, checkpoint_s: float = 10, skip: set[str] | frozenset = frozenset(),
                    on_progress: Callable[[IndexResult], None] | None = None,
                    should_stop: Callable[[], bool] | None = None) -> IndexResult:
    """Embed every text that has no vector yet. Texts in `skip` are left out.

    Texts go to the provider in batches of at most `batch` texts and `INDEX_BATCH_CHARS` characters. Vectors are
    written every `checkpoint_s` seconds or `CHECKPOINT_RECORDS` vectors, and when the pass ends, also when it
    fails, so a later pass resumes where this one stopped. A batch the provider rejects as invalid is split until
    the text at fault is found; that text is reported in `skipped` and the rest are indexed. Rate limits, timeouts,
    outages and authentication failures stop the pass and propagate."""
    collection = collection_name(namespace, embedder.model_id)
    stored = _stored(store, collection)
    ensured = stored is not None
    texts = {}
    for doc in documents:
        texts.setdefault(doc.fingerprint, doc)
    todo = [d for key, d in texts.items() if key not in (stored or ()) and key not in skip]
    result = IndexResult(documents=len(texts), present=len(texts.keys() & (stored or set())))
    pending: list[VectorRecord] = []
    last = time.monotonic()

    def flush():
        nonlocal pending, last
        if pending:
            store.upsert(collection, pending)
            pending, last = [], time.monotonic()

    def embed(docs: list[Document]):
        nonlocal ensured
        try:
            vectors = embedder.embed([d.text[:MAX_EMBED_CHARS] for d in docs], purpose="document").vectors
            if len(vectors) != len(docs):
                raise ResponseFormatError("Embedding count differs from document count")
        except (InvalidRequestError, ResponseFormatError):
            if len(docs) == 1:
                result.skipped.append(docs[0].fingerprint)
                return
            middle = len(docs) // 2
            embed(docs[:middle])
            embed(docs[middle:])
            return
        if not ensured:
            store.ensure_collection(collection, len(vectors[0]), "cosine", embedder.model_id)
            ensured = True
        pending.extend(VectorRecord(d.fingerprint, v) for d, v in zip(docs, vectors))
        result.embedded += len(docs)

    size = max(1, min(batch, embedder.max_batch_size))
    batches, current, chars = [], [], 0
    for doc in todo:
        length = min(len(doc.text), MAX_EMBED_CHARS)
        if current and (len(current) >= size or chars + length > INDEX_BATCH_CHARS):
            batches.append(current)
            current, chars = [], 0
        current.append(doc)
        chars += length
    if current:
        batches.append(current)
    try:
        for docs in batches:
            if should_stop and should_stop():
                break
            embed(docs)
            if time.monotonic() - last >= checkpoint_s or len(pending) >= CHECKPOINT_RECORDS:
                flush()
            if on_progress:
                on_progress(result)
    finally:
        flush()
    return result


def prune(keep: set[str], *, embedder: Embedder, store: VectorStore, namespace: str) -> int:
    """Delete vectors whose text is not in `keep` (fingerprints). Returns how many were removed."""
    collection = collection_name(namespace, embedder.model_id)
    stale = sorted((_stored(store, collection) or set()) - keep)
    if stale:
        store.delete(collection, stale)
    return len(stale)


# Recent query vectors per embedder: the searches of one request, and repeated questions, embed a query once.
_query_vectors: "weakref.WeakKeyDictionary[Embedder, _Bounded]" = weakref.WeakKeyDictionary()
_query_lock = Lock()


def _query_vector(embedder: Embedder, query: str) -> tuple[float, ...]:
    try:
        with _query_lock:
            cache = _query_vectors.setdefault(embedder, _Bounded(64))
    except TypeError:  # An embedder that cannot be weakly referenced is not cached.
        cache = None
    if cache is not None and (vector := cache.get(query)) is not None:
        return vector
    probes = embedder.embed([query[:MAX_EMBED_CHARS]], purpose="query").vectors
    if len(probes) != 1 or not probes[0]:
        raise ResponseFormatError("Expected one query vector")
    if cache is not None:
        cache.put(query, probes[0])
    return probes[0]


def _similar(vector, documents, collection, store) -> dict[str, float]:
    """Cosine score of each document whose text has a vector."""
    by_text = {hit.id: hit.score for hit in store.query(collection, vector, store.count(collection))}
    return {d.id: by_text[d.fingerprint] for d in documents if d.fingerprint in by_text}


def dense_scores(documents: Sequence[Document], query: str, *, embedder: Embedder, store: VectorStore,
                 namespace: str, inline: int | None = None, anchor: Document | None = None
                 ) -> tuple[dict[str, float], dict[str, float], int]:
    """Vector scores for the query and, with `anchor`, for similarity to that document's vector.

    Texts without a vector are embedded first when there are at most `inline` of them (no bound when None).
    Returns (query scores, anchor scores, number of documents still without a vector)."""
    collection = collection_name(namespace, embedder.model_id)
    probe = _query_vector(embedder, query)
    absent = missing(documents, embedder=embedder, store=store, namespace=namespace)
    if absent and (inline is None or len(absent) <= inline):
        index_documents(absent, embedder=embedder, store=store, namespace=namespace)
        absent = missing(absent, embedder=embedder, store=store, namespace=namespace)
    if _stored(store, collection) is None:
        return {}, {}, len(absent)
    scores = _similar(probe, documents, collection, store)
    near = {}
    if anchor is not None:
        stored = store.get(collection, [anchor.fingerprint])
        if stored:
            near = _similar(stored[0].vector, [d for d in documents if d.id != anchor.id], collection, store)
    return scores, near, len({d.fingerprint for d in absent})


def search(documents: Sequence[Document], query: str, *, namespace: str = "default", limit: int = 8,
           embedder: Embedder | None = None, store: VectorStore | None = None, inline: int | None = None,
           anchor: str | None = None, anchor_weight: float = .5) -> SearchResult:
    """Rank documents for a query. With `anchor` (a document ID), documents like that one also rank higher."""
    if not terms(query):
        return SearchResult()
    if len(documents) != len({d.id for d in documents}):
        raise ValueError("Document IDs must be unique within a search scope")
    focus = next((d for d in documents if d.id == anchor), None) if anchor else None
    lexical = lexical_scores(documents, query)
    semantic, near, warnings = {}, {}, ()
    if embedder is not None and store is not None:
        try:
            semantic, near, pending = dense_scores(documents, query, embedder=embedder, store=store,
                                                   namespace=namespace, inline=inline, anchor=focus)
            if pending:
                warnings = (PENDING_WARNING,)
        except (ProviderError, ValueError, OSError) as exc:
            log.warning("Dense retrieval failed; using lexical search", exc_info=True)
            warnings = (f"Embedding retrieval unavailable ({type(exc).__name__}); used lexical search.",)
    rankings, weights = [lexical, {k: v for k, v in semantic.items() if v > 0.15}], [1, 1]
    if focus is not None:
        like = {k: v for k, v in near.items() if v > 0.15} if near else {
            k: v for k, v in lexical_scores(documents, focus.label).items() if k != focus.id}
        rankings.append(like)
        weights.append(anchor_weight)
    fused = reciprocal_rank_fusion(*rankings, weights=weights)
    best = sorted(fused, key=lambda key: (-fused[key], key))[:max(0, limit)]
    hits = tuple(Hit(key, fused[key], lexical.get(key, 0), semantic.get(key, 0)) for key in best)
    return SearchResult(hits, "hybrid" if semantic else "lexical", warnings)
