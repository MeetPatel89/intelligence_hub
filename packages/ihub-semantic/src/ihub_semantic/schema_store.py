"""The saved schema of a source: what discovery read, kept in memory once, in its saved form, and in the
deployment's store (`storage`): a SQLite file beside the catalog, or tables of its PostgreSQL or Azure SQL
database.

A snapshot holds one entry per table or view of one source schema: its public description (the shape
`SqlSource.discover` returns), the constraint-level foreign keys and unique keys `SqlSource.foreign_keys` needs,
and a fingerprint of its definition. Discovery compares fingerprints read from the source with the saved ones and
reflects only what changed. Each reflected batch is written at once, so a discovery that stops part way resumes
where it was and a restarted server reads what was saved instead of reflecting the source again.

An entry is held as the JSON it is saved as and parsed for whoever asks, so the schema is in memory once, in
its most compact form, however many readers there are. `tables` is a sequence over the entries, not a parsed
list; each table it yields, like `get`, is the caller's own.

The store also keeps the results of data checks and tests (`ihub_semantic.checks`), keyed by a digest of what
each one read, since they describe this source's data. Results older than `RESULT_DAYS` are dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import itertools
import json
from pathlib import Path
import threading
import time

import sqlalchemy as sa

from . import storage
from .storage.tables import SNAPSHOT, objects, results as kept_results, state as states

# The layout of `objects` and `state`. A snapshot saved at another version is dropped and read from the source
# again. `results` was added beside them without changing it, so an existing snapshot is kept.
VERSION = 1
FILE = "source_schema.db"
RESULT_DAYS = 30
RESULT_BATCH = 400  # keys named in one statement, under the 500-parameter rule


@dataclass
class Entry:
    name: str
    kind: str  # "table" or "view"
    fingerprint: str
    body: str  # JSON: {"name", "columns", "foreign_keys"}
    extra: str  # JSON: {"constraints": [...], "unique": [[column, ...], ...]}
    _columns: int | None = field(default=None, repr=False)
    _refs: tuple[str, ...] | None = field(default=None, repr=False)

    def parsed(self) -> dict:
        """The public description, parsed for this caller. Nothing parsed is kept."""
        return json.loads(self.body)

    def parsed_extra(self) -> dict:
        return json.loads(self.extra)

    @property
    def columns(self) -> int:
        """How many columns it has: a number kept in place of the parsed columns."""
        if self._columns is None:
            self._columns = len(self.parsed()["columns"])
        return self._columns

    @property
    def refs(self) -> tuple[str, ...]:
        """Casefolded names of the tables its foreign keys refer to, so a search for the keys of some tables
        parses only the entries that can hold one."""
        if self._refs is None:
            self._refs = tuple(sorted({fk["ref_table"].casefold() for fk in self.parsed_extra()["constraints"]}))
        return self._refs


def key_of(name: str) -> str:
    return name.casefold()


class Tables(Sequence):
    """The physical tables of one snapshot revision, sorted by name. Each table is parsed from its saved form
    when it is read and belongs to the reader, so walking the schema keeps nothing in memory.

    `tag` names the revision: what is derived from the tables (search documents, index signatures, a name index)
    is kept under the tag instead of the tables or a digest of them."""

    def __init__(self, entries: Sequence[Entry], tag: str):
        self._entries, self.tag = tuple(entries), tag

    def __len__(self) -> int:
        return len(self._entries)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [entry.parsed() for entry in self._entries[index]]
        return self._entries[index].parsed()

    def __iter__(self):
        return (entry.parsed() for entry in self._entries)

    def __eq__(self, other):
        if isinstance(other, Tables):
            return [e.body for e in self._entries] == [e.body for e in other._entries]
        if isinstance(other, (list, tuple)):
            return len(other) == len(self) and list(self) == list(other)
        return NotImplemented

    __hash__ = None

    def __repr__(self) -> str:
        return f"Tables({len(self)} tables, {self.tag})"

    @property
    def names(self) -> list[str]:
        return [entry.name for entry in self._entries]


_serial = itertools.count(1)


class Snapshot:
    """The saved schema of one source. `path` None keeps it in memory only. Otherwise it is saved in the
    deployment's store, where `path` is the file of a deployment that keeps its state in SQLite; `file` saves
    it in the SQLite file at `path` whatever that store is. `source` identifies the database and schema, so
    sources sharing a store keep separate snapshots."""

    def __init__(self, path: Path | None, source: str, *, file: bool = False):
        self.path, self.source = path, source
        self.entries: dict[str, Entry] = {}
        self.state: dict = {"state": "empty", "done": 0, "total": 0, "skipped": [], "error": None,
                            "refreshed_at": None, "seconds": None}
        self.generation = 0
        self.revision = 0  # raised when the saved objects change, not when only the state does
        self._serial = next(_serial)
        self._lock = threading.Lock()
        self._results: dict[str, dict] = {}  # when kept in memory only
        self._tables: tuple[int, Tables] | None = None
        self._counts: tuple[int, dict] | None = None
        self._held: storage.Held | None = None
        if path is None:
            return
        database = storage.sqlite_database(path, "snapshot") if file else storage.database("snapshot", path)
        self._held = storage.Held(database)
        if database.path is not None and not database.path.exists():
            return  # Nothing saved yet: the file is made by the first write.
        with self._conn() as c:
            for row in c.execute(sa.select(objects.c.key, objects.c.name, objects.c.kind, objects.c.fingerprint,
                                           objects.c.body, objects.c.extra).where(objects.c.source == source)):
                self.entries[row[0]] = Entry(*row[1:])
            found = c.scalar(sa.select(states.c.body).where(states.c.source == source))
        if found:
            self.state.update(json.loads(found))
            if self.state["state"] in ("reading", "checking"):
                self.state["state"] = "partial"  # The server stopped while reading.

    def _conn(self):
        """The snapshot's connection, in a transaction that commits on success."""
        self._held.database.ready(SNAPSHOT, "snapshot", VERSION, replace=[objects, states])
        return self._held.connect()

    def close(self) -> None:
        if self._held is not None:
            self._held.close()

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

    def tables(self) -> Tables:
        """Physical tables, sorted by name, as a sequence that parses a table when it is read."""
        with self._lock:
            if self._tables and self._tables[0] == self.revision:
                return self._tables[1]
            entries = sorted((e for e in self.entries.values() if e.kind == "table"), key=lambda e: e.name)
            built = Tables(entries, self.tag)
            self._tables = (self.revision, built)
            return built

    @property
    def tag(self) -> str:
        """Names the saved objects as they are now, within this process."""
        return f"{self.source}#{self._serial}.{self.revision}"

    def keys(self) -> list[str]:
        with self._lock:
            return list(self.entries)

    def all(self) -> list[Entry]:
        with self._lock:
            return list(self.entries.values())

    def counts(self) -> dict:
        with self._lock:
            if self._counts and self._counts[0] == self.revision:
                return self._counts[1]
            entries, revision = list(self.entries.values()), self.revision
        tables = [e for e in entries if e.kind == "table"]
        counted = {"tables": len(tables), "views": len(entries) - len(tables),
                   "columns": sum(e.columns for e in tables)}
        self._counts = (revision, counted)
        return counted

    # ------------------------------------------------------------ writes

    def put(self, entries: dict[str, Entry], **state) -> None:
        """Save entries, and changes to the state with them in one transaction."""
        with self._lock:
            self.entries.update(entries)
            self.generation += 1
            self.revision += bool(entries)
            if state:
                self.state = {**self.state, **state}
            body = json.dumps(self.state)
        if self.path is not None and (entries or state):
            with self._conn() as c:
                c.upsert(objects, [{"source": self.source, "key": k, "name": e.name, "kind": e.kind,
                                    "fingerprint": e.fingerprint, "body": e.body, "extra": e.extra}
                                   for k, e in entries.items()])
                if state:
                    c.upsert(states, {"source": self.source, "body": body})

    def remove(self, keys: list[str]) -> None:
        if not keys:
            return
        with self._lock:
            for k in keys:
                self.entries.pop(k, None)
            self.generation += 1
            self.revision += 1
        if self.path is not None:
            with self._conn() as c:
                for i in range(0, len(keys), RESULT_BATCH):
                    c.execute(objects.delete().where(objects.c.source == self.source,
                                                     objects.c.key.in_(keys[i:i + RESULT_BATCH])))

    def update_state(self, **changes) -> None:
        with self._lock:
            self.state = {**self.state, **changes}  # Readers hold the previous dict, never a half-updated one.
            body = json.dumps(self.state)
        if self.path is not None:
            with self._conn() as c:
                c.upsert(states, {"source": self.source, "body": body})

    # ------------------------------------------------------------ check results

    def results(self, keys) -> dict[str, dict]:
        """Saved results by key, each with its `checked_at`; keys without one are left out."""
        wanted = sorted(set(keys))
        if self.path is None:
            with self._lock:
                return {k: self._results[k] for k in wanted if k in self._results}
        found = {}
        with self._conn() as c:
            for i in range(0, len(wanted), RESULT_BATCH):
                rows = c.execute(sa.select(kept_results.c.key, kept_results.c.body, kept_results.c.checked_at).where(
                    kept_results.c.source == self.source, kept_results.c.key.in_(wanted[i:i + RESULT_BATCH])))
                for key, body, checked_at in rows:
                    found[key] = {**json.loads(body), "checked_at": checked_at}
        return found

    def put_result(self, key: str, ref: str, body: dict) -> dict:
        """Save one result, replacing any under the same key, and return it with its `checked_at`."""
        checked_at = now()
        if self.path is None:
            with self._lock:
                self._results[key] = {**body, "checked_at": checked_at}
            return self._results[key]
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - RESULT_DAYS * 86_400))
        with self._conn() as c:
            c.upsert(kept_results, {"source": self.source, "key": key, "ref": ref,
                                    "body": json.dumps(body, default=str), "checked_at": checked_at})
            c.execute(kept_results.delete().where(kept_results.c.source == self.source,
                                                  kept_results.c.checked_at < cutoff))
        return {**body, "checked_at": checked_at}

    def clear_results(self) -> None:
        """Forget every kept result, as when the source's data is loaded again."""
        with self._lock:
            self._results.clear()
        if self.path is not None:
            with self._conn() as c:
                c.execute(kept_results.delete().where(kept_results.c.source == self.source))


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
