"""Search a caller-scoped document snapshot against a content-addressed vector index.

A vector is stored under the SHA-256 of the text it embeds, so one collection serves every scope, draft and
published version of a corpus: equal text is embedded once, changed text adds a vector beside the old one, and
two callers can never overwrite each other's vectors. Callers filter which documents a search may see; the index
only answers "what is this text's vector".

Documents are indexed once as a `Corpus` (terms to the documents that hold them) and searched many times through a
`Scope` (the documents one search may see). A search reads the postings of its own terms and asks the vector
store for the nearest texts, so its work grows with what matches, not with the corpus.
"""

from array import array
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
import hashlib
import heapq
import json
import logging
import math
import re
import sys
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
# Each ranking (words, vectors, likeness to the anchor) gives the fusion its best documents, this many or four
# times the result limit. A document below that in a ranking gets nothing from it.
RANK_WINDOW = 200
# A scope asks the store about all of its texts again after this long; between, only about those it found absent.
ABSENT_RECHECK_S = 300


@dataclass(frozen=True)
class Document:
    id: str
    label: str
    text: str

    @cached_property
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


# Term counts of recently indexed texts, keyed by fingerprint: a corpus that differs from the last one by a few
# texts (a draft after an edit) is indexed without tokenising the rest again.
_term_counts = _Bounded(32768)


def _counts(key: str, text: str) -> tuple[tuple[str, ...], array]:
    counts = _term_counts.get(key)
    if counts is None:
        counted = Counter(_tokens(text))
        counts = (tuple(sys.intern(term) for term in counted), array("I", counted.values()))
        _term_counts.put(key, counts)
    return counts


class Corpus:
    """Documents indexed for search: each term's documents and counts, label terms and text fingerprints.

    Build one per document set and share it: it is never changed. A document is known by its number, its place
    in the order given."""

    def __init__(self, documents: Iterable[Document]):
        self.ids: list[str] = []
        self.labels: list[str] = []
        self.texts: list[str] = []
        self.fingerprints: list[str] = []
        self._numbers: dict[str, int] = {}
        self._postings: dict[str, tuple[array, array]] = {}
        self._labelled: dict[str, set[int]] = {}
        self._by_text: dict[str, list[int]] | None = None
        self._lock = Lock()
        for doc in documents:
            number = len(self.ids)
            if self._numbers.setdefault(doc.id, number) != number:
                raise ValueError("Document IDs must be unique within a search scope")
            self.ids.append(doc.id)
            self.labels.append(doc.label)
            self.texts.append(doc.text)
            self.fingerprints.append(doc.fingerprint)
            for term, count in zip(*_counts(doc.fingerprint, doc.text)):
                posting = self._postings.get(term)
                if posting is None:
                    posting = self._postings[term] = (array("I"), array("I"))
                posting[0].append(number)
                posting[1].append(count)
            for term in terms(doc.label):
                self._labelled.setdefault(term, set()).add(number)

    def __len__(self) -> int:
        return len(self.ids)

    def number(self, doc_id: str) -> int | None:
        return self._numbers.get(doc_id)

    def document(self, number: int) -> Document:
        doc = Document(self.ids[number], self.labels[number], self.texts[number])
        doc.__dict__["fingerprint"] = self.fingerprints[number]  # already known: not hashed again
        return doc

    def documents(self) -> Iterator[Document]:
        return (self.document(number) for number in range(len(self.ids)))

    def with_text(self, key: str) -> Sequence[int]:
        """Numbers of the documents whose text has this fingerprint."""
        with self._lock:
            if self._by_text is None:
                found: dict[str, list[int]] = {}
                for number, text in enumerate(self.fingerprints):
                    found.setdefault(text, []).append(number)
                self._by_text = found
        return self._by_text.get(key, ())


