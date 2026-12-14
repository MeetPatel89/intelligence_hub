"""The word index of the deployment's store: where the words of search cards are kept and found by.

`current()` gives the index (`ihub_core.TextIndex`) of the store `CATALOG_STORE` names. It is derived from the
catalog and the source schema, never copied or migrated: emptied, it is written again by the next searches and
the indexer.

- SQLite keeps it in `search.db` under the data directory, as FTS5 (`ihub_retrieval.Fts5Index`).
- PostgreSQL keeps a generated `tsvector` under a GIN index (`PostgresIndex`).
- SQL Server and Azure SQL keep a full-text index read with `CONTAINSTABLE` (`SqlServerIndex`).

The text an index is given was already read into words (`ihub_retrieval.analysis`), so each database is told
to index it word for word: no stemmer and no stop list of its own. The database finds the records of a word
and orders them when a word has more than were asked for. The score is computed by the app
(`ihub_retrieval.ranking`), the same on all three.

A server process answers searches from a copy of the index in its own memory (`Mirror`): the store's index is
what lasts and what several instances share, and a search then sends it nothing. The copy is filled when the
server starts, written with the store, and follows what other instances write. Until it is filled, and where
it would take more than `CATALOG_SEARCH_MEMORY_MB`, the store's index answers as described above.

This is the one module where full-text statements are written for one database each: what an index is made of
(`fts5`, `tsvector`, a full-text catalog) and how it is asked (`MATCH`, `@@`, `CONTAINSTABLE`) have no common
form. The tables are in `tables.SEARCH`, and everything else about the stores stays in `tables` and `engine`.
"""
from __future__ import annotations

from collections.abc import Collection as Ids, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time

import sqlalchemy as sa

from ihub_core import MissingDependencyError, TextIndex, TextRecord, TextStatistics
from ihub_retrieval import Fts5Index, MemoryIndex, forget_words
from ihub_retrieval.fts5 import first_revision, trigrams
from ihub_retrieval.ranking import averages, length

from .. import scratch
from . import tables as T
from .engine import Conn, Database
from .tables import search_grams as grams, search_texts as texts, search_totals as totals, search_words as words

FILE = "search.db"
# 2: the totals count the writes (`revision`). The tables of another layout are dropped and made again.
VERSION = 2
# Keys of one statement, within the 500 bind parameters a statement may carry.
BATCH_KEYS = 400
_lock = Lock()
_indexes: dict[tuple, TextIndex] = {}
_mirrors: dict[tuple, "Mirror"] = {}
log = logging.getLogger(__name__)


def timestamp(when: datetime | None = None) -> str:
    return (when or datetime.now(timezone.utc)).isoformat(timespec="milliseconds")


def _sqlite_key(path: Path) -> tuple:
    return ("sqlite", str(path))


def _server_key(database: Database) -> tuple:
    return (database.dialect, database.schema, id(database.engine))


def sqlite_index(path: Path) -> TextIndex:
    """The index kept in one SQLite file."""
    path = Path(path)
    with _lock:
        key = _sqlite_key(path)
        if key not in _indexes:
            scratch.require_test_path(path, "the search index")
            _indexes[key] = Fts5Index(path)
        return _indexes[key]


def server_index(database: Database) -> TextIndex:
    """The index kept in a server's schema."""
    with _lock:
        key = _server_key(database)
        if key not in _indexes:
            _indexes[key] = (PostgresIndex if database.dialect == "postgresql" else SqlServerIndex)(database)
        return _indexes[key]


def current() -> TextIndex:
    """The word index of this deployment: the one the wiring injected, or the store's own. The store's own is
    given with its copy in memory (`Mirror`), which answers once a server has filled it (`serve`)."""
    from .. import ai, config, storage
    given = ai.current().words
    if given is not None:
        return given
    if storage.settings().kind == "sqlite":
        path = Path(config.DATA_DIR / FILE)
        key, kept = _sqlite_key(path), sqlite_index(path)
    else:
        database = storage.database("search")
        key, kept = _server_key(database), server_index(database)
    megabytes = config.SEARCH_MEMORY_MB
    if megabytes <= 0:
        return kept
    with _lock:
        if key not in _mirrors:
            _mirrors[key] = Mirror(kept, megabytes)
        return _mirrors[key]


def serve() -> None:
    """Fill the copy in memory of this deployment's word index, in the background, and keep it following the
    store. A server calls this when it starts; a command that searches once has no use for it."""
    start = getattr(current(), "start", None)
    if start is not None:
        start()


def status() -> dict:
    """Where searches by words are answered from, for `GET /api/status`."""
    said = getattr(current(), "status", None)
    return said() if said is not None else {"served_from": "store", "state": "off"}


def clear() -> None:
    """Empty this deployment's word index. It holds nothing of its own: searches and the indexer write it again."""
    index = current()
    index.clear()
    forget_words(index)


def report(*, create: bool = False) -> dict:
    """What `catalog store check` says of the word index: whether it is made, how many texts it holds, and what
    the database lacks for it. With `create` (`catalog store init`) it is made first when nothing is lacking."""
    from .. import config, storage
    # What a server may keep of the index in its memory; 0 is none, and every search then asks the store.
    memory = {"memory_mb": config.SEARCH_MEMORY_MB}
    if storage.settings().kind == "sqlite":
        path = config.DATA_DIR / FILE
        if not create and not path.exists():
            return {"created": False, "file": FILE, "problems": [], **memory}
        return {"created": True, "file": FILE, "texts": sqlite_index(path).count(), "problems": [], **memory}
    index = server_index(storage.database("search"))
    problems = index.problems()
    if create and not problems:
        index.ready()
    found = {"created": index.exists(), "index": index.describe(), "problems": problems, **memory}
    if found["created"]:
        found["texts"] = index.count()
    return found


