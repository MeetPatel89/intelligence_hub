"""Search a caller-scoped document snapshot against content-addressed word and vector indexes.

A vector is stored under the SHA-256 of the text it embeds, so one collection serves every scope, draft and
published version of a corpus: equal text is embedded once, changed text adds a vector beside the old one, and
two callers can never overwrite each other's vectors. Words are kept the same way: a `TextIndex` (SQLite FTS5
here, `Fts5Index`; a PostgreSQL or SQL Server full-text index elsewhere) holds each distinct text once, under a
digest of what it is called, what it says and its example questions. Callers filter which documents a search
may see; the indexes only answer "which texts hold this word" and "what is this text's vector".

Documents are listed once as a `Corpus` and searched many times through a `Scope` (the documents one search may
see). `analysis` reads documents and questions into words, the same way for both and on every database. The
word index offers, for each word of a question, the texts that hold it; `ranking` scores those with BM25F.
A search's work grows with what matches, not with the corpus.
"""

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
import hashlib
import heapq
import json
import logging
from threading import Lock
import time
from typing import Literal
import weakref

from ihub_core import (Embedder, InvalidRequestError, ProviderError, ResponseFormatError, TextIndex, TextRecord,
                       TextStatistics, VectorRecord, VectorStore)

from . import ranking, spelling
from .analysis import STOP_WORDS as STOP_WORDS, asked as asked, indexed, spelled as spelled, terms as terms
from .fts5 import BATCH, Fts5Index as Fts5Index
from .memory import MemoryIndex as MemoryIndex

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
# Shown when more texts than `READ_LIMIT` were not in the word index yet, so a search left them out.
WORDS_PENDING_WARNING = "Search index is still building; some definitions were not searched yet."
# Each ranking (words, vectors, likeness to the anchor) gives the fusion its best documents, this many or four
# times the result limit. A document below that in a ranking gets nothing from it.
RANK_WINDOW = 200
# Reciprocal rank fusion: a document at place `rank` of a ranking gets `weight / (FUSION_K + rank)` from it, and
# its fused score is the sum over the rankings (Cormack, Clarke and Buettcher, 2009). The constant keeps the
# first few places from outweighing agreement between rankings.
FUSION_K = 60
# A vector ranking keeps only texts whose cosine with the query (or the anchor) is above this: nearly every
# text is a little like any question, and those would otherwise each get a share of the fusion.
VECTOR_FLOOR = 0.15
# A scope asks the store about all of its texts again after this long; between, only about those it found absent.
ABSENT_RECHECK_S = 300
# For each word of a question the word index offers this many texts, its own best first. A word that more
# texts hold is cut there by the index's rank; every other word brings all of its texts.
WORD_CANDIDATES = 200
# A search writes up to this many texts the word index lacks itself, when an indexer does the rest (`inline`).
INLINE_WORDS = 256
# Texts are written to the word index this many at a time.
WORD_BATCH = 256
# Texts the index lacks, or has not finished indexing, are matched by reading them here, up to this many.
READ_LIMIT = 2000
# Read texts kept for scoring, by their total length in characters.
_READ_CHARS = 48_000_000
# The share of a word's candidates that must be in the scope searched before the index is asked for more: a
# few texts of drafts among a word's best do not cost a second statement.
ENOUGH = 0.9
# For a word of the question that no text holds, the index offers this many words spelt like it.
NEAR_WORDS = 16
# How many unknown words of one question are looked up, the first ones asked: each is a statement to the index,
# and a long question about something the catalog does not hold has many.
CORRECTED_WORDS = 4
# What a word counts for when it stands in for a misspelt word of the question.
CORRECTED = 0.7
# Part of every word key: change it when `analysis` reads a text differently, and every text is indexed anew.
ANALYSIS = "1"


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

    @cached_property
    def searched(self) -> tuple[str, str, str]:
        """(what the document is called, what it says, its example questions), as words find it."""
        return self.parts or (self.label, self.text, "")

    @cached_property
    def word_key(self) -> str:
        return word_key(self.searched)


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def word_key(parts: tuple[str, str, str]) -> str:
    """What a text is kept under in a word index: a digest of its three parts and of how they are read."""
    return hashlib.sha256("\x00".join((ANALYSIS, *parts)).encode()).hexdigest()


