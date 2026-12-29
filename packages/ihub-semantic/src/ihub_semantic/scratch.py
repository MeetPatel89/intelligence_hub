"""Stores made to be thrown away, and how the rest of the code tells them from real ones.

A test, an evaluation or a scale check empties and reseeds the catalog it runs on. It may do that only to a
store that was made for it: a directory this module made (it holds `MARKER`), anything under the system's
temporary directory, or a server schema named with `SCHEMA_PREFIX`. Every other store is real.

Two rules follow, enforced where stores are opened and emptied (`storage`), not by the order things are
imported in:

- A process running tests (`testing`) cannot open a real store at all, and never reads the checkout's `.env`.
- No process empties a real store unless an operator asked for exactly that (`seed.reset`).
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile

MARKER = ".ihub-disposable"
SCHEMA_PREFIX = "ihub_t_"


class NotDisposable(RuntimeError):
    """A store that was not made to be thrown away was about to be opened by tests, or emptied."""


def testing() -> bool:
    """Whether this process runs tests. pytest sets `PYTEST_VERSION` before it loads any plugin, conftest or
    test, and the processes a test starts inherit it. `CATALOG_TESTING` says the same for another runner."""
    return bool(os.environ.get("PYTEST_VERSION") or os.environ.get("CATALOG_TESTING"))


def mark(directory: Path | str) -> Path:
    """Say that a directory, and every store under it, may be emptied."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / MARKER).write_text("Made for tests or an evaluation. Everything here may be deleted.\n",
                                    encoding="utf-8")
    return directory


def directory(prefix: str = "catalog-test-") -> Path:
    """A new directory for a data directory that may be emptied."""
    return mark(tempfile.mkdtemp(prefix=prefix))


def disposable_path(path: Path | str) -> bool:
    """Whether a file or directory is under one made to be thrown away."""
    path = Path(path).resolve()
    temporary = Path(tempfile.gettempdir()).resolve()
    if path == temporary or temporary in path.parents:
        return True
    return any((parent / MARKER).is_file() for parent in (path, *path.parents))


def disposable_schema(schema: str | None) -> bool:
    return bool(schema) and schema.startswith(SCHEMA_PREFIX)


def require_test_path(path: Path | str, what: str) -> None:
    """Stop a test process from using a real file or directory."""
    if testing() and not disposable_path(path):
        raise NotDisposable(
            f"Tests would use {what} {Path(path).resolve()}, which was not made for tests. A test process uses "
            f"only a directory under {tempfile.gettempdir()} or one holding a {MARKER} file. Unset CATALOG_HOME and "
            "CATALOG_DATA_DIR, or point CATALOG_DATA_DIR at a scratch directory.")


def require_test_schema(schema: str | None, what: str = "the store's schema") -> None:
    """Stop a test process from using a real server schema."""
    if testing() and not disposable_schema(schema):
        raise NotDisposable(
            f"Tests would use {what} {schema!r}, which was not made for tests. A test process uses only a schema "
            f"whose name starts with {SCHEMA_PREFIX}.")