class Scope:
    """The documents one search may see: some corpora, each whole or with a mark per document.

    A part is a `Corpus`, or `(corpus, marks)` where `marks` is a bytes-like with one byte per document, nonzero
    for the documents in scope. Document IDs must not repeat between parts. Keep a scope with its corpora: it
    remembers which of its texts the vector store lacks, so a later search does not ask about all of them."""

    def __init__(self, *parts: "Corpus | tuple[Corpus, bytes | bytearray | None]"):
        self.parts: list[tuple[Corpus, bytes | bytearray | None]] = []
        for part in parts:
            corpus, marks = part if isinstance(part, tuple) else (part, None)
            if marks is not None and len(marks) != len(corpus):
                raise ValueError("A scope needs one mark per document")
            self.parts.append((corpus, marks))
        self.size = sum(len(corpus) if marks is None else len(marks) - marks.count(0) for corpus, marks in self.parts)
        self._texts: frozenset[str] | None = None
        self._absent: "weakref.WeakKeyDictionary[object, dict[str, tuple[float, int, frozenset[str]]]]" = (
            weakref.WeakKeyDictionary())
        self._lock = Lock()

    def find(self, doc_id: str) -> tuple[Corpus, int] | None:
        """The corpus and number of a document in scope."""
        for corpus, marks in self.parts:
            number = corpus.number(doc_id)
            if number is not None and (marks is None or marks[number]):
                return corpus, number
        return None

    @property
    def texts(self) -> frozenset[str]:
        """Fingerprints of the texts in scope."""
        with self._lock:
            if self._texts is None:
                self._texts = frozenset(
                    text for corpus, marks in self.parts for number, text in enumerate(corpus.fingerprints)
                    if marks is None or marks[number])
            return self._texts

    def holders(self, key: str) -> Iterator[tuple[Corpus, int]]:
        """The documents in scope whose text has this fingerprint."""
        for corpus, marks in self.parts:
            for number in corpus.with_text(key):
                if marks is None or marks[number]:
                    yield corpus, number

    def absent(self, store: VectorStore, collection: str) -> frozenset[str]:
        """Texts in scope that have no vector. All of them are asked about the first time, when the collection
        has shrunk (a reset or a prune) and every `ABSENT_RECHECK_S`; otherwise only those found absent before."""
        try:
            count = store.count(collection)
        except KeyError:
            return self.texts
        try:
            with self._lock:
                known = self._absent.setdefault(store, {}).get(collection)
        except TypeError:  # A store that cannot be weakly referenced is asked about everything each time.
            return frozenset(self.texts - store.has(collection, self.texts))
        now = time.monotonic()
        if known is None or count < known[1] or now - known[0] >= ABSENT_RECHECK_S:
            checked, absent = now, frozenset(self.texts - store.has(collection, self.texts))
        else:
            checked, absent = known[0], known[2] and frozenset(known[2] - store.has(collection, known[2]))
        with self._lock:
            self._absent.setdefault(store, {})[collection] = (checked, count, absent)
        return absent


def _scope(documents: "Sequence[Document] | Corpus | Scope") -> Scope:
    if isinstance(documents, Scope):
        return documents
    return Scope(documents if isinstance(documents, Corpus) else Corpus(documents))


def _matched(scope: Scope, query_terms: set[str]) -> list[dict[int, float]]:
    """Word score of each document in scope that holds a query term, by number, for each part of the scope.

    Term frequency is damped, a term counts for more the fewer documents in scope hold it, and a term of the
    document's label adds two. Only the postings of the query's terms are read."""
    scores: list[dict[int, float]] = [{} for _ in scope.parts]
    damped: dict[int, float] = {}
    for term in sorted(query_terms):  # in one order, so a document's score is summed the same way every time
        found, containing = [], 0
        for position, (corpus, marks) in enumerate(scope.parts):
            posting = corpus._postings.get(term)
            if posting is None:
                continue
            pairs = list(zip(*posting)) if marks is None else [(n, c) for n, c in zip(*posting) if marks[n]]
            if pairs:
                found.append((position, pairs, corpus._labelled.get(term, ())))
                containing += len(pairs)
        if not containing:
            continue
        rarity = math.log(1 + scope.size / containing)
        for position, pairs, labelled in found:
            part = scores[position]
            for number, count in pairs:
                weight = damped.get(count)
                if weight is None:
                    weight = damped[count] = 1 + math.log(count)
                part[number] = part.get(number, 0) + (weight * rarity + 2 * (number in labelled))
    return scores