@dataclass(frozen=True)
class Hit:
    id: str
    score: float
    lexical_score: float
    vector_score: float


@dataclass(frozen=True)
class Term:
    """A word of the question as the word ranking searched it."""
    written: str  # the word as the question wrote it
    term: str  # what the index was asked for: the word's stem, or the index's word in place of a misspelling
    corrected: bool  # `term` stands in for a misspelt word
    weight: float  # what the term counts for: 1, or `CORRECTED` in place of a misspelt word
    holders: int  # texts of the index that hold the term
    rarity: float  # weight times BM25's rarity of the term: the most one text can score by it


@dataclass(frozen=True)
class WordMatch:
    """A document of the word ranking, with what its BM25F score is made of."""
    id: str
    score: float
    lengths: tuple[int, int, int]  # words in its names, body and examples
    counts: Mapping[str, tuple[int, int, int]]  # for each term it holds, how often in its names, body and examples


@dataclass(frozen=True)
class Ranked:
    """A document of a vector ranking, or of the ranking by likeness to an anchor."""
    id: str
    score: float  # cosine of its text's vector with the query's (or the anchor's); a word score by the anchor's label
    kept: bool  # whether the fusion counts it: a cosine must be above `VECTOR_FLOOR`


@dataclass(frozen=True)
class Fused:
    """A document as reciprocal rank fusion scored it."""
    id: str
    score: float  # the sum of `shares`
    ranks: tuple[int | None, ...]  # its place in each ranking of `Stages.rankings`, None where it is not
    shares: tuple[float, ...]  # what each ranking gave it: weight / (FUSION_K + rank), 0 where it is not


@dataclass(frozen=True)
class Stages:
    """What each stage of one search produced (`search(..., explain=True)`). Each ranking holds at most the
    `window` documents it gave the fusion, so this is bounded whatever the corpus holds."""
    query: str
    scope: int  # documents the search could see
    window: int  # how many of its best documents each ranking gives the fusion
    limit: int  # hits asked for
    terms: tuple[Term, ...]  # the question's words, in its order, as searched
    documents: int  # texts the word index holds: N of the rarity
    lengths: tuple[float, float, float]  # average words in the names, body and examples of the texts that have them
    words: tuple[WordMatch, ...]  # the word ranking, best first
    unindexed: int  # texts in scope the word index lacked when the search began
    written: int  # of those, texts this search wrote to the word index itself
    vectors: tuple[Ranked, ...]  # the vector ranking, best first, those under the floor included
    collection: str | None  # the vector collection searched, None without an embedder
    probe: tuple[float, ...] | None  # the query's vector
    embedded: int  # texts in scope this search embedded itself
    unembedded: int  # texts in scope still without a vector, which the vector ranking could not find
    vector_error: str | None  # why there is no vector ranking, when embedding failed
    anchor: str | None  # the document the search was anchored on
    anchor_by: Literal["vectors", "words"] | None  # how likeness to it was measured
    like: tuple[Ranked, ...]  # the ranking by likeness to the anchor, best first
    rankings: tuple[str, ...]  # the rankings fused, in order: "words", "vectors", and "anchor" with one
    weights: tuple[float, ...]  # each ranking's weight in the fusion
    fused: tuple[Fused, ...]  # every document a ranking gave the fusion, best first: the hits are the first


@dataclass(frozen=True)
class SearchResult:
    hits: tuple[Hit, ...] = ()
    mode: Literal["lexical", "hybrid"] = "lexical"
    warnings: tuple[str, ...] = ()
    # Texts in scope that the word index did not hold when the search began. The search wrote or read them.
    unindexed: int = 0
    # (a word as the question wrote it, the term of the index searched in its place) for each misspelt word.
    corrections: tuple[tuple[str, str], ...] = ()
    # What each stage produced, when the search was asked to explain itself.
    stages: Stages | None = None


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


