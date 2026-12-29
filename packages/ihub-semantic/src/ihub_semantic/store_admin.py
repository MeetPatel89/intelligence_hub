"""Create, check and fill the app's own stores: the work behind `catalog store init`, `check` and `copy`.

The word index (`storage.fulltext`) is made and checked with them and never copied: it is derived, and the
indexer writes it in the place a deployment moves to.

The four stores are the catalog, the recorded runs, the conversations and the saved source schema with its kept
check results. `CATALOG_STORE` says where they are kept (`storage.settings`). `copy` moves what a data
directory's SQLite files hold into that place, for a deployment that starts on SQLite and moves to a server.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import sqlalchemy as sa

from . import config, conversation_store, run_store, schema_store, storage, store
from .storage import fulltext, tables as T

# Each store's tables, its SQLite file, and the layout version its module expects. The catalog keeps its object
# format in `meta` instead, where `catalog migrate` raises it.
STORES = {
    "catalog": (T.CATALOG, "catalog.db", None),
    "runs": (T.RUNS, "runs.db", run_store.VERSION),
    "conversations": (T.CONVERSATIONS, "conversations.db", conversation_store.VERSION),
    "snapshot": (T.SNAPSHOT, schema_store.FILE, schema_store.VERSION),
}
# Rows read from the source before they are written, and the text and bytes they may hold together. A run's
# content is a compressed document of up to megabytes, so the second limit is the one that binds there.
COPY_ROWS = 500
COPY_BYTES = 8_000_000


class CopyRefused(ValueError):
    """The copy was not started, and nothing was written."""


def _database(name: str) -> storage.Database:
    return storage.database(name, config.DATA_DIR / STORES[name][1])


def _create(name: str) -> storage.Database:
    database = _database(name)
    metadata, _, version = STORES[name]
    if version is None:
        store.init()
    else:
        database.ready(metadata, name, version)
    return database


def _count(conn, table: sa.Table) -> int:
    return conn.scalar(sa.select(sa.func.count()).select_from(table))


def init() -> dict:
    """Create what the configured store lacks, for all four stores, and report as `check` does. What exists is
    left as it is, so this is safe to repeat."""
    for name in STORES:
        _create(name)
    return check(create_search=True)


def check(*, create_search: bool = False) -> dict:
    """Connect to the configured store and say what it holds: where it is (never a credential), what the
    database must allow and does not, for each store whether it is created, its layout and its rows, and the
    same of the word index (`search`), which is made from the catalog and never copied."""
    chosen = storage.settings()
    report = {"store": chosen.describe(), "problems": [], "stores": {}}
    if chosen.kind == "sqlite":
        report["store"]["directory"] = str(config.DATA_DIR)
    else:
        report["problems"] = _database("catalog").problems()
    search = fulltext.report(create=create_search)
    report["problems"] = report["problems"] + search.pop("problems")
    report["search"] = search
    for name, (metadata, file, version) in STORES.items():
        database = _database(name)
        tables = sorted(metadata.tables.values(), key=lambda table: table.name)
        if database.path is not None and not database.path.exists():
            report["stores"][name] = {"created": False}
            continue
        present = [table for table in tables if database.has(table)]
        found: dict = {"created": len(present) == len(tables)}
        if len(present) < len(tables):
            found["missing_tables"] = [table.name for table in tables if table not in present]
        with database.connect() as conn:
            found["rows"] = {table.name: _count(conn, table) for table in present}
            if version is None and T.meta in present:
                kept = dict(conn.execute(sa.select(T.meta.c.key, T.meta.c.value)).fetchall())
                found["format"] = int(kept["schema_version"]) if kept.get("schema_version") else None
                found["catalog_id"] = kept.get("catalog_id")
                found["current_format"] = store.SCHEMA_VERSION
        if version is not None:
            found["layout"], found["current_layout"] = database.layout(name), version
        report["stores"][name] = found
    return report


def _holding(conn, metadata: sa.MetaData) -> dict[str, int]:
    """The tables that hold rows a copy would have to merge with. `meta` only ever holds what `init` wrote."""
    counts = {table.name: _count(conn, table) for table in metadata.sorted_tables if table is not T.meta}
    return {name: rows for name, rows in counts.items() if rows}


def _size(row) -> int:
    return sum(len(value) for value in row if isinstance(value, (str, bytes)))


def _batches(conn, table: sa.Table, columns: list[sa.Column]):
    """The table's rows in the order they were written, in batches bounded by count and by size."""
    order = [table.c.rowid] if "rowid" in table.c else list(table.primary_key.columns)
    names = [column.name for column in columns]
    batch, held = [], 0
    for row in conn.sa.execution_options(yield_per=COPY_ROWS).execute(sa.select(*columns).order_by(*order)):
        batch.append(dict(zip(names, row)))
        held += _size(row)
        if len(batch) >= COPY_ROWS or held >= COPY_BYTES:
            yield batch
            batch, held = [], 0
    if batch:
        yield batch


