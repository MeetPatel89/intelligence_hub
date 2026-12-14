"""The word index of the deployment's store: where the words of search cards are kept and found by.

`current()` gives the index (`ihub_core.TextIndex`) of the store `CATALOG_STORE` names. It is derived from the
catalog and the source schema, never copied or migrated: emptied, it is written again by the next searches and
the indexer.

SQLite keeps it in `search.db` under the data directory, as FTS5 (`ihub_retrieval.Fts5Index`).

This is the one module where full-text statements are written for one database each: what an index is made of
(`fts5`, `tsvector`, a full-text catalog) and how it is asked (`MATCH`, `@@`, `CONTAINSTABLE`) have no common
form. Everything else about the stores stays in `tables` and `engine`.
"""
from __future__ import annotations

from pathlib import Path
from threading import Lock

from ihub_core import TextIndex
from ihub_retrieval import Fts5Index, forget_words

from .. import scratch

FILE = "search.db"
_lock = Lock()
_indexes: dict[tuple, TextIndex] = {}


def sqlite_index(path: Path) -> TextIndex:
    """The index kept in one SQLite file."""
    path = Path(path)
    with _lock:
        key = ("sqlite", str(path))
        if key not in _indexes:
            scratch.require_test_path(path, "the search index")
            _indexes[key] = Fts5Index(path)
        return _indexes[key]


def current() -> TextIndex:
    """The word index of this deployment: the one the wiring injected, or the store's own."""
    from .. import ai, config
    return ai.current().words or sqlite_index(config.DATA_DIR / FILE)


def clear() -> None:
    """Empty this deployment's word index. It holds nothing of its own: searches and the indexer write it again."""
    index = current()
    index.clear()
    forget_words(index)


def forget() -> None:
    """Drop the opened indexes, so the next `current()` opens the store's again. For tests and tools."""
    with _lock:
        _indexes.clear()