class _Read:
    """Texts as the word index holds them (`TextRecord`), by word key: the most recently used, up to a total
    length. Reading a text is the costly part of scoring it, and a text is read the same way every time."""

    def __init__(self, chars: int):
        self.chars, self.held, self.items, self.lock = chars, 0, OrderedDict(), Lock()

    def get(self, key: str, parts: tuple[str, str, str]) -> TextRecord:
        with self.lock:
            record = self.items.get(key)
            if record is not None:
                self.items.move_to_end(key)
                return record
        record = TextRecord(key, *(indexed(part) for part in parts))
        size = len(record.names) + len(record.body) + len(record.examples)
        with self.lock:
            if key not in self.items:
                self.items[key] = record
                self.held += size
                while self.held > self.chars and len(self.items) > 1:
                    _, old = self.items.popitem(last=False)
                    self.held -= len(old.names) + len(old.body) + len(old.examples)
        return record


_read = _Read(_READ_CHARS)


def record(document: Document) -> TextRecord:
    """A document as a word index holds it."""
    return _read.get(document.word_key, document.searched)


class Corpus:
    """Documents listed for search, with each one's label, text fingerprint and word key.

    Build one per document set and share it: it is never changed. A document is known by its number, its place
    in the order given."""

    def __init__(self, documents: Iterable[Document]):
        self.ids: list[str] = []
        self.labels: list[str] = []
        self.texts: list[str] = []
        self.fingerprints: list[str] = []
        self.parts: list[tuple[str, str, str]] = []
        self._numbers: dict[str, int] = {}
        self._by_text: dict[str, list[int]] | None = None
        self._word_keys: list[str] | None = None
        self._by_words: dict[str, list[int]] | None = None
        self._lock = Lock()
        for doc in documents:
            number = len(self.ids)
            if self._numbers.setdefault(doc.id, number) != number:
                raise ValueError("Document IDs must be unique within a search scope")
            self.ids.append(doc.id)
            self.labels.append(doc.label)
            self.texts.append(doc.text)
            self.fingerprints.append(doc.fingerprint)
            self.parts.append(doc.searched)

    def __len__(self) -> int:
        return len(self.ids)

    def number(self, doc_id: str) -> int | None:
        return self._numbers.get(doc_id)

    def document(self, number: int) -> Document:
        doc = Document(self.ids[number], self.labels[number], self.texts[number], self.parts[number])
        doc.__dict__["fingerprint"] = self.fingerprints[number]  # already known: not hashed again
        if self._word_keys is not None:
            doc.__dict__["word_key"] = self._word_keys[number]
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

    @property
    def word_keys(self) -> list[str]:
        """Each document's word key, computed when words are first searched."""
        with self._lock:
            if self._word_keys is None:
                self._word_keys = [word_key(parts) for parts in self.parts]
                found: dict[str, list[int]] = {}
                for number, key in enumerate(self._word_keys):
                    found.setdefault(key, []).append(number)
                self._by_words = found
            return self._word_keys

    def with_words(self, key: str) -> Sequence[int]:
        """Numbers of the documents kept under this word key."""
        self.word_keys
        return self._by_words.get(key, ())

    def record(self, number: int) -> TextRecord:
        return _read.get(self.word_keys[number], self.parts[number])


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
        self._words: frozenset[str] | None = None
        self._unindexed: "weakref.WeakKeyDictionary[_Held, tuple[int, float, frozenset[str]]]" = (
            weakref.WeakKeyDictionary())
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

    @property
    def words(self) -> frozenset[str]:
        """Word keys of the texts in scope."""
        with self._lock:
            found = self._words
        if found is None:
            found = frozenset(key for corpus, marks in self.parts for number, key in enumerate(corpus.word_keys)
                              if marks is None or marks[number])
            with self._lock:
                self._words = found
        return found

    def worded(self, key: str) -> Iterator[tuple[Corpus, int]]:
        """The documents in scope kept under this word key."""
        for corpus, marks in self.parts:
            for number in corpus.with_words(key):
                if marks is None or marks[number]:
                    yield corpus, number

    def records(self, keys: Iterable[str]) -> Iterator[TextRecord]:
        """The texts of these word keys as a word index holds them."""
        for key in keys:
            holder = next(self.worded(key), None)
            if holder is not None:
                yield holder[0].record(holder[1])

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


