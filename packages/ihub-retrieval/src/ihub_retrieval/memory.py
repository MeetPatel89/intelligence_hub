"""A word index held in memory: a search asks it nothing that leaves the process.

For each word the index keeps the records that hold it and how often each does in its names, its body and its
example questions; for each record, how long those three fields are. That is everything BM25F (`ranking`)
needs, so the index answers three things without reading a text again:

- `candidates`: the records that match one word best. The order is that word's own share of the BM25F score,
  computed over every record that holds the word, so the cut is exact where a database's rank is only alike.
- `counts`: how often given records hold given words, from which `ranking.score_counts` gives the same score
  that `ranking.score` gives from the texts.
- `near`: the words that share the most three-letter runs with a misspelt one.

The texts themselves are not kept. Numbers are held in `array`s that NumPy reads in place, ten bytes for each
word of a record whatever the size of the index; `size` says about how much memory that is. A deleted record
stays in the arrays, marked, until as many are marked as are live, and the arrays are then written again
without them. One lock makes a search see the index in one state; writers queue behind another, so the long
part of a write (reading the words of its records) holds no search up.

NumPy is loaded at construction (`ihub-retrieval[numpy]`). Nothing here outlives the process: an index that
must last is kept in a store, with one of these in front of it (`ihub_semantic.storage.fulltext.Mirror`).
"""
from __future__ import annotations

from array import array
from collections.abc import Collection as Ids, Sequence
import heapq
from threading import Lock

from ihub_core import MissingDependencyError, TextRecord, TextStatistics

from . import ranking
from .fts5 import trigrams

# A count of a word in one field is kept in 16 bits; a field that says a word more often counts as this many.
COUNT_MAX = 65_535
# Deleted records are dropped from the arrays when there are this many and as many as there are live ones.
COMPACT_ROWS = 1024
# Records level on a word at the cut are told apart by key. Past this many, by a rank of all keys made once.
_TIES = 512
_U32 = next(code for code in "IL" if array(code).itemsize == 4)
_U16 = "H"

Counts = dict[str, tuple[tuple[int, int, int], dict[str, tuple[int, int, int]]]]


def _more(items, more):
    """`items` with `more` at its end. An array that something still reads in place cannot grow (a view kept
    by an error's traceback, say), so it is copied then, and the copy is what the index keeps."""
    try:
        items.extend(more)
        return items
    except BufferError:
        fresh = bytearray(items) if isinstance(items, bytearray) else array(items.typecode, items)
        fresh.extend(more)
        return fresh


