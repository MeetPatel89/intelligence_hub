"""Source discovery stays bounded on a production-sized schema (docs/scale.md).

The checks count work, not time: the names each reflection call is given, bind parameters per statement, and
whether a lookup lists the whole schema. They run on the generated `small` schema (1,200 tables), or on the
reference one when IHUB_SCALE=reference. With CATALOG_TEST_SCALE_DSN set they also run on SQL Server, against a
database where `tools/scale_source.py build` has created the schema in CATALOG_TEST_SCALE_SCHEMA (default dbo).
A known violation is a strict expected failure naming its register ID.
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


def known(register_id: str, reason: str):
    return pytest.mark.xfail(strict=True, reason=f"{register_id}: {reason}")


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
    vendor, directory = cache_dir
    try:
        return make(vendor, directory)
    except TypeError:  # A source that keeps no snapshot.
        return SQLiteSource(sf.cached_sqlite(PROFILE), "local") if vendor == "sqlite" else \
            AzureSqlSource("blank", os.environ.get("CATALOG_TEST_SCALE_SCHEMA", "dbo"))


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


@known("B-0", "discovery reflects every table in one call")
def test_discovery_reflects_in_bounded_batches(source, recorder):
    source.discover()
    assert recorder.calls and not recorder.unbounded


@known("B-0", "discovery binds every table name into one statement")
def test_no_statement_binds_more_than_the_limit(source, recorder):
    if source.vendor == "sqlite":
        pytest.skip("SQLite reflection binds no names; the limit is SQL Server's")
    source.discover()
    assert max(n for _, n in recorder.statements) <= BATCH_LIMIT


@known("B-0", "a restarted server reflects the whole schema again")
def test_a_restarted_source_reuses_the_saved_schema(cache_dir, discovered, monkeypatch):
    restarted = make(*cache_dir)
    recorder = Recorder(restarted, monkeypatch)
    try:
        assert restarted.discover() == discovered
    finally:
        recorder.close()
    assert not [c for c, _ in recorder.calls if c.startswith("get_multi")]


@known("B-11", "a named lookup lists every table and view of the schema")
def test_named_metadata_does_not_list_the_schema(source, discovered, recorder):
    name = discovered[len(discovered) // 2]["name"]
    found = source.metadata({name})
    assert [t["name"] for t in found] == [name]
    assert not recorder.listings and not recorder.unbounded


@known("B-6", "foreign keys are reflected for the whole schema on every call")
def test_foreign_keys_read_no_whole_schema_metadata(source, discovered, recorder):
    keys = source.foreign_keys()
    assert sum(1 for k in keys if k["ref_table"] == sf.HUB) >= 250
    assert not recorder.unbounded