class _Held:
    """Which texts a word index is known to hold, for every scope of this process.

    A text is kept under a digest of itself, so once the index holds a key it holds it until a prune or a
    reset. A scope is therefore asked about once: after that only the keys found missing are asked about, and
    while more than `READ_LIMIT` are missing (a first build) no more often than every `RECHECK_S`. Everything
    is asked again when the index has shrunk, after `forget` (a prune here) and every `ABSENT_RECHECK_S` (a
    prune by another process)."""
    RECHECK_S = 5.0

    def __init__(self):
        self.keys: set[str] = set()
        self.version, self.count, self.checked, self.lock = 0, 0, time.monotonic(), Lock()

    def forget(self) -> None:
        with self.lock:
            self.keys, self.version, self.checked = set(), self.version + 1, time.monotonic()

    def dropped(self, keys: Iterable[str]) -> None:
        """These keys were deleted from the index here. The others it is known to hold, it still holds."""
        gone = set(keys)
        with self.lock:
            self.keys -= gone
            self.count, self.version = max(0, self.count - len(gone)), self.version + 1

    def lacking(self, index: TextIndex, keys: Iterable[str]) -> set[str]:
        """Which of these keys the index lacks, asking it only about those not known to be held."""
        count, now = index.count(), time.monotonic()
        with self.lock:
            if count < self.count or now - self.checked >= ABSENT_RECHECK_S:
                self.keys, self.version, self.checked = set(), self.version + 1, now
            self.count, version = count, self.version
            unknown = set(keys) - self.keys
        if not unknown:
            return unknown
        found = index.has(unknown)
        with self.lock:
            if self.version == version:
                self.keys |= found
        return unknown - found

    def missing(self, index: TextIndex, scope: "Scope") -> frozenset[str]:
        count, now = index.count(), time.monotonic()
        with self.lock:
            if count < self.count or now - self.checked >= ABSENT_RECHECK_S:
                self.keys, self.version, self.checked = set(), self.version + 1, now
            self.count, version = count, self.version
            known = scope._unindexed.get(self)
            if known is not None and known[0] == version:
                asked_at, missing = known[1], known[2]
                if not missing or (len(missing) > READ_LIMIT and now - asked_at < self.RECHECK_S):
                    return missing
            else:
                missing = frozenset(scope.words - self.keys)
        found = index.has(missing) if missing else set()
        with self.lock:
            if self.version == version:
                self.keys |= found
                missing = frozenset(missing - found)
                scope._unindexed[self] = (version, now, missing)
        return missing


_held: "weakref.WeakKeyDictionary[TextIndex, _Held]" = weakref.WeakKeyDictionary()
_held_lock = Lock()


def _known(index: TextIndex) -> _Held:
    with _held_lock:
        return _held.setdefault(index, _Held())


def forget_words(index: TextIndex) -> None:
    """Ask the index again which texts it holds. Call after deleting from it."""
    _known(index).forget()


