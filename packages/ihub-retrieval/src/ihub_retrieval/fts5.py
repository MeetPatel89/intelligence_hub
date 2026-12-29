"""A full-text index in SQLite: FTS5, in a file or in memory.

What SQLite gives is used as it is: an FTS5 table holds the words (`unicode61`, which splits the already read
text on spaces), its `bm25` ranks the candidates of a word with the names weighted over the examples and the
body, `fts5vocab` says how many records hold each word, and a second FTS5 table with the `trigram` tokenizer
finds the words spelt like a misspelt one. Only the number of records and the average field lengths are kept
by this class, in one row, since FTS5 does not give them to SQL. The row also counts the writes, and with
`after`, `rows` and `read` that lets a copy of the index kept elsewhere follow it.
"""
from __future__ import annotations

from collections.abc import Collection as Ids, Iterator, Sequence
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import queue
import secrets
import sqlite3
from threading import Lock
import weakref

from ihub_core import TextRecord, TextStatistics

from .ranking import averages, length

READERS = 4
# Bound parameters of one statement stay under SQLite's oldest limit (999) and this project's own (500).
BATCH = 400
# bm25's column weights: names, body, examples. They only order the candidates of one word.
_RANK = "bm25(words, 3.0, 1.0, 2.0)"
_serial = itertools.count(1)
# The layout of an index file (`PRAGMA user_version`). A file of another layout is emptied and made again: it
# holds nothing that is not made from the catalog and the source schema.
LAYOUT = 2
_TABLES = ("vocabulary", "words", "spellings", "spelt", "texts", "totals")
# `texts.id` only ever grows (AUTOINCREMENT), so a reader that has seen the rows up to an id finds what was
# added since after it. `revision` goes up with every write.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS texts (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(names, body, examples, tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS vocabulary USING fts5vocab(words, 'row');
CREATE VIRTUAL TABLE IF NOT EXISTS spellings USING fts5(term, tokenize='trigram');
CREATE TABLE IF NOT EXISTS spelt (term TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS totals (one INTEGER PRIMARY KEY CHECK (one = 1), documents INTEGER NOT NULL,
                                   names INTEGER NOT NULL, body INTEGER NOT NULL, examples INTEGER NOT NULL,
                                   named INTEGER NOT NULL, bodied INTEGER NOT NULL, exampled INTEGER NOT NULL,
                                   revision INTEGER NOT NULL);
"""
# Adds to the totals: the words of each field, and the records that have the field.
_TOTAL = ("UPDATE totals SET documents = documents + ?, names = names + ?, body = body + ?, examples = examples + ?, "
          "named = named + ?, bodied = bodied + ?, exampled = exampled + ?")
_WRITTEN = "UPDATE totals SET revision = revision + 1"


def first_revision() -> int:
    """Where an index starts counting its writes: somewhere of its own, so an index that was dropped and made
    again is not taken for the one before it by a reader that remembers a revision."""
    return secrets.randbits(40)


def _close(connections: list[sqlite3.Connection]) -> None:
    for conn in connections:
        conn.close()


def trigrams(word: str) -> list[str]:
    return [word[i:i + 3] for i in range(len(word) - 2)]


class Fts5Index:
    """`path` is the index's file; without one the index lives in memory and goes with the object.

    `read_only` opens a file that exists, of this layout, for reading only: SQLite refuses every write
    (`mode=ro`), and nothing is made or emptied. A tool reads another deployment's index this way."""

    def __init__(self, path: Path | str | None = None, *, read_only: bool = False):
        self.path = None if path is None else Path(path)
        if read_only and (self.path is None or not self.path.is_file()):
            raise FileNotFoundError(f"No word index to read at {self.path}")
        self._shared = path is not None or sqlite3.sqlite_version_info >= (3, 36)
        if self.path is None:
            # SQLite's `memdb` VFS lets several connections read one in-memory database (3.36 and later).
            self._uri = f"file:/ihub-words-{os.getpid()}-{next(_serial)}?vfs=memdb" if self._shared else ":memory:"
        elif read_only:
            self._uri = self.path.resolve().as_uri() + "?mode=ro"
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._uri = self.path.resolve().as_uri()
        self._connections: list[sqlite3.Connection] = []
        self._idle: "queue.LifoQueue[sqlite3.Connection]" = queue.LifoQueue()
        self._lock, self._writing = Lock(), Lock()
        weakref.finalize(self, _close, self._connections)
        conn = self._connect()
        if read_only:
            layout = conn.execute("PRAGMA user_version").fetchone()[0]
            if layout != LAYOUT:
                raise ValueError(f"The word index at {self.path} has layout {layout}, not {LAYOUT}")
            self._idle.put(conn)
            return
        try:
            if self.path is not None:
                conn.execute("PRAGMA journal_mode=WAL")
            self._make(conn)
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                f"Word search needs SQLite's FTS5 with the trigram tokenizer (SQLite 3.34 or later); this "
                f"Python has SQLite {sqlite3.sqlite_version}: {exc}. Use a Python from python.org or uv.") from exc
        self._idle.put(conn)

    def _make(self, conn: sqlite3.Connection) -> None:
        """Create what is missing, after emptying a file of another layout. Two processes opening one file
        take turns here."""
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] != LAYOUT:
                for table in _TABLES:
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute("INSERT OR IGNORE INTO totals VALUES (1, 0, 0, 0, 0, 0, 0, 0, ?)", (first_revision(),))
            conn.execute(f"PRAGMA user_version = {LAYOUT}")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    # ------------------------------------------------------------ connections

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._uri, uri=True, check_same_thread=False, isolation_level=None, timeout=5)
        self._connections.append(conn)
        return conn

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        try:
            conn = self._idle.get_nowait()
        except queue.Empty:
            with self._lock:
                conn = self._connect() if self._shared and len(self._connections) < READERS else None
            if conn is None:
                conn = self._idle.get()
        try:
            yield conn
        finally:
            self._idle.put(conn)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._writing, self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ------------------------------------------------------------ records

    def has(self, ids: Ids[str]) -> set[str]:
        found: set[str] = set()
        wanted = list(ids)
        with self._conn() as conn:
            for start in range(0, len(wanted), BATCH):
                some = wanted[start:start + BATCH]
                found.update(key for key, in conn.execute(
                    f"SELECT key FROM texts WHERE key IN ({','.join('?' * len(some))})", some))
        return found

    def add(self, records: Sequence[TextRecord]) -> None:
        new = {record.id: record for record in records}
        if not new:
            return
        with self._write() as conn:
            for start in range(0, len(new), BATCH):
                some = list(new)[start:start + BATCH]
                for key, in conn.execute(f"SELECT key FROM texts WHERE key IN ({','.join('?' * len(some))})", some):
                    del new[key]
            sums, having = [0, 0, 0], [0, 0, 0]
            words: set[str] = set()
            for record in new.values():
                rowid = conn.execute("INSERT INTO texts(key) VALUES (?)", (record.id,)).lastrowid
                fields = (record.names, record.body, record.examples)
                conn.execute("INSERT INTO words(rowid, names, body, examples) VALUES (?, ?, ?, ?)", (rowid, *fields))
                for n, text in enumerate(fields):
                    sums[n] += length(text)
                    having[n] += bool(text)
                    words.update(text.split(" "))
            words.discard("")
            if new:
                conn.execute(_TOTAL, (len(new), *sums, *having))
                conn.execute(_WRITTEN)
            self._spell(conn, words)

    def _spell(self, conn: sqlite3.Connection, words: set[str]) -> None:
        """Keep each new word once in the table that spelling is looked up in. A word stays there after the
        last record that held it has gone, and `near` then leaves it out."""
        wanted = sorted(word for word in words if len(word) >= 4 and not word.isdigit())
        for start in range(0, len(wanted), BATCH):
            some = wanted[start:start + BATCH]
            known = {term for term, in conn.execute(
                f"SELECT term FROM spelt WHERE term IN ({','.join('?' * len(some))})", some)}
            fresh = [(word,) for word in some if word not in known]
            conn.executemany("INSERT INTO spelt(term) VALUES (?)", fresh)
            conn.executemany("INSERT INTO spellings(term) VALUES (?)", fresh)

    def delete(self, ids: Sequence[str]) -> None:
        wanted = list(dict.fromkeys(ids))
        if not wanted:
            return
        with self._write() as conn:
            for start in range(0, len(wanted), BATCH):
                some = wanted[start:start + BATCH]
                rows = conn.execute(
                    "SELECT t.id, w.names, w.body, w.examples FROM texts t JOIN words w ON w.rowid = t.id "
                    f"WHERE t.key IN ({','.join('?' * len(some))})", some).fetchall()
                for rowid, *fields in rows:
                    conn.execute("DELETE FROM words WHERE rowid = ?", (rowid,))
                    conn.execute("DELETE FROM texts WHERE id = ?", (rowid,))
                    conn.execute(_TOTAL, (-1, *(-length(text) for text in fields), *(-bool(text) for text in fields)))
                if rows:
                    conn.execute(_WRITTEN)

    def ids(self) -> list[str]:
        with self._conn() as conn:
            return [key for key, in conn.execute("SELECT key FROM texts ORDER BY key")]

    def count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT documents FROM totals").fetchone()[0]

    def clear(self) -> None:
        with self._write() as conn:
            for table in ("words", "texts", "spellings", "spelt"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("UPDATE totals SET documents = 0, names = 0, body = 0, examples = 0, named = 0, bodied = 0, "
                         "exampled = 0, revision = revision + 1")

    # ------------------------------------------------------------ for a copy kept elsewhere

    def state(self) -> tuple[int, int]:
        """(revision, records held). The revision is another after every write, by any process."""
        with self._conn() as conn:
            return conn.execute("SELECT revision, documents FROM totals").fetchone()

    def after(self, place: int, limit: int) -> list[tuple[int, str]]:
        """(place, id) of up to `limit` records added after this place, in the order they were added. A
        record's place never changes and a later record has a greater one."""
        with self._conn() as conn:
            return conn.execute("SELECT id, key FROM texts WHERE id > ? ORDER BY id LIMIT ?", (place, limit)).fetchall()

    def rows(self, place: int, limit: int) -> list[tuple[int, TextRecord]]:
        """As `after`, with each record."""
        with self._conn() as conn:
            return [(rowid, TextRecord(key, *fields)) for rowid, key, *fields in conn.execute(
                "SELECT t.id, t.key, w.names, w.body, w.examples FROM texts t JOIN words w ON w.rowid = t.id "
                "WHERE t.id > ? ORDER BY t.id LIMIT ?", (place, limit))]

    def read(self, ids: Ids[str]) -> list[TextRecord]:
        """The records of these ids that the index holds, in id order."""
        found: list[TextRecord] = []
        wanted = sorted(set(ids))
        with self._conn() as conn:
            for start in range(0, len(wanted), BATCH):
                some = wanted[start:start + BATCH]
                found.extend(TextRecord(key, *fields) for key, *fields in conn.execute(
                    "SELECT t.key, w.names, w.body, w.examples FROM texts t JOIN words w ON w.rowid = t.id "
                    f"WHERE t.key IN ({','.join('?' * len(some))}) ORDER BY t.key", some))
        return found

    # ------------------------------------------------------------ search

    def statistics(self, words: Sequence[str]) -> TextStatistics:
        wanted = list(dict.fromkeys(words))
        with self._conn() as conn:
            documents, *sums = conn.execute(
                "SELECT documents, names, body, examples, named, bodied, exampled FROM totals").fetchone()
            holders: dict[str, int] = {}
            for start in range(0, len(wanted), BATCH):
                some = wanted[start:start + BATCH]
                holders.update(conn.execute(
                    f"SELECT term, doc FROM vocabulary WHERE term IN ({','.join('?' * len(some))})", some))
        return TextStatistics(documents, averages(sums[:3], sums[3:]), {word: holders.get(word, 0) for word in wanted})

    def candidates(self, words: Sequence[str], limit: int, ids: Ids[str] | None = None) -> list[list[str]]:
        found: list[list[str]] = [[] for _ in words]
        if not words or limit <= 0 or (ids is not None and not ids):
            return found
        among, given = "", []
        if ids is not None:
            given = list(ids)
            among = f" AND words.rowid IN (SELECT id FROM texts WHERE key IN ({','.join('?' * len(given))}))"
        one = (f"SELECT {{n}} AS word, key FROM (SELECT texts.key AS key FROM words JOIN texts ON texts.id = words.rowid "
               f"WHERE words MATCH ?{among} ORDER BY {_RANK}, texts.key LIMIT ?)")
        # A statement holds as many words as its parameters allow: each brings its own and the ids again.
        per = max(1, BATCH // (len(given) + 2)) if given else 100
        with self._conn() as conn:
            for start in range(0, len(words), per):
                some = list(enumerate(words[start:start + per], start))
                sql = " UNION ALL ".join(one.format(n=n) for n, _ in some)
                params = [value for _, word in some for value in (f'"{word}"', *given, limit)]
                for n, key in conn.execute(sql, params):
                    found[n].append(key)
        return found

    def unsettled(self) -> set[str]:
        return set()  # FTS5 is written with the record

    def near(self, words: Sequence[str], limit: int = 16) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        with self._conn() as conn:
            for word in dict.fromkeys(words):
                grams = list(dict.fromkeys(trigrams(word)))
                if not grams:
                    continue
                # The trigram index finds the words that share a run; how many of the runs each holds is counted
                # here, since FTS5's own rank is not that count. Of those, the words a record still holds.
                shared = " + ".join("(instr(term, ?) > 0)" for _ in grams)
                rows = conn.execute(
                    f"SELECT s.term FROM (SELECT term, {shared} AS shared FROM spellings WHERE spellings MATCH ?) s "
                    "JOIN vocabulary v ON v.term = s.term WHERE s.term <> ? ORDER BY s.shared DESC, s.term LIMIT ?",
                    (*grams, " OR ".join(f'"{gram}"' for gram in grams), word, limit)).fetchall()
                found[word] = [term for term, in rows]
        return found