class MemoryIndex:
    """An `ihub_core.TextIndex` in this process's memory, which also gives `counts`."""

    def __init__(self):
        try:
            import numpy
        except ImportError as exc:
            raise MissingDependencyError("ihub-retrieval[numpy]") from exc
        self._np = numpy
        self._lock, self._writing = Lock(), Lock()
        self._empty()

    def _empty(self) -> None:
        self._rows: dict[str, int] = {}  # key -> row
        self._keys: list[str | None] = []  # row -> key, None once deleted
        self._lengths = [array(_U32), array(_U32), array(_U32)]  # words in each field, by row
        self._alive = bytearray()  # by row
        self._dead = 0
        self._sums, self._having = [0, 0, 0], [0, 0, 0]
        self._terms: dict[str, int] = {}  # word -> its number
        self._names: list[str] = []  # number -> word
        self._held: list[array] = []  # number -> the rows that hold the word, ascending
        self._tf: list[array] = []  # number -> its count in names, body and examples of each of those rows
        self._grams: dict[str, array] = {}  # three-letter run -> numbers of the words spelt with it
        self._order = None  # row -> place of its key among the keys; made when a cut needs it
        self._postings = self._gram_entries = self._chars = 0

    # ------------------------------------------------------------ records

    def has(self, ids: Ids[str]) -> set[str]:
        with self._lock:
            rows = self._rows
            return {key for key in ids if key in rows}

    def add(self, records: Sequence[TextRecord]) -> None:
        new = {record.id: record for record in records}
        with self._writing:
            # Only a writer changes the rows, and writers wait for one another: this is read without the lock.
            fresh = [record for record in new.values() if record.id not in self._rows]
            if not fresh:
                return
            first = len(self._keys)
            lengths: tuple[list[int], ...] = ([], [], [])
            sums, having, chars = [0, 0, 0], [0, 0, 0], 0
            by_word: dict[str, tuple[list[int], list[int]]] = {}
            for row, record in enumerate(fresh, first):
                counted: dict[str, list[int]] = {}
                for n, text in enumerate((record.names, record.body, record.examples)):
                    parts = text.split(" ") if text else ()
                    lengths[n].append(len(parts))
                    sums[n] += len(parts)
                    having[n] += bool(parts)
                    for word in parts:
                        each = counted.get(word)
                        if each is None:
                            counted[word] = each = [0, 0, 0]
                        each[n] += 1
                counted.pop("", None)
                chars += len(record.id)
                for word, each in counted.items():
                    found = by_word.get(word)
                    if found is None:
                        by_word[word] = found = ([], [])
                    found[0].append(row)
                    found[1].extend(min(count, COUNT_MAX) for count in each)
            with self._lock:
                for n in range(3):
                    self._lengths[n] = _more(self._lengths[n], lengths[n])
                    self._sums[n] += sums[n]
                    self._having[n] += having[n]
                self._alive = _more(self._alive, b"\x01" * len(fresh))
                self._keys.extend(record.id for record in fresh)
                self._rows.update((record.id, row) for row, record in enumerate(fresh, first))
                self._chars += chars
                for word, (rows, counts) in by_word.items():
                    self._postings += len(rows)
                    number = self._terms.get(word)
                    if number is not None:
                        self._held[number] = _more(self._held[number], rows)
                        self._tf[number] = _more(self._tf[number], counts)
                        continue
                    number = self._terms[word] = len(self._names)
                    self._names.append(word)
                    self._held.append(array(_U32, rows))
                    self._tf.append(array(_U16, counts))
                    self._chars += len(word)
                    if len(word) >= 4 and not word.isdigit():  # what a misspelt word may be meant as
                        for gram in set(trigrams(word)):
                            spelt = self._grams.get(gram)
                            self._grams[gram] = array(_U32, (number,)) if spelt is None else _more(spelt, (number,))
                            self._gram_entries += 1
                self._order = None

    def delete(self, ids: Sequence[str]) -> None:
        with self._writing:
            with self._lock:
                for key in dict.fromkeys(ids):
                    row = self._rows.pop(key, None)
                    if row is None:
                        continue
                    self._keys[row], self._alive[row] = None, 0
                    self._dead += 1
                    self._chars -= len(key)
                    for n in range(3):
                        size = self._lengths[n][row]
                        self._sums[n] -= size
                        self._having[n] -= bool(size)
                self._order = None
            if self._dead >= max(COMPACT_ROWS, len(self._rows)):
                self._compact()

    def _compact(self) -> None:
        """Write the arrays again without the deleted records. The new ones are made beside the old, which
        searches go on reading, and take their place in one step. Called by a writer, who holds `_writing`."""
        np = self._np
        alive = np.frombuffer(bytes(self._alive), np.uint8).astype(bool)
        moved = (np.cumsum(alive, dtype=np.int64) - 1).astype(np.uint32)  # the new row of each row that stays
        held, tf, postings = [], [], 0
        for rows, counts in zip(self._held, self._tf):
            old = np.frombuffer(bytes(rows), np.uint32)
            keep = alive[old] if len(old) else alive[:0]
            if not keep.all():
                counts = array(_U16, np.frombuffer(bytes(counts), np.uint16).reshape(-1, 3)[keep].tobytes())
                old = old[keep]
            held.append(array(_U32, moved[old].tobytes()))
            tf.append(counts)
            postings += len(old)
        lengths = [array(_U32, np.frombuffer(bytes(each), np.uint32)[alive].tobytes()) for each in self._lengths]
        keys = [key for key in self._keys if key is not None]
        with self._lock:
            self._held, self._tf, self._lengths, self._keys = held, tf, lengths, keys
            self._rows = {key: row for row, key in enumerate(keys)}
            self._alive, self._dead, self._order, self._postings = bytearray(b"\x01" * len(keys)), 0, None, postings

    def ids(self) -> list[str]:
        with self._lock:
            return sorted(self._rows)

    def count(self) -> int:
        return len(self._rows)

    def clear(self) -> None:
        with self._writing, self._lock:
            self._empty()

    def size(self) -> int:
        """About how many bytes the index holds: what it costs to keep, for a deployment's memory budget.
        Counted from the numbers of things held and what one of each takes in CPython, not measured."""
        return (12 * self._postings + 330 * len(self._names) + 5 * self._gram_entries + 190 * len(self._grams)
                + 190 * len(self._keys) + self._chars)

    # ------------------------------------------------------------ search

    def _averages(self) -> tuple[float, float, float]:
        return ranking.averages(self._sums, self._having)

    def _holders(self, number: int, alive) -> int:
        rows = self._held[number]
        if alive is None or not len(rows):
            return len(rows)
        return int(alive[self._np.frombuffer(rows, self._np.uint32)].sum())

    def _marks(self):
        """Which rows are live, or None when all are."""
        return self._np.frombuffer(self._alive, self._np.uint8) if self._dead else None

    def statistics(self, words: Sequence[str]) -> TextStatistics:
        with self._lock:
            alive = self._marks()
            holders = {}
            for word in dict.fromkeys(words):
                number = self._terms.get(word)
                holders[word] = 0 if number is None else self._holders(number, alive)
            return TextStatistics(len(self._rows), self._averages(), holders)

    def _ranked(self):
        """The place of each row's key among the keys, kept until a record is added or deleted."""
        if self._order is None:
            np = self._np
            rows = np.array([row for _, row in sorted(self._rows.items())], np.int64)
            order = np.zeros(len(self._keys), np.uint32)
            order[rows] = np.arange(len(rows), dtype=np.uint32)
            self._order = order
        return self._order

    def candidates(self, words: Sequence[str], limit: int, ids: Ids[str] | None = None) -> list[list[str]]:
        found: list[list[str]] = [[] for _ in words]
        if not words or limit <= 0 or (ids is not None and not ids):
            return found
        np, weights = self._np, ranking.WEIGHTS
        with self._lock:
            if not self._rows:
                return found
            given = None
            if ids is not None:
                given = np.array(sorted(row for key in ids if (row := self._rows.get(key)) is not None), np.uint32)
                if not len(given):
                    return found
            alive, keys = self._marks(), self._keys
            lengths = [np.frombuffer(each, np.uint32) for each in self._lengths]
            averages = [average or 1.0 for average in self._averages()]
            for n, word in enumerate(words):
                number = self._terms.get(word)
                if number is None or not len(self._held[number]):
                    continue
                rows = np.frombuffer(self._held[number], np.uint32)
                counts = np.frombuffer(self._tf[number], np.uint16).reshape(-1, 3)
                if given is not None:
                    at = np.searchsorted(rows, given)
                    at[at == len(rows)] = 0
                    at = at[rows[at] == given]
                    rows, counts = rows[at], counts[at]
                if alive is not None:
                    live = alive[rows] != 0
                    if not live.all():
                        rows, counts = rows[live], counts[live]
                if not len(rows):
                    continue
                # The word's share of BM25F, before saturation and rarity, which do not change its order.
                share = np.zeros(len(rows))
                for field in range(3):
                    weight, b = weights.weight[field], weights.b[field]
                    if b:
                        share += counts[:, field] * (weight / (1 - b + b * lengths[field][rows] / averages[field]))
                    else:
                        share += counts[:, field] * weight
                if len(rows) > limit:
                    cut = np.partition(share, len(rows) - limit)[len(rows) - limit]
                    chosen, level = np.flatnonzero(share > cut), np.flatnonzero(share == cut)
                    room = limit - len(chosen)
                    if len(level) > _TIES:
                        level = level[np.argsort(self._ranked()[rows[level]])[:room]]
                    else:
                        first = heapq.nsmallest(room, ((keys[row], at) for row, at in zip(rows[level].tolist(), level.tolist())))
                        level = np.array([at for _, at in first], np.int64)
                    chosen = np.concatenate((chosen, level))
                    rows, share = rows[chosen], share[chosen]
                best = sorted(zip((-share).tolist(), (keys[row] for row in rows.tolist())))
                found[n] = [key for _, key in best]
        return found

    def counts(self, words: Sequence[str], ids: Ids[str]) -> Counts:
        """For each of these records the index holds: the words in each of its fields, and for each of these
        words it holds, how often in each field. `ranking.score_counts` scores a record from that."""
        np = self._np
        with self._lock:
            places = sorted((row, key) for key in ids if (row := self._rows.get(key)) is not None)
            if not places:
                return {}
            names, body, examples = self._lengths
            found: Counts = {key: ((names[row], body[row], examples[row]), {}) for row, key in places}
            given = np.array([row for row, _ in places], np.uint32)
            for word in dict.fromkeys(words):
                number = self._terms.get(word)
                if number is None or not len(self._held[number]):
                    continue
                rows = np.frombuffer(self._held[number], np.uint32)
                at = np.searchsorted(rows, given)
                at[at == len(rows)] = 0
                hit = np.flatnonzero(rows[at] == given)
                if not len(hit):
                    continue
                counts = np.frombuffer(self._tf[number], np.uint16).reshape(-1, 3)[at[hit]].tolist()
                for place, each in zip(hit.tolist(), counts):
                    found[places[place][1]][1][word] = tuple(each)
            return found

    def unsettled(self) -> set[str]:
        return set()  # a record can be found as soon as it is added

    def near(self, words: Sequence[str], limit: int = 16) -> dict[str, list[str]]:
        np = self._np
        found: dict[str, list[str]] = {}
        with self._lock:
            alive = self._marks()
            for word in dict.fromkeys(words):
                runs = list(dict.fromkeys(trigrams(word)))
                if not runs:
                    continue
                found[word] = best = []
                spelt = [np.frombuffer(self._grams[run], np.uint32) for run in runs if run in self._grams]
                if not spelt or limit <= 0:
                    continue
                numbers, shared = np.unique(np.concatenate(spelt), return_counts=True)
                own = self._terms.get(word, -1)
                # Most runs shared first; among words that share as many, in code point order.
                for count in range(int(shared.max()), 0, -1):
                    level = [self._names[number] for number in numbers[shared == count].tolist()
                             if number != own and self._holders(number, alive)]
                    best.extend(heapq.nsmallest(limit - len(best), level))
                    if len(best) >= limit:
                        break
        return found