class _Words:
    """One question's words against a scope: which texts hold them and how well each matches.

    With a word index, each word brings the texts the index offers for it, and texts the index lacks or has not
    finished indexing are read here, so what was just written is found at once. Without one, every text in
    scope is read. Either way BM25F (`ranking`) scores what was found."""

    def __init__(self, scope: Scope, words: "Sequence[str] | Mapping[str, str]", index: TextIndex | None,
                 inline: int | None = None):
        """`words` is the question's terms, or each term with the word it was written as (`spelled`): a term
        the index does not know is then checked for a misspelling."""
        self.scope, self.words, self.pending, self.unindexed = scope, tuple(dict.fromkeys(words)), False, 0
        self.written = 0
        self.weights: dict[str, float] = dict.fromkeys(self.words, 1.0)
        self.corrections: dict[str, str] = {}
        self.by_key: dict[str, float] = {}
        self.known = TextStatistics()
        self._counts = None
        if not self.words or not scope.size:
            return
        if index is None:
            records = list(scope.records(scope.words))
            self.known = ranking.statistics(records, self.words)
            self.by_key = ranking.score(self.weights, records, self.known)
            return
        held = _known(index)
        missing = held.missing(index, scope)
        self.unindexed = len(missing)
        if missing and (inline is None or len(missing) <= inline):
            self.written = index_words(scope.records(sorted(missing)), index)
            missing = held.missing(index, scope)
        apart = set(missing) | (index.unsettled() & scope.words)
        if len(apart) > READ_LIMIT:
            self.pending, apart = True, set()
        self.known = index.statistics(self.words)
        read = list(scope.records(apart))
        if isinstance(words, Mapping):
            self._correct(index, words, read)
        asked = list(self.weights)
        offered = self._offered(index, asked) - apart
        self._counts = getattr(index, "counts", None)
        counted = self._counted(offered)
        records = read + list(scope.records(offered - counted.keys()))
        if not self.known.documents:  # nothing is indexed yet: count what was read
            self.known = ranking.statistics(records, asked)
        self.by_key = ranking.score(self.weights, records, self.known)
        self.by_key.update(ranking.score_counts(self.weights, counted, self.known))

    def _counted(self, keys: set[str]) -> dict:
        """What the index says these texts hold of the question's words, where it keeps the counts
        (`ihub_core.TextCounts`): those need not be read. A text it does not answer for is read."""
        if self._counts is None or not keys:
            return {}
        return self._counts(list(self.weights), keys) or {}

    def _correct(self, index: TextIndex, written: Mapping[str, str], read: Sequence[TextRecord]) -> None:
        """Search a word the index holds in place of each term it does not know, when one is spelt nearly the
        same (`spelling`). A term that a text read here holds is known: the index has only not caught up."""
        unknown = [word for word in self.words if not self.known.holders.get(word) and spelling.checked(word)]
        if unknown and read:
            held = ranking.statistics(read, unknown).holders
            unknown = [word for word in unknown if not held[word]]
        unknown = unknown[:CORRECTED_WORDS]
        if not unknown:
            return
        near = index.near(unknown, NEAR_WORDS)
        likely = {word: spelling.alike(word, written.get(word, word), near.get(word, ())) for word in unknown}
        offered = sorted({term for found in likely.values() for term, _ in found})
        if not offered:
            return
        more = index.statistics(offered)
        holders = {**self.known.holders, **more.holders}
        for word, found in likely.items():
            # The nearest spelling; of several as near, the word more texts hold.
            best = min(((distance, -holders.get(term, 0), term) for term, distance in found if holders.get(term)),
                       default=None)
            if best is not None:
                self.corrections[word] = best[2]
                del self.weights[word]
                self.weights[best[2]] = max(self.weights.get(best[2], 0.0), CORRECTED)
        self.known = TextStatistics(self.known.documents, self.known.lengths, holders)

    def _offered(self, index: TextIndex, words: Sequence[str]) -> set[str]:
        """Word keys in scope that the index offers for these words. The index also holds texts of other
        scopes: a small scope is given to it to choose among, and for a larger one it is asked for more until
        every word has its share in scope (`ENOUGH` of what a word may bring) or has no more to offer."""
        scope, limit = self.scope.words, WORD_CANDIDATES
        if len(scope) <= BATCH:
            return set().union(*index.candidates(words, limit, scope))
        found: set[str] = set()
        left = list(words)
        for _ in range(3):
            more = []
            for word, keys in zip(left, index.candidates(left, limit)):
                mine = scope.intersection(keys)
                found |= mine
                if len(keys) >= limit and len(mine) < ENOUGH * WORD_CANDIDATES:
                    more.append(word)
            if not more:
                break
            left, limit = more, 4 * limit
        return found

    def best(self, window: int | None) -> dict[str, float]:
        """Word score by document ID of the documents that match, the `window` best or all, ties by ID."""
        scored = [(-score, corpus.ids[number]) for key, score in self.by_key.items()
                  for corpus, number in self.scope.worded(key)]
        return {key: -score for score, key in (sorted(scored) if window is None else heapq.nsmallest(window, scored))}

    def of(self, places: Iterable[tuple[Corpus, int]]) -> dict[str, float]:
        """The word score of each of these documents that matches, whether or not it was among the offered."""
        wanted = {corpus.word_keys[number]: corpus.ids[number] for corpus, number in places}
        unread = {key for key in wanted if key not in self.by_key}
        counted = self._counted(unread)
        found = ranking.score(self.weights, self.scope.records(unread - counted.keys()), self.known) if unread else {}
        found.update(ranking.score_counts(self.weights, counted, self.known))
        return {doc_id: score for key, doc_id in wanted.items()
                if (score := self.by_key.get(key, found.get(key))) is not None}


