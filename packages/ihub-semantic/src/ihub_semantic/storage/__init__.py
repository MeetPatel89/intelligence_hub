"""Where the app keeps its own state: SQLite files by default, or one PostgreSQL or Azure SQL database.

Four stores: `catalog` (the model, change sets, reviews and Knowledge Studio), `runs`, `conversations` and
`snapshot` (the saved source schema and kept check results). `database(store)` gives the `Database` of one.
On SQLite each is a file under the data directory. On a server they are tables of one schema, on one pooled
engine. `CATALOG_STORE` chooses (`settings.StoreSettings`). This is never the source the catalog describes.

Write statements as SQLAlchemy Core expressions over `storage.tables`, and run them through
`Database.connect()`. What SQLite, PostgreSQL and SQL Server do differently lives in `engine` alone.

A store is real unless it was made to be thrown away (`scratch`). A process running tests cannot open a real
one, and whatever empties a store asks `require_emptying` first.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from threading import Lock

import sqlalchemy as sa

from . import tables as tables
from .engine import Conn as Conn, Database as Database, Held as Held, LockTimeout as LockTimeout, TooLong as TooLong
from .engine import server_engine, sqlite_engine
from .settings import StoreSettings as StoreSettings
from ..scratch import NotDisposable as NotDisposable

# `search` is the word index (`fulltext`): tables of the schema on a server, an FTS5 file of its own on SQLite.
STORES = ("catalog", "runs", "conversations", "snapshot", "search")
# Runs and conversations are written beside a request and must not hold it up: a write that cannot have its lock
# within a second is dropped by its caller. The catalog and the snapshot wait as long as a page would.
LOCK_TIMEOUT_S = {"catalog": 5.0, "runs": 1.0, "conversations": 1.0, "snapshot": 5.0, "search": 5.0}
_WAL = {"runs", "conversations", "snapshot"}  # the catalog file keeps the journal mode it always had
# The catalog's writers each wait for the one before, on every database: an authoring action reads the draft
# and writes what follows from it. Runs and the snapshot write whole rows that do not depend on a read.
_SERIAL = {"catalog", "conversations"}

_lock = Lock()
_settings: StoreSettings | None = None
_server: sa.Engine | None = None
_databases: dict[tuple, Database] = {}


def settings() -> StoreSettings:
    """The store this deployment chose, read from the environment once."""
    global _settings
    with _lock:
        if _settings is None:
            _settings = StoreSettings.from_env()
        return _settings


def configure(chosen: StoreSettings | None) -> None:
    """Choose the store in code, or forget the choice so the environment is read again. For tests and tools."""
    global _settings, _server
    with _lock:
        if _server is not None:
            _server.dispose()
        _settings, _server = chosen, None
        _databases.clear()
    from . import fulltext
    fulltext.forget()


def sqlite_database(path: Path, store: str = "catalog") -> Database:
    """The store kept in one SQLite file, whatever the deployment chose."""
    path = Path(path)
    with _lock:
        key = ("sqlite", store, str(path))
        if key not in _databases:
            wait = LOCK_TIMEOUT_S[store]
            _databases[key] = Database(sqlite_engine(path, timeout_s=wait, wal=store in _WAL), name=store,
                                       lock_timeout_s=wait, path=path)
        return _databases[key]


def database(store: str, path: Path | None = None) -> Database:
    """The database of one store. `path` is its SQLite file when the deployment keeps state in SQLite."""
    global _server
    if store not in STORES:
        raise ValueError(f"Unknown store {store!r}")
    chosen = settings()
    if chosen.kind == "sqlite":
        if store == "search":
            raise ValueError("On SQLite the word index is an FTS5 file: open it with storage.fulltext")
        if path is None:
            raise ValueError(f"The {store} store needs the path of its SQLite file")
        return sqlite_database(path, store)
    with _lock:
        key = (chosen.kind, store)
        if key not in _databases:
            if _server is None:
                _server = server_engine(chosen)
            _databases[key] = Database(_server, schema=chosen.schema, name=store, lock_timeout_s=LOCK_TIMEOUT_S[store],
                                       serial=store in _SERIAL)
        return _databases[key]


_emptying: ContextVar[bool] = ContextVar("ihub_emptying", default=False)
# Copies of a real SQLite store that a reset set aside: this many of each file are kept.
COPIES_KEPT = 3


@contextmanager
def emptying() -> Iterator[None]:
    """Within the block, a real store may be emptied. Entered only where an operator asked for that
    (`seed.reset`), after what it held was kept."""
    token = _emptying.set(True)
    try:
        yield
    finally:
        _emptying.reset(token)


def require_emptying(target: Database, what: str) -> None:
    """Raise unless this store may be emptied: it was made to be thrown away, or an operator asked."""
    if target.disposable or _emptying.get():
        return
    where = target.path if target.path is not None else f"schema {target.schema!r}"
    raise NotDisposable(f"Refusing to empty {what} in {where}: it was not made for tests. To reset a real "
                        "workspace use catalog serve --reset, which keeps a copy first.")


def keep_copies(paths: Iterable[Path]) -> list[Path]:
    """Copy each SQLite file that exists to `<name>.before-reset-<UTC time>.bak` beside it, whole and
    consistent, and keep the newest `COPIES_KEPT` of each. Returns the copies made."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    made = []
    for path in map(Path, paths):
        if not path.is_file():
            continue
        copy = path.with_name(f"{path.name}.before-reset-{stamp}.bak")
        source, target = sqlite3.connect(path), sqlite3.connect(copy)
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
        made.append(copy)
        for old in sorted(path.parent.glob(f"{path.name}.before-reset-*.bak"), reverse=True)[COPIES_KEPT:]:
            old.unlink()
    return made


def drop_schema() -> None:
    """Drop the schema the deployment's store is in, with everything it holds. For a test database only:
    nothing in the app calls this, and a schema not named for tests is refused."""
    chosen = settings()
    if chosen.kind == "sqlite":
        raise ValueError("A SQLite store is files: delete them.")
    engine = server_engine(chosen)
    try:
        Database(engine, schema=chosen.schema).drop_schema()
    finally:
        engine.dispose()
