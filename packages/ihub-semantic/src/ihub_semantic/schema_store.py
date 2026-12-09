"""The saved schema of a source: what discovery read, kept in memory and in a SQLite file beside the catalog.

A snapshot holds one entry per table or view of one source schema: its public description (the shape
`SqlSource.discover` returns), the constraint-level foreign keys and unique keys `SqlSource.foreign_keys` needs,
and a fingerprint of its definition. Discovery compares fingerprints read from the source with the saved ones and
reflects only what changed. Each reflected batch is written at once, so a discovery that stops part way resumes
where it was and a restarted server reads the file instead of reflecting the source again.

Lists returned by `tables` are shared between callers: treat them as read-only. `get` returns a copy.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
import sqlite3
import threading
import time

VERSION = 1
FILE = "source_schema.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (
 source TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, fingerprint TEXT NOT NULL,
 body TEXT NOT NULL, extra TEXT NOT NULL, PRIMARY KEY (source, key));
CREATE TABLE IF NOT EXISTS state (source TEXT PRIMARY KEY, body TEXT NOT NULL);
"""


@dataclass
class Entry:
    name: str
    kind: str  # "table" or "view"
    fingerprint: str
    body: str  # JSON: {"name", "columns", "foreign_keys"}
    extra: str  # JSON: {"constraints": [...], "unique": [[column, ...], ...]}
    _parsed: dict | None = field(default=None, repr=False)
    _extra: dict | None = field(default=None, repr=False)

    def parsed(self) -> dict:
        if self._parsed is None:
            self._parsed = json.loads(self.body)
        return self._parsed

    def parsed_extra(self) -> dict:
        if self._extra is None:
            self._extra = json.loads(self.extra)
        return self._extra


def key_of(name: str) -> str:
    return name.casefold()


class Snapshot:
    """The saved schema of one source. `path` None keeps it in memory only. `source` identifies the database and
    schema, so sources sharing a file keep separate snapshots."""

    def __init__(self, path: Path | None, source: str):
        self.path, self.source = path, source
        self.entries: dict[str, Entry] = {}
        self.state: dict = {"state": "empty", "done": 0, "total": 0, "skipped": [], "error": None,
                            "refreshed_at": None, "seconds": None}
        self.generation = 0
        self._lock = threading.Lock()
        self._write = threading.Lock()  # the connection
        self._db: sqlite3.Connection | None = None
        self._tables: tuple[int, list[dict]] | None = None
        self._counts: tuple[int, dict] | None = None
        if path is not None and path.exists():
            with self._conn() as c:
                if c.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    return  # Another layout: start empty and read the source again.
                for row in c.execute("SELECT key, name, kind, fingerprint, body, extra FROM objects WHERE source = ?",
                                     (source,)):
                    self.entries[row[0]] = Entry(*row[1:])
                found = c.execute("SELECT body FROM state WHERE source = ?", (source,)).fetchone()
            if found:
                self.state.update(json.loads(found[0]))
                if self.state["state"] in ("reading", "checking"):
                    self.state["state"] = "partial"  # The server stopped while reading.

    @contextmanager
    def _conn(self):
        """The snapshot's one connection, kept open (closing the last connection checkpoints the log), in a
        transaction that commits on success."""
        with self._write:
            if self._db is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
                conn.execute("PRAGMA synchronous=NORMAL")  # A cache: losing the last batch to a power cut is harmless.
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != VERSION:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript("DROP TABLE IF EXISTS objects; DROP TABLE IF EXISTS state;" if version else "")
                    conn.executescript(SCHEMA + f"PRAGMA user_version={VERSION};")
                self._db = conn
            with self._db:
                yield self._db

    def close(self) -> None:
        with self._write:
            if self._db is not None:
                self._db.close()
                self._db = None

    # ------------------------------------------------------------ reads

    @property
    def usable(self) -> bool:
        """Something was read, even if not all of it."""
        return bool(self.entries) or self.state["state"] in ("ready", "partial")

    def fingerprint(self, key: str) -> str | None:
        entry = self.entries.get(key)
        return entry.fingerprint if entry else None

    def get(self, name: str, *, views: bool = True) -> dict | None:
        entry = self.entries.get(key_of(name))
        if entry is None or (entry.kind == "view" and not views):
            return None
        return json.loads(entry.body)

    def entry(self, name: str) -> Entry | None:
        return self.entries.get(key_of(name))

    def tables(self) -> list[dict]:
        """Physical tables, sorted by name. Shared: do not change them."""
        with self._lock:
            if self._tables and self._tables[0] == self.generation:
                return self._tables[1]
            entries = sorted((e for e in self.entries.values() if e.kind == "table"), key=lambda e: e.name)
            built = [e.parsed() for e in entries]
            self._tables = (self.generation, built)
            return built

    def keys(self) -> list[str]:
        with self._lock:
            return list(self.entries)

    def all(self) -> list[Entry]:
        with self._lock:
            return list(self.entries.values())

    def counts(self) -> dict:
        with self._lock:
            if self._counts and self._counts[0] == self.generation:
                return self._counts[1]
            entries, generation = list(self.entries.values()), self.generation
        tables = [e for e in entries if e.kind == "table"]
        counted = {"tables": len(tables), "views": len(entries) - len(tables),
                   "columns": sum(len(e.parsed()["columns"]) for e in tables)}
        self._counts = (generation, counted)
        return counted

    # ------------------------------------------------------------ writes

    def put(self, entries: dict[str, Entry], **state) -> None:
        """Save entries, and changes to the state with them in one transaction."""
        with self._lock:
            self.entries.update(entries)
            self.generation += 1
            if state:
                self.state = {**self.state, **state}
            body = json.dumps(self.state)
        if self.path is not None and (entries or state):
            with self._conn() as c:
                c.executemany("INSERT OR REPLACE INTO objects VALUES (?,?,?,?,?,?,?)",
                              [(self.source, k, e.name, e.kind, e.fingerprint, e.body, e.extra)
                               for k, e in entries.items()])
                if state:
                    c.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (self.source, body))

    def remove(self, keys: list[str]) -> None:
        if not keys:
            return
        with self._lock:
            for k in keys:
                self.entries.pop(k, None)
            self.generation += 1
        if self.path is not None:
            with self._conn() as c:
                c.executemany("DELETE FROM objects WHERE source = ? AND key = ?", [(self.source, k) for k in keys])

    def update_state(self, **changes) -> None:
        with self._lock:
            self.state = {**self.state, **changes}  # Readers hold the previous dict, never a half-updated one.
            body = json.dumps(self.state)
        if self.path is not None:
            with self._conn() as c:
                c.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (self.source, body))


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