def _best(scope: Scope, scores: list[dict[int, float]], window: int) -> dict[str, float]:
    """The `window` highest scores by document ID, ties by ID."""
    scored = ((-score, corpus.ids[number]) for (corpus, _), part in zip(scope.parts, scores)
              for number, score in part.items())
    return {key: -score for score, key in heapq.nsmallest(max(0, window), scored)}


def lexical_scores(documents: "Sequence[Document] | Corpus | Scope", query: str) -> dict[str, float]:
    """Word score of every document that holds a term of the query."""
    scope = _scope(documents)
    return {corpus.ids[number]: score for (corpus, _), part in zip(scope.parts, _matched(scope, terms(query)))
            for number, score in part.items()}


def reciprocal_rank_fusion(*rankings: Mapping[str, float], weights: Sequence[float] | None = None) -> dict[str, float]:
    fused = {}
    for scores, weight in zip(rankings, weights or [1] * len(rankings)):
        for rank, key in enumerate(sorted(scores, key=lambda k: (-scores[k], k)), 1):
            fused[key] = fused.get(key, 0) + weight / (60 + rank)
    return fused


def collection_name(namespace: str, model_id: str) -> str:
    identity = json.dumps([namespace, model_id], ensure_ascii=False).encode()
    return "retrieval-" + hashlib.sha256(identity).hexdigest()


def _present(store: VectorStore, collection: str, keys) -> set[str] | None:
    """Which of these fingerprints have a vector; None when the collection does not exist yet."""
    try:
        return store.has(collection, keys)
    except KeyError:
        return None


def missing(documents: Iterable[Document], *, embedder: Embedder, store: VectorStore, namespace: str) -> list[Document]:
    """Documents whose text has no vector yet, one per distinct text."""
    wanted = {}
    for doc in documents:
        wanted.setdefault(doc.fingerprint, doc)
    present = _present(store, collection_name(namespace, embedder.model_id), wanted.keys()) or set()
    return [doc for key, doc in wanted.items() if key not in present]


