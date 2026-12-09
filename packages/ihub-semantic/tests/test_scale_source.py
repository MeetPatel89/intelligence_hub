"""Source discovery stays bounded on a production-sized schema (docs/scale.md).

The checks count work, not time: the names each reflection call is given, bind parameters per statement, and
whether a lookup lists the whole schema. They run on the generated `small` schema (1,200 tables), or on the
reference one when IHUB_SCALE=reference. With CATALOG_TEST_SCALE_DSN set they also run on SQL Server, against a
database where `tools/scale_source.py build` has created the schema in CATALOG_TEST_SCALE_SCHEMA (default dbo).
"""
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine.reflection import Inspector

from ihub_semantic import scale_fixture as sf
from ihub_semantic.sources import AzureSqlSource, SQLiteSource

PROFILE = os.environ.get("IHUB_SCALE") or "small"
BATCH_LIMIT = 500  # names in one reflection call, and bind parameters in one statement
VENDORS = ["sqlite", "azure-sql"]


def make(vendor: str, cache_dir):
    """A source for the generated schema whose saved snapshot lives in `cache_dir`."""
    if vendor == "sqlite":
        return SQLiteSource(sf.cached_sqlite(PROFILE), "local", cache_dir=cache_dir)
    return AzureSqlSource("blank", os.environ.get("CATALOG_TEST_SCALE_SCHEMA", "dbo"), cache_dir=cache_dir)


@pytest.fixture(scope="module", params=VENDORS)
def cache_dir(request, tmp_path_factory):
    if request.param == "azure-sql":
        dsn = os.environ.get("CATALOG_TEST_SCALE_DSN")
        if not dsn:
            pytest.skip("Set CATALOG_TEST_SCALE_DSN to run the scale checks on SQL Server")
        os.environ.update(CATALOG_AZURE_AUTH="dsn", CATALOG_SOURCE_DSN=dsn)
    return request.param, tmp_path_factory.mktemp(f"schema-{request.param}")


@pytest.fixture(scope="module")
def source(cache_dir):
    return make(*cache_dir)


class Recorder:
    """Every reflection call and statement sent to the source while active."""

    def __init__(self, source, monkeypatch):
        self.calls: list[tuple[str, int | None]] = []
        self.statements: list[tuple[str, int]] = []
        for name in ("get_table_names", "get_view_names", "get_multi_columns", "get_multi_pk_constraint",
                     "get_multi_foreign_keys", "get_multi_indexes", "get_multi_unique_constraints"):
            original = getattr(Inspector, name)

            def wrapped(self_, *args, _name=name, _original=original, **kwargs):
                names = kwargs.get("filter_names")
                self.calls.append((_name, None if names is None else len(names)))
                return _original(self_, *args, **kwargs)
            monkeypatch.setattr(Inspector, name, wrapped)

        def statement(conn, cursor, text, parameters, context, many):
            count = len(parameters) if isinstance(parameters, (list, tuple, dict)) else 0
            self.statements.append((text, count))
        self.engine, self.listener = source.reader, statement
        sa.event.listen(self.engine, "before_cursor_execute", statement)

    def close(self):
        sa.event.remove(self.engine, "before_cursor_execute", self.listener)

    def clear(self):
        self.calls.clear()
        self.statements.clear()

    @property
    def listings(self):
        return [c for c, _ in self.calls if c in ("get_table_names", "get_view_names")]

    @property
    def unbounded(self):
        return [(c, n) for c, n in self.calls if c.startswith("get_multi") and (n is None or n > BATCH_LIMIT)]


@pytest.fixture()
def recorder(source, monkeypatch):
    found = Recorder(source, monkeypatch)
    yield found
    found.close()


@pytest.fixture(scope="module")
def discovered(source):
    return source.discover()


def test_the_schema_is_discovered_whole(source, discovered):
    plan = sf.layout(*sf.PROFILES[PROFILE])
    assert len(discovered) == len(plan["tables"])
    assert sum(len(t["columns"]) for t in discovered) == sum(len(t["columns"]) for t in plan["tables"])


def test_discovery_reflects_in_bounded_batches(cache_dir, tmp_path, monkeypatch):
    first = make(cache_dir[0], tmp_path)  # nothing saved yet: every table is reflected
    recorder = Recorder(first, monkeypatch)
    try:
        first.discover()
    finally:
        recorder.close()
    assert recorder.calls and not recorder.unbounded
    if first.vendor != "sqlite":  # SQLite reflection binds no names; the limit is SQL Server's.
        assert max(n for _, n in recorder.statements) <= BATCH_LIMIT