def _model_digest(conn) -> str:
    """A digest of the published objects in the order a model lists them."""
    digest = hashlib.sha256()
    for kind, eid, body in conn.execute(sa.select(T.elements.c.kind, T.elements.c.id, T.elements.c.body)
                                        .order_by(T.elements.c.rowid)):
        digest.update(f"{kind}\0{eid}\0{body}\0".encode())
    return digest.hexdigest()[:16]


def _source(directory: Path, name: str) -> storage.Database | None:
    """The store's SQLite file in a data directory, when there is one to copy and it can be copied."""
    metadata, file, version = STORES[name]
    path = directory / file
    if not path.exists():
        return None
    source = storage.sqlite_database(path, name)
    if version is not None and source.layout(name) != version:
        raise CopyRefused(f"{path} has layout {source.layout(name)}, and this version writes layout {version}. "
                          "Start the app on that data directory once, or leave the store out with --stores.")
    if version is None:
        with source.connect() as conn:
            found = conn.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == "schema_version"))
        if found is None or int(found) != store.SCHEMA_VERSION:
            raise CopyRefused(f"{path} holds object format {found}, and this version needs format "
                              f"{store.SCHEMA_VERSION}. Run `catalog migrate` on that data directory first.")
    return source


def copy(directory: Path | str, stores: tuple[str, ...] = tuple(STORES)) -> dict:
    """Write what the SQLite files of `directory` hold to the configured store, and check what arrived.

    Rows keep the numbers the database gave them, so lists keep their order and their cursors, and the catalog
    keeps its identity, so the search index built for it is still its index. Each store is copied in one
    transaction: one that fails is left as it was. A target store that holds rows is refused. The source is
    only read."""
    directory = Path(directory)
    unknown = [name for name in stores if name not in STORES]
    if unknown:
        raise CopyRefused(f"Unknown store {unknown[0]!r}. Choose from {', '.join(STORES)}.")
    if not directory.is_dir():
        raise CopyRefused(f"{directory} is not a data directory.")
    if storage.settings().kind == "sqlite" and directory.resolve() == config.DATA_DIR.resolve():
        raise CopyRefused("The configured store is this data directory. Set CATALOG_STORE to where it should go.")
    sources = {name: _source(directory, name) for name in stores}
    if not any(sources.values()):
        raise CopyRefused(f"{directory} holds none of {', '.join(STORES[name][1] for name in stores)}.")
    targets = {name: _create(name) for name, source in sources.items() if source is not None}
    for name, target in targets.items():
        with target.connect() as conn:
            holding = _holding(conn, STORES[name][0])
        if holding:
            listed = ", ".join(f"{table} ({rows})" for table, rows in sorted(holding.items()))
            raise CopyRefused(f"The {name} store already holds rows: {listed}. Copy into an empty store: name "
                              "another CATALOG_STORE_SCHEMA, or another data directory.")
    report = {"from": str(directory), "to": storage.settings().describe(), "stores": {}}
    for name, source in sources.items():
        report["stores"][name] = _copy_store(name, source, targets[name]) if source else {"copied": False}
    return report


def _copy_store(name: str, source: storage.Database, target: storage.Database) -> dict:
    metadata = STORES[name][0]
    # `meta` goes last: copying the objects raises its counters, and the source's own values replace them.
    tables = sorted(metadata.sorted_tables, key=lambda table: table is T.meta)
    copied: dict[str, int] = {}
    with source.connect(snapshot=True) as read, target.connect(write=True) as write:
        there = sa.inspect(read.sa)
        for table in tables:
            if not there.has_table(table.name):
                continue  # a file made before the table existed: nothing to bring
            kept = {column["name"] for column in there.get_columns(table.name)} | {"rowid"}
            columns = [column for column in table.c if column.name in kept]
            copied[table.name] = 0
            with target.keeping_numbers(write, table):
                for batch in _batches(read, table, columns):
                    if table is T.meta:
                        write.upsert(table, batch)
                    else:
                        write.insert(table, batch)
                    copied[table.name] += len(batch)
        arrived = {table.name: _count(write, table) for table in tables if table.name in copied}
        expected = {table.name: _count(read, table) for table in tables if table.name in copied}
        if arrived != expected:
            wrong = {table: (expected[table], arrived[table]) for table in expected if expected[table] != arrived[table]}
            raise RuntimeError(f"The {name} store did not arrive whole (expected, found): {wrong}. Nothing was kept.")
        result = {"copied": True, "rows": copied}
        if name == "catalog":
            result["model"] = _model_digest(write)
            if result["model"] != _model_digest(read):
                raise RuntimeError("The published model read back from the target differs from the source's. "
                                   "Nothing was kept.")
    return result
