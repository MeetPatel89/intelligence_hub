"""Search a caller-scoped document snapshot against a content-addressed vector index.

A vector is stored under the SHA-256 of the text it embeds, so one collection serves every scope, draft and
published version of a corpus: equal text is embedded once, changed text adds a vector beside the old one, and
two callers can never overwrite each other's vectors. Callers filter which documents a search may see; the index
only answers "what is this text's vector".

Documents are indexed once as a `Corpus` and searched many times through a `Scope` (the documents one search may
see). Words are matched and ranked by SQLite FTS5, held in memory: its tokenizer and Porter stemmer read the
documents and the query (`words`), and its BM25 ranks what matches. A search reads the postings of its own words
and asks the vector store for the nearest texts, so its work grows with what matches, not with the corpus.
"""

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
import hashlib
import heapq
import itertools
import json
import logging
import math
import os
import queue
import sqlite3
from threading import Lock
import time
from typing import Literal
import weakref

from ihub_core import (Embedder, InvalidRequestError, ProviderError, ResponseFormatError, VectorRecord,
                       VectorStore)

from .analysis import STOP_WORDS as STOP_WORDS, asked as asked, indexed, spelled as spelled, terms as terms

# The index is given text `analysis` has already read: it splits on spaces and keeps each word as it is.
TOKENIZER = "unicode61"


def match(text: str) -> str:
    """The FTS5 query for a text: any of its terms (`analysis.asked`). Empty when no word is left."""
    return " OR ".join(f'"{term}"' for term in asked(text))

log = logging.getLogger(__name__)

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
# What a word counts for by where a document holds it. In what the document says and in the example questions
# it answers, FTS5's BM25 scores it, with these weights. In what the document is called it counts the same
# whatever the word and however long the name: `NAME_WEIGHT` times what one occurrence of a word no other
# document has scores in a text of usual length (`Corpus.rarest`).
#
# BM25 is not used for names. It scales a match down by how long its text is, with a strength FTS5 fixes, so
# beside its card the name of a table of a thousand columns counted for an eighth of a usual one. And it weighs
# a word by how few names hold it, which says nothing of what a question is about: "licenses for producer X"
# went to Producers because more names hold "license".
#
# The sample catalogs' tests pass alike with the name at 1, 2 and 4. These values give the right dataset its
# widest lead over the next one on the licensing sample's questions; the package guide has the numbers.
NAME_WEIGHT, BODY_WEIGHT, EXAMPLE_WEIGHT = 1.0, 1.0, 2.0
READERS = 4
# SQLite's `memdb` VFS lets several connections read one in-memory database. Before 3.36 a corpus has one.
_SHARED = sqlite3.sqlite_version_info >= (3, 36)
_serial = itertools.count(1)


@dataclass(frozen=True)
class Document:
    """A text to find. `text` is what an embedding reads and what the vector is stored under.

    `parts` says how words find it: (what the document is called, what it says, example questions it answers),
    each weighted on its own. Left out, the label and the text."""
    id: str
    label: str
    text: str
    parts: tuple[str, str, str] | None = None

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


def _close(connections: list[sqlite3.Connection]) -> None:
    for conn in connections:
        conn.close()


def _matches(words: int, where: str = "") -> str:
    """(id, score) of the documents matching the question: a row for each of its words that is in what a
    document is called, and one for a match in what it says or its examples. FTS5's bm25 is lower for a better
    match; a score is higher."""
    named = "".join(f"SELECT rowid AS id, :named AS score FROM names WHERE names MATCH :w{n}{where} UNION ALL "
                    for n in range(words))
    return (f"{named}SELECT rowid, -bm25(cards, {BODY_WEIGHT!r}, {EXAMPLE_WEIGHT!r}) FROM cards "
            f"WHERE cards MATCH :asked{where}")


# Ranked rows as one value, "id:score id:score".
_ANSWER = "SELECT group_concat(id || ':' || printf('%!.17g', score), ' ') FROM (SELECT id, sum(score) AS score FROM ("


def _read(answer: str | None) -> list[tuple[float, int]]:
    """(score, document number) of each row of an `_ANSWER`."""
    return [(float(score), int(rowid) - 1) for rowid, _, score in (row.partition(":") for row in (answer or "").split())]


