"""Catalog persistence and entry points for bounded source operations."""

from contextlib import contextmanager
import sqlite3

from .config import CATALOG_DB, DATA_DIR, SOURCE_DB as SOURCE_DB
from .sources import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, QueryRejected as QueryRejected, active_source


@contextmanager
def catalog_conn():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(CATALOG_DB)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def run_source_query(sql, params=(), max_rows=DEFAULT_MAX_ROWS, timeout_s=DEFAULT_TIMEOUT_S, *,
                     dialect="sqlite", trace=False):
    return active_source().query(sql, params, max_rows, timeout_s, dialect=dialect, trace=trace)


def source_scalar(sql, params=()):
    result = run_source_query(sql, params, max_rows=1)
    return result["rows"][0][0] if result["rows"] else None


def source_schema():
    return active_source().discover()
