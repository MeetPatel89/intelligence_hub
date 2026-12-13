"""Where the app keeps its own state: SQLite files by default, or one PostgreSQL or Azure SQL database.

Four stores: `catalog` (the model, change sets, reviews and Knowledge Studio), `runs`, `conversations` and
`snapshot` (the saved source schema and kept check results). `database(store)` gives the `Database` of one.
On SQLite each is a file under the data directory. On a server they are tables of one schema, on one pooled
engine. `CATALOG_STORE` chooses (`settings.StoreSettings`). This is never the source the catalog describes.

Write statements as SQLAlchemy Core expressions over `storage.tables`, and run them through
`Database.connect()`. What SQLite, PostgreSQL and SQL Server do differently lives in `engine` alone.
"""
from __future__ import annotations

from pathlib import Path
from threading import Lock

import sqlalchemy as sa

from . import tables as tables
from .engine import Conn as Conn, Database as Database, Held as Held, LockTimeout as LockTimeout, TooLong as TooLong
from .engine import server_engine, sqlite_engine
from .settings import StoreSettings as StoreSettings

STORES = ("catalog", "runs", "conversations", "snapshot")
# Runs and conversations are written beside a request and must not hold it up: a write that cannot have its lock
# within a second is dropped by its caller. The catalog and the snapshot wait as long as a page would.
LOCK_TIMEOUT_S = {"catalog": 5.0, "runs": 1.0, "conversations": 1.0, "snapshot": 5.0}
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


def drop_schema() -> None:
    """Drop the schema the deployment's store is in, with everything it holds. For a test database only:
    nothing in the app calls this."""
    chosen = settings()
    if chosen.kind == "sqlite":
        raise ValueError("A SQLite store is files: delete them.")
    engine = server_engine(chosen)
    try:
        Database(engine, schema=chosen.schema).drop_schema()
    finally:
        engine.dispose()