def index_documents(documents: Iterable[Document], *, embedder: Embedder, store: VectorStore, namespace: str,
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
    texts = {}
    for doc in documents:
        texts.setdefault(doc.fingerprint, doc)
    stored = _present(store, collection, texts.keys())  # asked about these texts: the collection is not listed
    ensured = stored is not None
    todo = [d for key, d in texts.items() if key not in (stored or ()) and key not in skip]
    result = IndexResult(documents=len(texts), present=len(stored or ()))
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
    try:
        stale = sorted(set(store.ids(collection)) - keep)
    except KeyError:
        return 0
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


def _nearest(vector, scope: Scope, collection: str, store: VectorStore, window: int) -> dict[str, float]:
    """Cosine score, by document ID, of the documents in scope whose texts are the `window` nearest to a vector.

    The collection also holds texts of other scopes. When the scope is a small share of it, the store ranks the
    scope's texts only. Otherwise it is asked for the nearest texts of the whole collection, and for more of them
    until enough are in scope: the work follows what is asked for, not what is stored."""
    texts, total = scope.texts, store.count(collection)
    if not texts or not total or window <= 0:
        return {}
    if len(texts) <= window or len(texts) ** 2 <= window * total:
        hits = store.query(collection, vector, window, ids=texts)
    else:
        k = 2 * window
        while True:
            found = store.query(collection, vector, k)
            hits = [hit for hit in found if hit.id in texts]
            if len(hits) >= window or len(found) < k or k >= total:
                break
            k = min(4 * k, total)
    return {corpus.ids[number]: hit.score for hit in hits[:window] for corpus, number in scope.holders(hit.id)}


def _dense(scope: Scope, query: str, *, embedder: Embedder, store: VectorStore, namespace: str, inline: int | None,
           window: int, anchor: tuple[Corpus, int] | None):
    """Vector scores for the query and, with `anchor`, for likeness to that document's vector.

    Texts without a vector are embedded first when there are at most `inline` of them (no bound when None).
    Returns (query scores, anchor scores, number of texts still without a vector, the query's vector or None
    when nothing is stored)."""
    collection = collection_name(namespace, embedder.model_id)
    probe = _query_vector(embedder, query)
    absent = scope.absent(store, collection)
    if absent and (inline is None or len(absent) <= inline):
        holders = sorted((_part(scope, corpus), number) for key in absent for corpus, number in scope.holders(key))
        index_documents((scope.parts[position][0].document(number) for position, number in holders),
                        embedder=embedder, store=store, namespace=namespace)
        absent = scope.absent(store, collection)
    try:
        scores = _nearest(probe, scope, collection, store, window)
    except KeyError:  # nothing has been stored yet
        return {}, {}, len(absent), None
    near = {}
    if anchor is not None:
        corpus, number = anchor
        stored = store.get(collection, [corpus.fingerprints[number]])
        if stored:
            near = _nearest(stored[0].vector, scope, collection, store, window + 1)
            near.pop(corpus.ids[number], None)
    return scores, near, len(absent), probe


def search(documents: "Sequence[Document] | Corpus | Scope", query: str, *, namespace: str = "default",
           limit: int = 8, embedder: Embedder | None = None, store: VectorStore | None = None,
           inline: int | None = None, anchor: str | None = None, anchor_weight: float = .5,
           window: int | None = None) -> SearchResult:
    """Rank documents for a query. With `anchor` (a document ID), documents like that one also rank higher.

    `documents` is a list of documents, or a `Corpus` or `Scope` built once and searched many times. Each ranking
    gives the fusion its best `window` documents (`RANK_WINDOW`, or four times `limit` when that is more)."""
    query_terms = terms(query)
    if not query_terms:
        return SearchResult()
    scope = _scope(documents)
    limit = max(0, limit)
    window = max(RANK_WINDOW, 4 * limit) if window is None else window
    focus = scope.find(anchor) if anchor else None
    matched = _matched(scope, query_terms)
    lexical = _best(scope, matched, window)
    semantic, near, warnings, probe = {}, {}, (), None
    if embedder is not None and store is not None:
        try:
            semantic, near, pending, probe = _dense(scope, query, embedder=embedder, store=store, namespace=namespace,
                                                    inline=inline, window=window, anchor=focus)
            if pending:
                warnings = (PENDING_WARNING,)
        except (ProviderError, ValueError, OSError) as exc:
            log.warning("Dense retrieval failed; using lexical search", exc_info=True)
            warnings = (f"Embedding retrieval unavailable ({type(exc).__name__}); used lexical search.",)
    rankings, weights = [lexical, {k: v for k, v in semantic.items() if v > 0.15}], [1, 1]
    if focus is not None:
        if near:
            like = {k: v for k, v in near.items() if v > 0.15}
        else:  # Without vectors, the words of the anchor's label stand in for its vector.
            like = _best(scope, _matched(scope, terms(focus[0].labels[focus[1]])), window + 1)
            like.pop(anchor, None)
        rankings.append(like)
        weights.append(anchor_weight)
    fused = reciprocal_rank_fusion(*rankings, weights=weights)
    best = sorted(fused, key=lambda key: (-fused[key], key))[:limit]
    # A hit that one ranking brought in may lie below the other ranking's window: its own scores are read for it.
    placed = {key: scope.find(key) for key in best}
    words = {key: lexical[key] if key in lexical else matched[_part(scope, placed[key][0])].get(placed[key][1], 0)
             for key in best}
    vectors = {key: semantic[key] for key in best if key in semantic}
    unscored = {placed[key][0].fingerprints[placed[key][1]] for key in best if key not in semantic}
    if probe is not None and unscored:
        try:
            collection = collection_name(namespace, embedder.model_id)
            by_text = {hit.id: hit.score for hit in store.query(collection, probe, len(unscored), ids=unscored)}
            vectors.update({key: by_text[text] for key in best if key not in semantic
                            and (text := placed[key][0].fingerprints[placed[key][1]]) in by_text})
        except (KeyError, ValueError, OSError):
            log.warning("Vector scores of the hits could not be read", exc_info=True)
    hits = tuple(Hit(key, fused[key], words[key], vectors.get(key, 0)) for key in best)
    return SearchResult(hits, "hybrid" if semantic else "lexical", warnings)


def _part(scope: Scope, corpus: Corpus) -> int:
    return next(position for position, (part, _) in enumerate(scope.parts) if part is corpus)