def index_words(records: Iterable[TextRecord], index: TextIndex, *, should_stop: Callable[[], bool] | None = None) -> int:
    """Write these texts to the word index, in batches of `WORD_BATCH` records and `INDEX_BATCH_CHARS`
    characters. Returns how many were given to it."""
    written, batch, chars = 0, [], 0
    for item in records:
        size = len(item.names) + len(item.body) + len(item.examples)
        if batch and (len(batch) >= WORD_BATCH or chars + size > INDEX_BATCH_CHARS):
            index.add(batch)
            written, batch, chars = written + len(batch), [], 0
            if should_stop and should_stop():
                return written
        batch.append(item)
        chars += size
    if batch:
        index.add(batch)
    return written + len(batch)


def unindexed(keys: Iterable[str], index: TextIndex) -> set[str]:
    """Which of these word keys the index lacks. It is asked only about keys this process does not already
    know it holds, so a pass over a corpus that is mostly indexed costs little."""
    try:
        return _known(index).lacking(index, keys)
    except TypeError:  # An index that cannot be weakly referenced is asked about everything.
        wanted = set(keys)
        return wanted - index.has(wanted)


def prune_words(keep: set[str], index: TextIndex) -> int:
    """Delete the texts of the word index that are not in `keep` (word keys). Returns how many were removed.

    The index is listed only when it holds another number of texts than `keep`: after a pass that wrote every
    text of `keep`, the same number means there is nothing else in it."""
    if index.count() == len(keep):
        return 0
    stale = sorted(set(index.ids()) - keep)
    if stale:
        index.delete(stale)
        try:
            _known(index).dropped(stale)
        except TypeError:  # An index that cannot be weakly referenced has nothing remembered about it.
            pass
    return len(stale)


def lexical_scores(documents: "Sequence[Document] | Corpus | Scope", query: str,
                   words: TextIndex | None = None) -> dict[str, float]:
    """Word score of the documents that hold a word of the query: every one of them without a word index,
    and with one those it offers."""
    return _Words(_scope(documents), spelled(query), words).best(None)


def ranked(scores: Mapping[str, float]) -> list[str]:
    """The keys of a ranking best first, ties by key: the order the fusion reads every ranking in."""
    return sorted(scores, key=lambda key: (-scores[key], key))