def test_a_restarted_source_reuses_the_saved_schema(cache_dir, discovered, monkeypatch):
    restarted = make(*cache_dir)
    recorder = Recorder(restarted, monkeypatch)
    try:
        assert restarted.discover() == discovered
    finally:
        recorder.close()
    assert not [c for c, _ in recorder.calls if c.startswith("get_multi")]


def test_named_metadata_does_not_list_the_schema(source, discovered, recorder):
    name = discovered[len(discovered) // 2]["name"]
    found = source.metadata({name})
    assert [t["name"] for t in found] == [name]
    assert not recorder.listings and not recorder.unbounded


def test_foreign_keys_read_no_whole_schema_metadata(source, discovered, recorder):
    keys = source.foreign_keys()
    assert sum(1 for k in keys if k["ref_table"] == sf.HUB) >= 250
    assert not recorder.unbounded


def sqlalchemy_tables(source, names: list[str]) -> list[dict]:
    """The named tables as SQLAlchemy's own reflection describes them: the oracle for the source's queries."""
    with source.reader.connect() as conn:
        source.prepare_read(conn, 600)  # SQLAlchemy's foreign key query takes about a minute for 500 tables
        ins = sa.inspect(conn)
        scope = dict(schema=source.schema, filter_names=names)
        columns = {t: v for (_, t), v in ins.get_multi_columns(**scope).items()}
        pks = {t: v for (_, t), v in ins.get_multi_pk_constraint(**scope).items()}
        references = {t: v for (_, t), v in ins.get_multi_foreign_keys(**scope).items()}
    out = []
    for name in sorted(names):
        pk = (pks.get(name) or {}).get("constrained_columns") or []
        fks = references.get(name, [])  # in SQLAlchemy's order: release receipts fingerprint it
        out.append({"name": name,
                    "columns": [{"name": c["name"], "type": str(c["type"]), "nullable": c["nullable"],
                                 "pk": c["name"] in pk} for c in columns.get(name, [])],
                    "foreign_keys": [{"column": a, "ref_table": fk["referred_table"], "ref_column": b}
                                     for fk in fks for a, b in zip(fk["constrained_columns"], fk["referred_columns"])]})
    return out


def test_sql_server_discovery_matches_sqlalchemy(source, discovered):
    """SQL Server foreign keys come from the catalog views rather than SQLAlchemy's query (test_discovery compares
    SQLite with SQLAlchemy). The first tables of the schema include composite and self-referencing keys."""
    if source.vendor == "sqlite":
        pytest.skip("test_discovery compares SQLite discovery with SQLAlchemy")
    by_name = {t["name"]: t for t in discovered}
    names = sorted(by_name)[:BATCH_LIMIT - 1] + [sf.HUB]
    assert [by_name[n] for n in sorted(names)] == sqlalchemy_tables(source, names)


def test_sql_server_fingerprints_see_every_kind_of_change(source):
    if source.vendor == "sqlite":
        pytest.skip("test_discovery covers SQLite changes")
    name, schema = "ZZ_FINGERPRINT_CHECK", source.schema
    table, parent = f"[{schema}].[{name}]", f"[{schema}].[{name}_PARENT]"

    def fingerprint():
        with source.reader.connect() as conn:
            return source._fingerprints(conn, {name})[name.casefold()][2]

    engine = sa.create_engine(sa.URL.create("mssql+pyodbc", query={"odbc_connect": os.environ["CATALOG_TEST_SCALE_DSN"]}))
    changes = [f"ALTER TABLE {table} ADD EXTRA int NULL",
               f"EXEC sp_rename '{schema}.{name}.EXTRA', 'RENAMED', 'COLUMN'",
               f"ALTER TABLE {table} ALTER COLUMN RENAMED bigint NULL",
               f"CREATE INDEX IX_ZZ ON {table} (RENAMED)",
               f"DROP INDEX IX_ZZ ON {table}",
               f"ALTER TABLE {table} ADD CONSTRAINT FK_ZZ FOREIGN KEY (REF) REFERENCES {parent} (ID)",
               f"ALTER TABLE {table} DROP CONSTRAINT FK_ZZ"]
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE TABLE {parent} (ID int PRIMARY KEY)")
            conn.exec_driver_sql(f"CREATE TABLE {table} (ID int PRIMARY KEY, REF int NULL)")
        seen = [fingerprint()]
        for change in changes:
            with engine.begin() as conn:
                conn.exec_driver_sql(change)
            seen.append(fingerprint())
        unchanged = [changes[i] for i in range(len(changes)) if seen[i] == seen[i + 1]]
        assert not unchanged, f"Fingerprint unchanged by: {unchanged}"
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {table}; DROP TABLE IF EXISTS {parent}")
        engine.dispose()
