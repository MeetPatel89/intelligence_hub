"""Catalog persistence and entry points for bounded source operations."""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
import logging

from . import storage
from .config import CATALOG_DB, DATA_DIR as DATA_DIR, SOURCE_DB as SOURCE_DB
from .sources import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, QueryRejected as QueryRejected, active_source

_transaction = ContextVar[storage.Conn | None]("catalog_transaction", default=None)
_queued = ContextVar[list | None]("catalog_changes", default=None)
_scratch = ContextVar[dict | None]("catalog_transaction_cache", default=None)
_listeners: list[Callable[[dict], None]] = []
logger = logging.getLogger(__name__)


def on_change(listener: Callable[[dict], None]) -> Callable[[], None]:
    """Call `listener(event)` after each committed catalog change. Returns a function that removes it.

    Events are {"change_set": id} when a draft's content may have changed, {"published": version} after a
    publish, and {"reset": True} when the catalog database was re-created. Listeners run in the writer's
    thread and must return quickly; an exception in one is logged and ignored."""
    _listeners.append(listener)
    return lambda: _listeners.remove(listener) if listener in _listeners else None


def changed(**event) -> None:
    """Report a catalog change. Inside `catalog_transaction` it is reported only once the transaction commits."""
    queued = _queued.get()
    if queued is not None:
        queued.append(event)
        return
    for listener in list(_listeners):
        try:
            listener(event)
        except Exception:
            logger.exception("Catalog change listener failed")


def transaction_cache() -> dict | None:
    """A dict that lives as long as the current `catalog_transaction`, or None outside one. What a transaction
    derives from its own uncommitted writes is kept here, so it never reaches readers of committed state."""
    return _scratch.get()


def catalog_database() -> storage.Database:
    """Where the catalog is kept: `catalog.db`, or the deployment's PostgreSQL or Azure SQL database."""
    return storage.database("catalog", CATALOG_DB)


@contextmanager
def catalog_conn(*, snapshot: bool = False):
    """A connection to the catalog (`storage.Conn`): the open transaction's, or one of its own whose work
    commits when the block ends and is undone when it raises. `snapshot` makes every read of the block see one
    committed state."""
    if (conn := _transaction.get()) is not None:
        yield conn
        return
    with catalog_database().connect(snapshot=snapshot) as conn:
        yield conn


@contextmanager
def catalog_transaction():
    """Keep a compound authoring action and its draft reads in one write transaction, holding the catalog's
    one-writer lock from the start, so what it reads is still true when it writes."""
    if _transaction.get() is not None:
        yield
        return
    queued: list[dict] = []
    pending = _queued.set(queued)
    scratch = _scratch.set({})
    try:
        with catalog_database().connect(write=True) as conn:
            token = _transaction.set(conn)
            try:
                yield
            finally:
                _transaction.reset(token)
    finally:
        _queued.reset(pending)
        _scratch.reset(scratch)
    for event in queued:  # Committed: a failed transaction reports nothing.
        changed(**event)


def run_source_query(sql, params=(), max_rows=DEFAULT_MAX_ROWS, timeout_s=DEFAULT_TIMEOUT_S, *,
                     dialect="sqlite", trace=False):
    return active_source().query(sql, params, max_rows, timeout_s, dialect=dialect, trace=trace)


def source_saved():
    """What is saved of the source `run_source_query` asks (`SqlSource.saved`): its schema as last read, and the
    results kept of its data checks and measurements."""
    return active_source().saved()


def source_scalar(sql, params=()):
    result = run_source_query(sql, params, max_rows=1)
    return result["rows"][0][0] if result["rows"] else None


def source_schema(wait_s: float = 2.0):
    """The source schema's physical tables as last read (`SqlSource.snapshot`): a sequence that parses a table
    when it is read, with the snapshot revision as its `tag`.

    Raises `SourceNotReady` while the first discovery is still running."""
    return active_source().snapshot(wait_s)


def source_table(name: str, *, views: bool = False) -> dict | None:
    """One source table (or view, with `views`) by name, as a copy; None when the source has none."""
    return active_source().table(name, views=views)


def source_tables(names: set[str], *, views: bool = False) -> dict[str, dict]:
    """The named source tables (and views, with `views`) as copies, by casefolded name; names the source lacks
    are left out."""
    return active_source().lookup(names, views=views)


def source_foreign_keys(tables: set[str] | None = None):
    """Declared foreign keys of the source schema, or only those that start or end at one of `tables`."""
    return active_source().foreign_keys(tables)