def reciprocal_rank_fusion(*rankings: Mapping[str, float], weights: Sequence[float] | None = None) -> dict[str, float]:
    """Each key's fused score: the sum over the rankings of `weight / (FUSION_K + rank)`."""
    fused = {}
    for scores, weight in zip(rankings, weights or [1] * len(rankings)):
        for rank, key in enumerate(ranked(scores), 1):
            fused[key] = fused.get(key, 0) + weight / (FUSION_K + rank)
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
    when nothing is stored, number of texts embedded here)."""
    collection = collection_name(namespace, embedder.model_id)
    probe = _query_vector(embedder, query)
    absent = scope.absent(store, collection)
    embedded = 0
    if absent and (inline is None or len(absent) <= inline):
        holders = sorted((_part(scope, corpus), number) for key in absent for corpus, number in scope.holders(key))
        embedded = index_documents((scope.parts[position][0].document(number) for position, number in holders),
                                   embedder=embedder, store=store, namespace=namespace).embedded
        absent = scope.absent(store, collection)
    try:
        scores = _nearest(probe, scope, collection, store, window)
    except KeyError:  # nothing has been stored yet
        return {}, {}, len(absent), None, embedded
    near = {}
    if anchor is not None:
        corpus, number = anchor
        stored = store.get(collection, [corpus.fingerprints[number]])
        if stored:
            near = _nearest(stored[0].vector, scope, collection, store, window + 1)
            near.pop(corpus.ids[number], None)
    return scores, near, len(absent), probe, embedded


def search(documents: "Sequence[Document] | Corpus | Scope", query: str, *, namespace: str = "default",
           limit: int = 8, embedder: Embedder | None = None, store: VectorStore | None = None,
           inline: int | None = None, anchor: str | None = None, anchor_weight: float = .5,
           window: int | None = None, words: TextIndex | None = None, explain: bool = False) -> SearchResult:
    """Rank documents for a query. With `anchor` (a document ID), documents like that one also rank higher.

    `documents` is a list of documents, or a `Corpus` or `Scope` built once and searched many times. Each ranking
    gives the fusion its best `window` documents (`RANK_WINDOW`, or four times `limit` when that is more).

    `words` is the word index the documents' texts are kept in. Without one every text in scope is read for
    each search, which suits a few thousand documents. With `inline` set, a search writes at most
    `INLINE_WORDS` missing texts to the word index itself, as it embeds at most `inline`.

    `explain` also returns what each stage produced (`SearchResult.stages`): the question's terms, the word
    ranking with each document's counts, the vector ranking, the fusion. It changes no hit or score."""
    question = spelled(query)
    if not question:
        return SearchResult()
    scope = _scope(documents)
    limit = max(0, limit)
    window = max(RANK_WINDOW, 4 * limit) if window is None else window
    focus = scope.find(anchor) if anchor else None
    inline_words = None if inline is None else INLINE_WORDS
    matched = _Words(scope, question, words, inline_words)
    lexical = matched.best(window)
    semantic, near, warnings, probe = {}, {}, (), None
    pending, embedded, failed = 0, 0, None
    if matched.pending:
        warnings = (WORDS_PENDING_WARNING,)
    if embedder is not None and store is not None:
        try:
            semantic, near, pending, probe, embedded = _dense(scope, query, embedder=embedder, store=store,
                                                              namespace=namespace, inline=inline, window=window,
                                                              anchor=focus)
            if pending:
                warnings += (PENDING_WARNING,)
        except (ProviderError, ValueError, OSError) as exc:
            log.warning("Dense retrieval failed; using lexical search", exc_info=True)
            failed = f"Embedding retrieval unavailable ({type(exc).__name__}); used lexical search."
            warnings += (failed,)
    rankings, weights = [lexical, {k: v for k, v in semantic.items() if v > VECTOR_FLOOR}], [1, 1]
    like = None
    if focus is not None:
        if near:
            like = {k: v for k, v in near.items() if v > VECTOR_FLOOR}
        else:  # Without vectors, the words of the anchor's label stand in for its vector.
            like = _Words(scope, asked(focus[0].labels[focus[1]]), words, inline_words).best(window + 1)
            like.pop(anchor, None)
        rankings.append(like)
        weights.append(anchor_weight)
    fused = reciprocal_rank_fusion(*rankings, weights=weights)
    best = sorted(fused, key=lambda key: (-fused[key], key))[:limit]
    # A hit that one ranking brought in may lie below the other ranking's window: its own scores are read for it.
    placed = {key: scope.find(key) for key in best}
    worded = {key: lexical[key] for key in best if key in lexical}
    below = [placed[key] for key in best if key not in lexical]
    if below:
        worded.update(matched.of(below))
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
    hits = tuple(Hit(key, fused[key], worded.get(key, 0), vectors.get(key, 0)) for key in best)
    stages = None
    if explain:
        collection = collection_name(namespace, embedder.model_id) if embedder is not None and store is not None else None
        stages = Stages(
            query=query, scope=scope.size, window=window, limit=limit, terms=_terms(question, matched),
            documents=matched.known.documents, lengths=tuple(matched.known.lengths),
            words=_word_matches(scope, lexical, matched.weights), unindexed=matched.unindexed,
            written=matched.written,
            vectors=tuple(Ranked(key, semantic[key], semantic[key] > VECTOR_FLOOR) for key in ranked(semantic)),
            collection=collection, probe=tuple(probe) if probe is not None else None, embedded=embedded,
            unembedded=pending, vector_error=failed, anchor=anchor if focus is not None else None,
            anchor_by=None if focus is None else "vectors" if near else "words",
            like=tuple(Ranked(key, (near or like)[key], key in like) for key in ranked(near or like))
            if like is not None else (),
            rankings=("words", "vectors", "anchor")[:len(rankings)], weights=tuple(weights),
            fused=_fused(rankings, weights, fused))
    return SearchResult(hits, "hybrid" if semantic else "lexical", warnings, matched.unindexed,
                        tuple((question[word], term) for word, term in matched.corrections.items()), stages)