class Corpus:
    """Documents indexed for search: FTS5 tables in memory, with each document's label and text fingerprint.

    Build one per document set and share it: it is never changed. A document is known by its number, its place
    in the order given. A word's rarity is counted over the whole corpus, whatever part of it a search may see."""

    def __init__(self, documents: Iterable[Document]):
        self.ids: list[str] = []
        self.labels: list[str] = []
        self.texts: list[str] = []
        self.fingerprints: list[str] = []
        self._numbers: dict[str, int] = {}
        self._by_text: dict[str, list[int]] | None = None
        self._lock = Lock()
        names, cards = [], []
        for doc in documents:
            number = len(self.ids)
            if self._numbers.setdefault(doc.id, number) != number:
                raise ValueError("Document IDs must be unique within a search scope")
            self.ids.append(doc.id)
            self.labels.append(doc.label)
            self.texts.append(doc.text)
            self.fingerprints.append(doc.fingerprint)
            name, body, examples = doc.parts or (doc.label, doc.text, "")
            names.append((number + 1, indexed(name)))
            cards.append((number + 1, indexed(body), indexed(examples)))
        self._uri = f"file:/ihub-corpus-{os.getpid()}-{next(_serial)}?vfs=memdb" if _SHARED else ":memory:"
        self._connections: list[sqlite3.Connection] = []
        self._idle: "queue.LifoQueue[sqlite3.Connection]" = queue.LifoQueue()
        weakref.finalize(self, _close, self._connections)
        conn = self._connect()
        conn.execute("BEGIN")
        conn.execute(f"CREATE VIRTUAL TABLE names USING fts5(name, tokenize='{TOKENIZER}')")
        conn.execute(f"CREATE VIRTUAL TABLE cards USING fts5(body, examples, tokenize='{TOKENIZER}')")
        conn.executemany("INSERT INTO names(rowid, name) VALUES (?, ?)", names)
        conn.executemany("INSERT INTO cards(rowid, body, examples) VALUES (?, ?, ?)", cards)
        conn.execute("COMMIT")
        self._idle.put(conn)
        # What one occurrence of a word that a single document holds scores in a text of usual length: BM25's
        # greatest rarity for a corpus of this size.
        self.rarest = math.log((len(self.ids) + 0.5) / 1.5) if len(self.ids) > 1 else 1.0

    def _asked(self, asked: str) -> dict:
        """The parameters of a statement of `_matches`: the query, each of its words, and what a name counts."""
        words = asked.split(" OR ")
        return {"asked": asked, "named": NAME_WEIGHT * self.rarest, **{f"w{n}": word for n, word in enumerate(words)}}

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._uri, uri=True, check_same_thread=False, isolation_level=None)
        self._connections.append(conn)
        return conn

    @contextmanager
    def _reader(self):
        """A connection for one search. A corpus opens up to `READERS`, so searches run side by side."""
        try:
            conn = self._idle.get_nowait()
        except queue.Empty:
            with self._lock:
                conn = self._connect() if _SHARED and len(self._connections) < READERS else None
            if conn is None:
                conn = self._idle.get()
        try:
            yield conn
        finally:
            self._idle.put(conn)

    def ranked(self, asked: str, marks: bytes | bytearray | None = None,
               window: int | None = None) -> list[tuple[float, int]]:
        """(score, number) of the marked documents that match an FTS5 query (`words.match`): the best `window`,
        or every one. A higher score is a better match. Of documents that score the same at the edge of the
        window, those given first are kept.

        The statement filters, ranks and cuts, and answers in one row: a search then holds the interpreter for
        one call instead of one per document, which is what lets searches run side by side."""
        if not asked or (window is not None and window <= 0):
            return []
        marked = "" if marks is None else " AND substr(:marks, rowid, 1) <> x'00'"
        given = self._asked(asked)
        with self._reader() as conn:
            found = conn.execute(
                _ANSWER + _matches(len(given) - 2, marked) + ") GROUP BY id ORDER BY score DESC, id LIMIT :window)",
                {**given, "window": -1 if window is None else window,
                 **({} if marks is None else {"marks": bytes(marks)})}).fetchone()[0]
        return _read(found)

    def scores(self, asked: str, numbers: Iterable[int]) -> dict[int, float]:
        """The score of each of these documents that matches the query."""
        found: dict[int, float] = {}
        wanted = [number + 1 for number in numbers]
        given = self._asked(asked) if asked else {}
        with self._reader() as conn:
            for start in range(0, len(wanted) if asked else 0, 400):
                some = {f"r{n}": rowid for n, rowid in enumerate(wanted[start:start + 400])}
                among = f" AND rowid IN ({','.join(':' + name for name in some)})"
                found.update((number, score) for score, number in _read(conn.execute(
                    _ANSWER + _matches(len(given) - 2, among) + ") GROUP BY id)", {**given, **some}).fetchone()[0]))
        return found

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
    remembers which of its texts the vector store lacks, so a later search does not ask about all of them.
    Marks decide what a search returns, not how a word is weighted: that is the corpus's own count."""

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


def _best(scope: Scope, asked: str, window: int | None) -> dict[str, float]:
    """Word score by document ID of the documents in scope that match, the `window` best or all, ties by ID.

    Each corpus ranks its own documents, with its own count of how rare a word is, and the scores are merged."""
    scored = [(-score, corpus.ids[number]) for corpus, marks in scope.parts
              for score, number in corpus.ranked(asked, marks, window)]
    return {key: -score for score, key in (sorted(scored) if window is None else heapq.nsmallest(window, scored))}


def lexical_scores(documents: "Sequence[Document] | Corpus | Scope", query: str) -> dict[str, float]:
    """Word score of every document that holds a word of the query."""
    return _best(_scope(documents), match(query), None)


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
    asked = match(query)
    if not asked:
        return SearchResult()
    scope = _scope(documents)
    limit = max(0, limit)
    window = max(RANK_WINDOW, 4 * limit) if window is None else window
    focus = scope.find(anchor) if anchor else None
    lexical = _best(scope, asked, window)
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
            like = _best(scope, match(focus[0].labels[focus[1]]), window + 1)
            like.pop(anchor, None)
        rankings.append(like)
        weights.append(anchor_weight)
    fused = reciprocal_rank_fusion(*rankings, weights=weights)
    best = sorted(fused, key=lambda key: (-fused[key], key))[:limit]
    # A hit that one ranking brought in may lie below the other ranking's window: its own scores are read for it.
    placed = {key: scope.find(key) for key in best}
    words = {key: lexical[key] for key in best if key in lexical}
    for corpus, _ in scope.parts:
        below = [placed[key][1] for key in best if key not in lexical and placed[key][0] is corpus]
        if below:
            words.update((corpus.ids[number], score) for number, score in corpus.scores(asked, below).items())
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
    hits = tuple(Hit(key, fused[key], words.get(key, 0), vectors.get(key, 0)) for key in best)
    return SearchResult(hits, "hybrid" if semantic else "lexical", warnings)


def _part(scope: Scope, corpus: Corpus) -> int:
    return next(position for position, (part, _) in enumerate(scope.parts) if part is corpus)