def records(batch: int = 2000) -> Iterator[TextRecord]:
    """Every record of this deployment's word index, in the order written, read without writing anything: an
    SQLite file is opened read-only, and a server's index only when it is made. Nothing when there is none.
    The retrieval notebooks read a configured catalog's index this way, so they rank as its server does."""
    from .. import config, storage
    if storage.settings().kind == "sqlite":
        path = Path(config.DATA_DIR / FILE)
        if not path.is_file():
            return
        scratch.require_test_path(path, "the search index")
        kept: Fts5Index | _ServerIndex = Fts5Index(path, read_only=True)
    else:
        database = storage.database("search")
        kept = (PostgresIndex if database.dialect == "postgresql" else SqlServerIndex)(database)
        if not kept.exists():
            return
        kept._made = True  # an instance of its own, of an index that is made: reading asks for nothing to be made
    place = 0
    while True:
        page = kept.rows(place, batch)
        yield from (record for _, record in page)
        if len(page) < batch:
            return
        place = page[-1][0]


def forget() -> None:
    """Drop the opened indexes and their copies in memory, so the next `current()` opens the store's again.
    For tests and tools."""
    with _lock:
        mirrors = list(_mirrors.values())
        _mirrors.clear()
        _indexes.clear()
    for mirror in mirrors:
        mirror.stop()


# ---------------------------------------------------------------- the copy in memory

# Records read from the store in one statement while the copy is filled.
LOAD_ROWS = 2000
# Ids read in one statement to learn what was added, or what is still there.
FOLLOW_KEYS = 5000
# The store is asked whether another instance wrote at most this often, and only while searches arrive.
FOLLOW_S = 5.0
# A load that failed (the store could not be reached) is tried again after this long.
RETRY_S = 30.0