def _terms(question: Mapping[str, str], matched: _Words) -> tuple[Term, ...]:
    """The question's terms as the word ranking searched them, in the question's order."""
    documents = max(matched.known.documents, 1)
    found = []
    for word in matched.words:
        term = matched.corrections.get(word, word)
        weight = matched.weights.get(term, 0.0)
        holders = matched.known.holders.get(term, 0)
        found.append(Term(question.get(word, word), term, word in matched.corrections, weight, holders,
                          weight * ranking.rarity(holders, documents)))
    return tuple(found)


def _word_matches(scope: Scope, lexical: Mapping[str, float], weights: Mapping[str, float]) -> tuple[WordMatch, ...]:
    """The word ranking best first, with each document's field lengths and counts of the terms, read from its
    text as the index holds it."""
    found = []
    for key in ranked(lexical):
        corpus, number = scope.find(key)
        record = corpus.record(number)
        fields = [text.split(" ") if text else [] for text in (record.names, record.body, record.examples)]
        counts = {term: held for term in weights if any(held := tuple(field.count(term) for field in fields))}
        found.append(WordMatch(key, lexical[key], tuple(len(field) for field in fields), counts))
    return tuple(found)


def _fused(rankings: Sequence[Mapping[str, float]], weights: Sequence[float],
           fused: Mapping[str, float]) -> tuple[Fused, ...]:
    """Every document the fusion scored, best first, with its place in each ranking and what each gave it."""
    places = [{key: rank for rank, key in enumerate(ranked(scores), 1)} for scores in rankings]
    found = []
    for key in ranked(fused):
        ranks = tuple(place.get(key) for place in places)
        shares = tuple(weight / (FUSION_K + rank) if rank is not None else 0.0 for rank, weight in zip(ranks, weights))
        found.append(Fused(key, fused[key], ranks, shares))
    return tuple(found)


def _part(scope: Scope, corpus: Corpus) -> int:
    return next(position for position, (part, _) in enumerate(scope.parts) if part is corpus)