class Mirror:
    """A store's word index (`kept`) with a copy in this process's memory that answers searches.

    The store's index is the one that lasts and that every app instance shares. The copy
    (`ihub_retrieval.MemoryIndex`) holds the same records, so a search reads from it what it would have asked
    the store: which records it holds, how many hold each word, each word's best records, their counts, and
    the words spelt like a misspelt one. No statement is sent.

    - `start` fills the copy in the background, `LOAD_ROWS` records a statement. Until it is filled every call
      goes to the store, so nothing waits for it. `load` does the same and returns when it is done.
    - A write goes to the store first and then to the copy.
    - A record another instance wrote is not in the copy yet. A search asks for the records of its scope
      (`has`); those the copy lacks are asked of the store and read into the copy, so what a search finds
      never waits for the copy to catch up.
    - The rest is caught up in the background. The store counts its writes (`state`). While searches arrive,
      that number is read at most every `FOLLOW_S` seconds, and when it has moved the records added since the
      last one seen are read. When the copy then holds another number of records than the store (records
      were deleted elsewhere), the ids of both are compared. So how rare a word counts can trail another
      instance's writes by a few seconds, and after a quiet spell by one search.
    - The copy may take `megabytes` of memory. Past that it is dropped and the store answers again, which
      `status` says.

    Everything else (`settle`, `describe`, `problems`) is the kept index's own."""

    def __init__(self, kept, megabytes: float):
        self.kept, self.megabytes = kept, megabytes
        self._memory: MemoryIndex | None = None  # the copy, while it answers
        self._sync = Lock()  # held by a write through here and by a read of what others wrote, one at a time
        self._place = 0  # where the last record seen is in the store
        self._revision: int | None = None  # the store's count of writes when the copy last caught up
        self._asked = 0.0
        self._state, self._note = "off", ""
        self._thread: Thread | None = None
        self._wake, self._starting, self._loading, self._stopping = Event(), Lock(), Lock(), False

    def __getattr__(self, name: str):
        if name == "kept":
            raise AttributeError(name)
        return getattr(self.kept, name)

    # ------------------------------------------------------------ filling and following

    def start(self) -> None:
        """Fill the copy in the background and follow the store until `stop`."""
        with self._starting:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._wake.clear()
            self._thread = Thread(target=self._run, name="catalog-words", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """End the background thread. A copy that is filled goes on answering, and asks the store what
        others wrote from the search that finds it due."""
        with self._starting:
            thread, self._thread = self._thread, None
            self._stopping = True
            self._wake.set()
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while not self._stopping:
            try:
                if self._memory is None and self._state != "refused":
                    self._load(lambda: self._stopping)
                else:
                    self.follow()
            except Exception as exc:  # the store could not be reached: the copy, if any, answers as it is
                log.warning("The word index in memory could not read the store (%s): %s", type(exc).__name__, exc)
                if self._memory is None:
                    self._state, self._note = "failed", f"{type(exc).__name__}: the store could not be read"
            waiting = RETRY_S if self._state == "failed" else None
            self._wake.wait(waiting)
            self._wake.clear()

    def load(self) -> bool:
        """Fill the copy from the store and answer from it. True when it answers."""
        return self._load(lambda: False)

    def _load(self, stopped) -> bool:
        with self._loading:
            if self._memory is not None:
                return True
            try:
                memory = MemoryIndex()
            except MissingDependencyError:
                self._state = "off"
                self._note = "NumPy is not installed (ihub-retrieval[numpy]), so words are searched in the store."
                return False
            self._state, self._note, place = "loading", "", 0
            while True:
                if stopped():
                    self._state = "off"
                    return False
                page = self.kept.rows(place, LOAD_ROWS)
                if page:
                    memory.add([record for _, record in page])
                    place = page[-1][0]
                if self._over(memory):
                    return False
                if len(page) < LOAD_ROWS:
                    break
            with self._sync:  # no write through here from now until the copy answers
                self._place = place
                self._catch_up(memory)
                if self._over(memory):
                    return False
                self._memory, self._state = memory, "serving"
            return True

    def follow(self) -> None:
        """Read what other instances wrote since the copy last caught up."""
        with self._sync:
            self._follow()

    def _follow(self) -> None:
        memory = self._memory
        if memory is None:
            return
        self._asked = time.monotonic()
        if self.kept.state()[0] != self._revision:
            self._catch_up(memory)
            self._over(memory)

    def _catch_up(self, memory: MemoryIndex) -> None:
        """Bring the copy to what the store holds now. The caller holds `_sync`."""
        revision = None
        for _ in range(3):
            revision, documents = self.kept.state()
            place = self._place
            while True:
                page = self.kept.after(place, FOLLOW_KEYS)
                if page:
                    place = page[-1][0]
                    held = memory.has([key for _, key in page])
                    lacking = [key for _, key in page if key not in held]
                    if lacking:
                        memory.add(self.kept.read(lacking))
                if len(page) < FOLLOW_KEYS:
                    break
            self._place = place
            if memory.count() == documents:
                break
            if self.kept.state()[0] == revision:  # nothing was written meanwhile: records were deleted elsewhere
                self._compare(memory)
                break
        # The count of writes read before the records were: a write since is found by the next look.
        self._revision, self._asked = revision, time.monotonic()

    def _compare(self, memory: MemoryIndex) -> None:
        """Make the copy hold the store's records and no others, by their ids."""
        keys: set[str] = set()
        place = 0
        while True:
            page = self.kept.after(place, FOLLOW_KEYS)
            if page:
                place = page[-1][0]
                keys.update(key for _, key in page)
            if len(page) < FOLLOW_KEYS:
                break
        self._place = place
        held = set(memory.ids())
        memory.delete(sorted(held - keys))
        if keys - held:
            memory.add(self.kept.read(keys - held))

    def _over(self, memory: MemoryIndex) -> bool:
        """Whether the copy takes more than it may. It is dropped then, and the store answers."""
        if memory.size() <= self.megabytes * 1_000_000:
            return False
        self._memory, self._state = None, "refused"
        self._note = (f"The word index takes more than CATALOG_SEARCH_MEMORY_MB ({self.megabytes:g} MB) in memory "
                      f"at {memory.count()} texts, so words are searched in the store.")
        log.warning(self._note)
        return True

    def _answering(self) -> MemoryIndex | None:
        """The copy when it answers. Once in `FOLLOW_S`, the search that asks has the store looked at."""
        memory = self._memory
        if memory is not None and time.monotonic() - self._asked >= FOLLOW_S:
            self._asked = time.monotonic()
            thread = self._thread
            if thread is not None and thread.is_alive():
                self._wake.set()
            elif self._sync.acquire(blocking=False):  # nothing follows in the background: this search asks
                try:
                    self._follow()
                except Exception as exc:
                    log.warning("The word index in memory could not read the store (%s): %s", type(exc).__name__, exc)
                finally:
                    self._sync.release()
            memory = self._memory
        return memory

    def status(self) -> dict:
        memory = self._memory
        found: dict = {"served_from": "store" if memory is None else "memory", "state": self._state,
                       "limit_mb": self.megabytes}
        if memory is not None:
            found.update(texts=memory.count(), megabytes=round(memory.size() / 1_000_000, 1))
        if self._note:
            found["note"] = self._note
        return found

    # ------------------------------------------------------------ records

    def has(self, ids: Ids[str]) -> set[str]:
        memory = self._memory
        if memory is None:
            return self.kept.has(ids)
        wanted = set(ids)
        found = memory.has(wanted)
        if len(found) < len(wanted):
            # Another instance may have written the rest: what the store holds of them is read into the copy.
            with self._sync:
                if self._memory is not memory:
                    return self.kept.has(wanted)
                records = self.kept.read(wanted - found)
                memory.add(records)
                found.update(record.id for record in records)
        return found

    def add(self, records: Sequence[TextRecord]) -> None:
        with self._sync:
            self.kept.add(records)
            memory = self._memory
            if memory is not None:
                memory.add(records)
                self._over(memory)

    def delete(self, ids: Sequence[str]) -> None:
        with self._sync:
            self.kept.delete(ids)
            if self._memory is not None:
                self._memory.delete(ids)

    def ids(self) -> list[str]:
        return self.kept.ids()  # what a prune goes by is what the store holds

    def count(self) -> int:
        memory = self._memory
        return self.kept.count() if memory is None else memory.count()

    def clear(self) -> None:
        with self._sync:
            self.kept.clear()
            if self._memory is not None:
                self._memory.clear()

    # ------------------------------------------------------------ search

    def statistics(self, asked: Sequence[str]) -> TextStatistics:
        memory = self._answering()
        return self.kept.statistics(asked) if memory is None else memory.statistics(asked)

    def candidates(self, asked: Sequence[str], limit: int, ids: Ids[str] | None = None) -> list[list[str]]:
        memory = self._memory
        return self.kept.candidates(asked, limit, ids) if memory is None else memory.candidates(asked, limit, ids)

    def counts(self, asked: Sequence[str], ids: Ids[str]) -> dict | None:
        """What `ihub_core.TextCounts` gives, from the copy. None while the store answers: it keeps the texts,
        not their counts, and the search reads those."""
        memory = self._memory
        return None if memory is None else memory.counts(asked, ids)

    def unsettled(self) -> set[str]:
        return self.kept.unsettled() if self._memory is None else set()  # the copy finds a record once it has it

    def near(self, asked: Sequence[str], limit: int = 16) -> dict[str, list[str]]:
        memory = self._memory
        return self.kept.near(asked, limit) if memory is None else memory.near(asked, limit)


# ---------------------------------------------------------------- PostgreSQL and SQL Server

# Records go to a server in batches of this many, each batch one JSON document.
_RECORDS = 256
# A word is looked up for its spelling from this length, and never a number.
_SPELT = 4
# How long after it was written a record may still be missing from SQL Server's full-text index, which is
# filled in the background. `unsettled` names the records written since, while the index has work pending.
SETTLE_S = 30.0
_TOTALS_KEPT_S = 5.0
_SUMS = ("names", "body", "examples", "named", "bodied", "exampled")


def _spelt(word: str) -> bool:
    return len(word) >= _SPELT and not word.isdigit()


def _words(record: TextRecord) -> set[str]:
    """The words of a record that are counted: every one but a run too long to be a key."""
    found = set(record.names.split(" ")) | set(record.body.split(" ")) | set(record.examples.split(" "))
    return {word for word in found if 0 < len(word) <= T.KEY_CHARS}


def _sums(records: Sequence[TextRecord], sign: int = 1) -> dict:
    """What these records add to the totals: the words of each field and the records that have the field."""
    fields = [(r.names, r.body, r.examples) for r in records]
    return {"documents": sign * len(records),
            **{name: sign * sum(length(f[n]) for f in fields) for n, name in enumerate(_SUMS[:3])},
            **{name: sign * sum(bool(f[n]) for f in fields) for n, name in enumerate(_SUMS[3:])}}


class _ServerIndex:
    """A word index in the tables of the deployment's store (`tables.SEARCH`), on one of the two servers.

    The records, how many hold each word, and the totals are ordinary tables, written together under the
    store's one-writer lock so the counts are always those of the records. What finds the records of a word is
    the database's own full-text index over them, made and asked by the subclass."""

    def __init__(self, database: Database):
        self.db = database
        self._made = False
        self._lock = Lock()
        self._kept: tuple[float, tuple[int, ...]] | None = None

    # ------------------------------------------------------------ layout

    def ready(self) -> None:
        """Create the tables and the full-text index that are missing."""
        with self._lock:
            if self._made:
                return
            self.db.ready(T.SEARCH, "search", VERSION, replace=list(T.SEARCH.sorted_tables))
            self._make_fulltext()
            with self.db.connect() as c:
                c.insert_new(totals, {"one": 1, "documents": 0, **dict.fromkeys(_SUMS, 0), "revision": first_revision()})
            self._made = True

    def _make_fulltext(self) -> None:
        raise NotImplementedError

    def problems(self) -> list[str]:
        """What this database lacks for word search, in words an operator can act on."""
        return []

    def exists(self) -> bool:
        """Whether the tables and the full-text index are made. Makes nothing."""
        return all(self.db.has(table) for table in T.SEARCH.sorted_tables) and self._has_fulltext()

    def describe(self) -> str:
        raise NotImplementedError

    def _has_fulltext(self) -> bool:
        raise NotImplementedError

    @contextmanager
    def _conn(self, *, write: bool = False) -> Iterator[Conn]:
        self.ready()
        with self.db.connect(write=write) as c:
            yield c

    # ------------------------------------------------------------ records

    def has(self, ids: Ids[str]) -> set[str]:
        found: set[str] = set()
        wanted = list(ids)
        with self._conn() as c:
            for start in range(0, len(wanted), BATCH_KEYS):
                found.update(c.column(sa.select(texts.c.key).where(texts.c.key.in_(wanted[start:start + BATCH_KEYS]))))
        return found

    def add(self, records: Sequence[TextRecord]) -> None:
        new = list({record.id: record for record in records}.values())
        for start in range(0, len(new), _RECORDS):
            self._add(new[start:start + _RECORDS])

    def _add(self, records: list[TextRecord]) -> None:
        with self._conn(write=True) as c:
            held = set(c.column(sa.select(texts.c.key).where(texts.c.key.in_([r.id for r in records]))))
            fresh = [r for r in records if r.id not in held]
            if not fresh:
                return
            now = timestamp()
            holders: dict[str, int] = {}
            for r in fresh:
                for word in _words(r):
                    holders[word] = holders.get(word, 0) + 1
            self._insert(c, [{"key": r.id, "names": self._kept_as(r.names), "body": self._kept_as(r.body),
                              "examples": self._kept_as(r.examples), "written": now} for r in fresh])
            self._count(c, holders)
            self._total(c, _sums(fresh))
        self._kept = None

    def delete(self, ids: Sequence[str]) -> None:
        wanted = list(dict.fromkeys(ids))
        for start in range(0, len(wanted), _RECORDS):
            some = wanted[start:start + _RECORDS]
            with self._conn(write=True) as c:
                rows = c.all(sa.select(texts.c.key, texts.c.names, texts.c.body, texts.c.examples)
                             .where(texts.c.key.in_(some)).order_by(texts.c.key))
                if not rows:
                    continue
                gone = [self._record(row) for row in rows]
                holders: dict[str, int] = {}
                for record in gone:
                    for word in _words(record):
                        holders[word] = holders.get(word, 0) - 1
                c.execute(texts.delete().where(texts.c.key.in_([record.id for record in gone])))
                self._count(c, holders)
                self._total(c, _sums(gone, -1))
        self._kept = None

    def _total(self, c: Conn, sums: dict) -> None:
        """Add to the totals, and count the write."""
        c.execute(totals.update().values({totals.c[name]: totals.c[name] + value
                                          for name, value in {**sums, "revision": 1}.items()}))

    def ids(self) -> list[str]:
        with self._conn() as c:
            return c.column(sa.select(texts.c.key).order_by(texts.c.key))

    def count(self) -> int:
        return self._totals()[0]

    def clear(self) -> None:
        with self._conn(write=True) as c:
            for table in (texts, words, grams):
                c.execute(table.delete())
            c.execute(totals.update().values(documents=0, **dict.fromkeys(_SUMS, 0), revision=totals.c.revision + 1))
        self._kept = None

    # ------------------------------------------------------------ for the copy in memory

    def state(self) -> tuple[int, int]:
        """(revision, records held), read now. The revision is another after every write, by any instance."""
        with self._conn() as c:
            row = c.one(sa.select(totals.c.revision, totals.c.documents))
        return (row[0], row[1]) if row else (0, 0)

    def after(self, place: int, limit: int) -> list[tuple[int, str]]:
        """(place, id) of up to `limit` records added after this place, in the order they were added. Writers
        take turns (the store's one-writer lock), so a later record has a greater place."""
        with self._conn() as c:
            return [(row[0], row[1]) for row in c.all(
                sa.select(texts.c.rowid, texts.c.key).where(texts.c.rowid > place).order_by(texts.c.rowid).limit(limit))]

    def rows(self, place: int, limit: int) -> list[tuple[int, TextRecord]]:
        """As `after`, with each record."""
        with self._conn() as c:
            return [(row[0], self._record(row)) for row in c.all(
                sa.select(texts.c.rowid, texts.c.key, texts.c.names, texts.c.body, texts.c.examples)
                .where(texts.c.rowid > place).order_by(texts.c.rowid).limit(limit))]

    def read(self, ids: Ids[str]) -> list[TextRecord]:
        """The records of these ids that the index holds, in id order."""
        found: list[TextRecord] = []
        wanted = sorted(set(ids))
        with self._conn() as c:
            for start in range(0, len(wanted), BATCH_KEYS):
                found.extend(self._record(row) for row in c.all(
                    sa.select(texts.c.key, texts.c.names, texts.c.body, texts.c.examples)
                    .where(texts.c.key.in_(wanted[start:start + BATCH_KEYS])).order_by(texts.c.key)))
        return found

    def _record(self, row) -> TextRecord:
        return TextRecord(row["key"], *(self._read_as(row[name]) for name in ("names", "body", "examples")))

    # ------------------------------------------------------------ search

    def _totals(self) -> tuple[int, ...]:
        """(records, then the words of each field and the records that have it), read at most every
        `_TOTALS_KEPT_S` seconds: a search asks for them twice and they move by a record at a time."""
        kept = self._kept
        if kept is not None and time.monotonic() - kept[0] < _TOTALS_KEPT_S:
            return kept[1]
        with self._conn() as c:
            row = c.one(sa.select(totals.c.documents, *(totals.c[name] for name in _SUMS)))
        found = tuple(row) if row else (0,) * 7
        self._kept = (time.monotonic(), found)
        return found

    def statistics(self, asked: Sequence[str]) -> TextStatistics:
        wanted = list(dict.fromkeys(asked))
        documents, *sums = self._totals()
        held: dict[str, int] = {}
        if wanted:
            with self._conn() as c:
                for start in range(0, len(wanted), BATCH_KEYS):
                    some = [word for word in wanted[start:start + BATCH_KEYS] if len(word) <= T.KEY_CHARS]
                    held.update((row[0], row[1]) for row in c.all(
                        sa.select(words.c.term, words.c.holders).where(words.c.term.in_(some)).order_by(words.c.term)))
        return TextStatistics(documents, averages(sums[:3], sums[3:]), {word: max(held.get(word, 0), 0) for word in wanted})

    def candidates(self, asked: Sequence[str], limit: int, ids: Ids[str] | None = None) -> list[list[str]]:
        found: list[list[str]] = [[] for _ in asked]
        if not asked or limit <= 0 or (ids is not None and not ids):
            return found
        given = None if ids is None else list(ids)
        # A statement holds as many words as its parameters allow: each brings the given keys again.
        per = max(1, BATCH_KEYS // (len(given) + 2)) if given else 60
        with self._conn() as c:
            for start in range(0, len(asked), per):
                some = list(enumerate(asked[start:start + per], start))
                sql, params = self._candidates_sql(some, limit, given)
                for n, key in c.sa.execute(sa.text(sql), params):
                    found[n].append(key)
        return found

    def unsettled(self) -> set[str]:
        return set()

    def settle(self, timeout_s: float = 60.0) -> bool:
        """Wait until what was written can be found. True at once where the index is written with the record."""
        return True

    def near(self, asked: Sequence[str], limit: int = 16) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        with self._conn() as c:
            for word in dict.fromkeys(asked):
                parts = list(dict.fromkeys(trigrams(word)))
                if parts and len(word) <= T.KEY_CHARS:
                    found[word] = self._near(c, word, parts, limit)
        return found

    def _near(self, c: Conn, word: str, parts: list[str], limit: int) -> list[str]:
        shared = sa.func.count().label("shared")
        rows = c.all(sa.select(grams.c.term, shared).join(words, words.c.term == grams.c.term)
                     .where(grams.c.gram.in_(parts[:BATCH_KEYS]), words.c.holders > 0, grams.c.term != word)
                     .group_by(grams.c.term).order_by(shared.desc(), grams.c.term).limit(limit))
        return [row[0] for row in rows]

    # ------------------------------------------------------------ written per database

    def _kept_as(self, text: str) -> str:
        """A field as this database is given it."""
        return text

    def _read_as(self, text: str) -> str:
        return text

    def _count(self, c: Conn, holders: dict[str, int]) -> None:
        """Add to how many records hold each word, and keep the spelling of each word that is new."""
        changed = [{"term": word, "n": n} for word, n in sorted(holders.items()) if n]
        for start in range(0, len(changed), 5000):
            some = changed[start:start + 5000]
            document = json.dumps(some, ensure_ascii=False)
            known = set(c.sa.execute(sa.text(self._known_sql()), {"doc": document}).scalars()) if self._keeps_grams() else set()
            c.sa.execute(sa.text(self._count_sql()), {"doc": document})
            fresh = [{"gram": gram, "term": item["term"]} for item in some
                     if item["term"] not in known and item["n"] > 0 and _spelt(item["term"])
                     for gram in dict.fromkeys(trigrams(item["term"]))] if self._keeps_grams() else []
            for at in range(0, len(fresh), 20000):
                c.sa.execute(sa.text(self._grams_sql()), {"doc": json.dumps(fresh[at:at + 20000], ensure_ascii=False)})

    def _keeps_grams(self) -> bool:
        return True

    def _insert(self, c: Conn, rows: list[dict]) -> None:
        raise NotImplementedError

    def _candidates_sql(self, some, limit, given) -> tuple[str, dict]:
        raise NotImplementedError

    def _known_sql(self) -> str:
        raise NotImplementedError

    def _count_sql(self) -> str:
        raise NotImplementedError

    def _grams_sql(self) -> str:
        raise NotImplementedError


class PostgresIndex(_ServerIndex):
    """`search_texts.words` is a generated `tsvector` of the three fields (`simple`: the text is already read),
    names weighted `A`, examples `B` and the body `D`, under a GIN index. `ts_rank_cd` orders the candidates
    of a word. Spelling is looked up with `pg_trgm` when the database has the extension, and in the table of
    trigrams otherwise."""

    # ts_rank_cd's weights for D, C, B, A.
    _WEIGHTS = "{0.33, 0.33, 0.67, 1.0}"
    _SOURCE = "jsonb_to_recordset(CAST(:doc AS jsonb)) AS x({columns})"

    def __init__(self, database: Database, *, trigram_extension: bool | None = None):
        super().__init__(database)
        self._wanted = trigram_extension  # None: use it when it is there
        self._extension: str | None = None  # the schema pg_trgm's operators are in

    def _make_fulltext(self) -> None:
        name = self.db.qualified("search_texts")
        with self.db.engine.connect() as connection:
            connection.exec_driver_sql(
                f"ALTER TABLE {name} ADD COLUMN IF NOT EXISTS words tsvector GENERATED ALWAYS AS ("
                "setweight(to_tsvector('simple', names), 'A') || setweight(to_tsvector('simple', examples), 'B') || "
                "setweight(to_tsvector('simple', body), 'D')) STORED")
            connection.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS search_texts_words ON {name} USING GIN (words)")
            connection.commit()
            self._extension = None if self._wanted is False else self._trigrams(connection)

    def describe(self) -> str:
        return "tsvector with a GIN index; spelling by " + ("pg_trgm" if self._has_trigrams() else "a trigram table")

    def _has_trigrams(self) -> bool:
        if self._wanted is False:
            return False
        with self.db.engine.connect() as connection:
            return connection.exec_driver_sql("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'").first() is not None

    def _has_fulltext(self) -> bool:
        with self.db.engine.connect() as connection:
            return connection.execute(sa.text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = :schema AND table_name = 'search_texts' "
                "AND column_name = 'words'"), {"schema": self.db.schema}).first() is not None

    def _trigrams(self, connection: sa.Connection) -> str | None:
        """The schema of `pg_trgm` when the database has it, with its index on the words made. An administrator
        enables the extension; a role that may create it is not assumed."""
        schema = connection.exec_driver_sql(
            "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
            "WHERE e.extname = 'pg_trgm'").scalar()
        if schema is None:
            return None
        quote = self.db.engine.dialect.identifier_preparer.quote
        connection.exec_driver_sql(
            f"CREATE INDEX IF NOT EXISTS search_words_spelling ON {self.db.qualified('search_words')} "
            f"USING GIN (term {quote(schema)}.gin_trgm_ops)")
        connection.commit()
        return schema

    def _keeps_grams(self) -> bool:
        return self._extension is None

    def _near(self, c: Conn, word: str, parts: list[str], limit: int) -> list[str]:
        if self._extension is None:
            return super()._near(c, word, parts, limit)
        # pg_trgm's index finds the words that hold one of the runs (`LIKE '%run%'`). They are ordered by how
        # many of the runs each holds, as the trigram table orders them: its own similarity is another measure.
        params = {"word": word, "limit": limit}
        params.update({f"g{n}": part for n, part in enumerate(parts)})
        params.update({f"p{n}": f"%{part}%" for n, part in enumerate(parts)})
        shared = " + ".join(f"CAST(strpos(term, :g{n}) > 0 AS integer)" for n in range(len(parts)))
        holds = " OR ".join(f"term LIKE :p{n}" for n in range(len(parts)))
        return list(c.sa.execute(sa.text(
            f"SELECT term FROM (SELECT term, {shared} AS shared FROM {self.db.qualified('search_words')} "
            f"WHERE ({holds}) AND holders > 0 AND term <> :word AND char_length(term) >= {_SPELT} "
            "AND term !~ '^[0-9]+$') s ORDER BY shared DESC, term LIMIT :limit"), params).scalars())

    def _insert(self, c: Conn, rows: list[dict]) -> None:
        source = self._SOURCE.format(columns="key text, names text, body text, examples text, written text")
        c.sa.execute(sa.text(
            f"INSERT INTO {self.db.qualified('search_texts')} (key, names, body, examples, written) "
            f"SELECT x.key, x.names, x.body, x.examples, x.written FROM {source}"),
            {"doc": json.dumps(rows, ensure_ascii=False)})

    def _candidates_sql(self, some, limit, given) -> tuple[str, dict]:
        name = self.db.qualified("search_texts")
        params: dict = {"k": limit, "weights": self._WEIGHTS}
        among = ""
        if given is not None:
            among = " AND key IN (" + ", ".join(f":i{n}" for n in range(len(given))) + ")"
            params.update({f"i{n}": key for n, key in enumerate(given)})
        branches = []
        for n, word in some:
            params[f"w{n}"] = word
            query = f"plainto_tsquery('simple', :w{n})"
            # 1: the rank is divided by 1 + the logarithm of the record's length.
            branches.append(
                f"(SELECT {n} AS word, key FROM {name} WHERE words @@ {query}{among} "
                f"ORDER BY ts_rank_cd(CAST(:weights AS real[]), words, {query}, 1) DESC, key LIMIT :k)")
        return " UNION ALL ".join(branches), params

    def _known_sql(self) -> str:
        source = self._SOURCE.format(columns="term text, n integer")
        return f"SELECT w.term FROM {self.db.qualified('search_words')} w JOIN {source} ON x.term = w.term"

    def _count_sql(self) -> str:
        source = self._SOURCE.format(columns="term text, n integer")
        return (f"INSERT INTO {self.db.qualified('search_words')} AS w (term, holders) SELECT x.term, x.n FROM {source} "
                "ON CONFLICT (term) DO UPDATE SET holders = w.holders + EXCLUDED.holders")

    def _grams_sql(self) -> str:
        source = self._SOURCE.format(columns="gram text, term text")
        return (f"INSERT INTO {self.db.qualified('search_grams')} (gram, term) SELECT x.gram, x.term FROM {source} "
                "ON CONFLICT DO NOTHING")


# SQL Server's word breaker reads a run of digits as a number, so `00003` and `3` are one word to it. A number
# is therefore kept as letters (`zqd` and a letter for each digit), and a word that begins `zqd` is kept with
# the mark doubled so nothing reads back as a number that was not one.
_MARK = "zqd"
_NUMBER = re.compile(r"(?<![^ ])\d+(?![^ ])")
_MARKED = re.compile(rf"(?<![^ ]){_MARK}[^ ]*")
_LETTERS = "abcdefghij"


def _number_out(word: str) -> str:
    return _MARK + "".join(_LETTERS[int(digit)] for digit in word)


def _encode(text: str) -> str:
    return _NUMBER.sub(lambda m: _number_out(m[0]), _MARKED.sub(lambda m: _MARK + m[0], text))


def _decode_word(word: str) -> str:
    rest = word[len(_MARK):]
    if rest.startswith(_MARK):
        return rest
    return "".join(str(_LETTERS.index(letter)) for letter in rest) if rest and set(rest) <= set(_LETTERS) else word


def _decode(text: str) -> str:
    return _MARKED.sub(lambda m: _decode_word(m[0]), text)


class SqlServerIndex(_ServerIndex):
    """A full-text index over the three fields of `search_texts`, with the neutral word breaker (the text is
    already read) and no stop list, in a full-text catalog named for the schema. `CONTAINSTABLE` gives the
    records of a word, its rank ordering them.

    SQL Server fills a full-text index in the background, after the transaction that wrote the rows. Until it
    has, `unsettled` names the records written in the last `SETTLE_S` seconds so a search reads those itself.
    Spelling is looked up in the table of trigrams."""

    _SOURCE = "OPENJSON(:doc) WITH ({columns}) AS x"
    _TERM = f"term NVARCHAR({T.KEY_CHARS}) COLLATE Latin1_General_100_BIN2 '$.term'"

    @property
    def catalog(self) -> str:
        return self.db.fulltext_catalog

    def describe(self) -> str:
        return f"full-text index in catalog {self.catalog}; spelling by a trigram table"

    def _has_fulltext(self) -> bool:
        with self.db.engine.connect() as connection:
            return connection.execute(sa.text("SELECT 1 FROM sys.fulltext_indexes WHERE object_id = OBJECT_ID(:name)"),
                                      {"name": self.db.qualified("search_texts")}).first() is not None

    def _installed(self, connection: sa.Connection) -> bool:
        return bool(connection.execute(sa.text("SELECT CAST(FULLTEXTSERVICEPROPERTY('IsFullTextInstalled') AS INT)")).scalar())

    def problems(self) -> list[str]:
        with self.db.engine.connect() as connection:
            if not self._installed(connection):
                return ["Full-Text Search is not installed on this SQL Server instance, and word search needs it. "
                        "Azure SQL Database has it; on a server of your own add the Full-Text Search feature "
                        "(the mssql-server-fts package on Linux)."]
            allowed = connection.execute(sa.text(
                "SELECT CAST(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CREATE FULLTEXT CATALOG') AS INT)")).scalar()
            exists = connection.execute(sa.text("SELECT 1 FROM sys.fulltext_catalogs WHERE name = :name"),
                                        {"name": self.catalog}).first()
            if not allowed and not exists:
                return [f"This login may not create a full-text catalog, and word search needs one named "
                        f"{self.catalog}. Grant CREATE FULLTEXT CATALOG on the database, or have an "
                        "administrator create the catalog."]
        return []

    def _make_fulltext(self) -> None:
        name = self.db.qualified("search_texts")
        quote = self.db.engine.dialect.identifier_preparer.quote
        # Full-text DDL cannot run inside a transaction.
        with self.db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            if not self._installed(connection):
                raise RuntimeError(self.problems()[0])

            def missing(sql: str, value: str) -> bool:
                return connection.execute(sa.text(sql), {"name": value}).first() is None

            catalog = "SELECT 1 FROM sys.fulltext_catalogs WHERE name = :name"
            index = "SELECT 1 FROM sys.fulltext_indexes WHERE object_id = OBJECT_ID(:name)"
            for sql, value, make in (
                    (catalog, self.catalog, f"CREATE FULLTEXT CATALOG {quote(self.catalog)}"),
                    (index, name, f"CREATE FULLTEXT INDEX ON {name} (names LANGUAGE 0, body LANGUAGE 0, examples LANGUAGE 0) "
                                  f"KEY INDEX search_texts_rowid ON {quote(self.catalog)} "
                                  "WITH (CHANGE_TRACKING AUTO, STOPLIST OFF)")):
                if missing(sql, value):
                    try:
                        connection.exec_driver_sql(make)
                    except sa.exc.DBAPIError:
                        if missing(sql, value):  # not made by another process meanwhile
                            raise

    def _kept_as(self, text: str) -> str:
        return _encode(text)

    def _read_as(self, text: str) -> str:
        return _decode(text)

    def _insert(self, c: Conn, rows: list[dict]) -> None:
        source = self._SOURCE.format(columns=(
            f"[key] NVARCHAR({T.KEY_CHARS}) COLLATE Latin1_General_100_BIN2 '$.key', names NVARCHAR(MAX) '$.names', "
            f"body NVARCHAR(MAX) '$.body', examples NVARCHAR(MAX) '$.examples', "
            f"written NVARCHAR({T.LABEL_CHARS}) COLLATE Latin1_General_100_BIN2 '$.written'"))
        c.sa.execute(sa.text(
            f"INSERT INTO {self.db.qualified('search_texts')} ([key], names, body, examples, written) "
            f"SELECT x.[key], x.names, x.body, x.examples, x.written FROM {source}"),
            {"doc": json.dumps(rows, ensure_ascii=False)})

    def _candidates_sql(self, some, limit, given) -> tuple[str, dict]:
        name = self.db.qualified("search_texts")
        params: dict = {"k": limit}
        among = ""
        if given is not None:
            among = " WHERE t.[key] IN (" + ", ".join(f":i{n}" for n in range(len(given))) + ")"
            params.update({f"i{n}": key for n, key in enumerate(given)})
        # With records given, the index's own cut would be made before they are chosen among.
        cut = "" if given is not None else ", :k"
        branches = []
        for n, word in some:
            params[f"w{n}"] = '"' + _encode(word).replace('"', "") + '"'
            branches.append(
                f"SELECT {n} AS word, q.[key] FROM (SELECT TOP (:k) t.[key] FROM "
                f"CONTAINSTABLE({name}, (names, body, examples), :w{n}, LANGUAGE 0{cut}) c "
                f"JOIN {name} t ON t.rowid = c.[KEY]{among} ORDER BY c.[RANK] DESC, t.[key]) q")
        return " UNION ALL ".join(branches), params

    def _pending(self, c: Conn) -> bool:
        row = c.sa.execute(sa.text(
            "SELECT CAST(OBJECTPROPERTYEX(OBJECT_ID(:name), 'TableFulltextPendingChanges') AS INT), "
            "CAST(OBJECTPROPERTYEX(OBJECT_ID(:name), 'TableFulltextPopulateStatus') AS INT)"),
            {"name": self.db.qualified("search_texts")}).first()
        return bool(row and (row[0] or row[1]))

    def unsettled(self) -> set[str]:
        with self._conn() as c:
            if not self._pending(c):
                return set()
            cutoff = timestamp(datetime.now(timezone.utc) - timedelta(seconds=SETTLE_S))
            return set(c.column(sa.select(texts.c.key).where(texts.c.written > cutoff).order_by(texts.c.key)))

    def settle(self, timeout_s: float = 60.0) -> bool:
        deadline, quiet = time.monotonic() + timeout_s, 0
        while time.monotonic() < deadline:
            with self._conn() as c:
                quiet = 0 if self._pending(c) else quiet + 1
            if quiet >= 2:
                return True
            time.sleep(0.05)
        return False

    def _known_sql(self) -> str:
        source = self._SOURCE.format(columns=f"{self._TERM}, n INT '$.n'")
        return f"SELECT w.term FROM {self.db.qualified('search_words')} w JOIN {source} ON x.term = w.term"

    def _count_sql(self) -> str:
        source = self._SOURCE.format(columns=f"{self._TERM}, n INT '$.n'")
        return (f"MERGE {self.db.qualified('search_words')} AS w USING (SELECT term, n FROM {source}) AS s "
                "ON w.term = s.term WHEN MATCHED THEN UPDATE SET holders = w.holders + s.n "
                "WHEN NOT MATCHED THEN INSERT (term, holders) VALUES (s.term, s.n);")

    def _grams_sql(self) -> str:
        source = self._SOURCE.format(columns=(
            f"gram NVARCHAR({T.LABEL_CHARS}) COLLATE Latin1_General_100_BIN2 '$.gram', {self._TERM}"))
        table = self.db.qualified("search_grams")
        return (f"INSERT INTO {table} (gram, term) SELECT x.gram, x.term FROM {source} "
                f"WHERE NOT EXISTS (SELECT 1 FROM {table} g WHERE g.gram = x.gram AND g.term = x.term)")
