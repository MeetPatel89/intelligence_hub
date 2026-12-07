"""Row counts come from one bounded call, apart from structural discovery."""
import sqlite3

import pytest
import sqlalchemy as sa

from ihub_semantic import sources, technical
from ihub_semantic.sources import SQLiteSource


@pytest.fixture()
def source(tmp_path):
    path = tmp_path / "source.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE CUSTOMERS(CUSTOMER_ID INTEGER PRIMARY KEY, NAME TEXT);
        CREATE TABLE ORDERS(ORDER_ID INTEGER PRIMARY KEY, CUSTOMER_ID INTEGER REFERENCES CUSTOMERS(CUSTOMER_ID));
        CREATE VIEW BIG_CUSTOMERS AS SELECT * FROM CUSTOMERS;
        INSERT INTO CUSTOMERS VALUES (1, 'a'), (2, 'b'), (3, 'c');
        INSERT INTO ORDERS VALUES (10, 1);
        """)
    return SQLiteSource(path, "licensing")


def statements(source):
    seen = []
    sa.event.listen(source.reader, "before_cursor_execute", lambda *a: seen.append(a[2].lower()))
    return seen


def test_discovery_counts_no_rows(source):
    seen = statements(source)
    tables = source.discover()
    assert [t["name"] for t in tables] == ["CUSTOMERS", "ORDERS"]
    assert all("row_count" not in t for t in tables)
    assert not any("count(" in s for s in seen)


def test_sqlite_counts_are_exact_and_skip_views(source):
    assert source.row_counts() == {"CUSTOMERS": 3, "ORDERS": 1}
    assert not source.row_counts_estimated


def test_spent_budget_leaves_tables_unknown(source, monkeypatch):
    monkeypatch.setattr(sources, "ROW_COUNT_BUDGET_S", -1)
    assert source.row_counts() == {}


def test_tables_attach_counts_and_survive_a_failed_count(source, monkeypatch):
    monkeypatch.setattr(technical, "active_source", lambda: source)
    monkeypatch.setattr(technical, "source_schema", source.discover)
    listed = {t["name"]: t for t in technical.tables()}
    assert {n: (t["row_count"], t["row_count_estimated"]) for n, t in listed.items()} == {
        "CUSTOMERS": (3, False), "ORDERS": (1, False)}

    def fail():
        raise sa.exc.OperationalError("SELECT", (), Exception("permission denied"))
    monkeypatch.setattr(source, "row_counts", fail)
    assert {t["name"]: t["row_count"] for t in technical.tables()} == {"CUSTOMERS": None, "ORDERS": None}


def test_estimated_flag_follows_the_source(source, monkeypatch):
    monkeypatch.setattr(technical, "active_source", lambda: source)
    monkeypatch.setattr(technical, "source_schema", source.discover)
    monkeypatch.setattr(source, "row_counts_estimated", True)
    monkeypatch.setattr(source, "row_counts", lambda: {"CUSTOMERS": 3})
    listed = {t["name"]: t for t in technical.tables()}
    assert (listed["CUSTOMERS"]["row_count"], listed["CUSTOMERS"]["row_count_estimated"]) == (3, True)
    assert (listed["ORDERS"]["row_count"], listed["ORDERS"]["row_count_estimated"]) == (None, False)


def test_metadata_reflects_named_views_and_tables_together(source):
    found = {t["name"]: t for t in source.metadata({"big_customers", "orders", "missing"})}
    assert {n: t["asset_type"] for n, t in found.items()} == {"BIG_CUSTOMERS": "view", "ORDERS": "table"}
    assert [c["name"] for c in found["BIG_CUSTOMERS"]["columns"]] == ["CUSTOMER_ID", "NAME"]
    assert found["ORDERS"]["foreign_keys"] == [{"column": "CUSTOMER_ID", "ref_table": "CUSTOMERS", "ref_column": "CUSTOMER_ID"}]
    assert source.metadata({"missing"}) == []


def test_azure_discovery_is_reused_briefly_and_returned_as_copies(monkeypatch):
    clock = [1000.0]
    calls = []

    def reflect(self):
        calls.append(self)
        return [{"name": "CUSTOMERS", "columns": [{"name": "CUSTOMER_ID"}]}]

    monkeypatch.setattr(sources.SqlSource, "discover", reflect)
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])
    source = sources.AzureSqlSource("blank", "dbo")
    first = source.discover()
    first[0]["columns"].clear()  # Callers may mutate their copy without changing the cache.
    clock[0] += 59
    assert source.discover() == [{"name": "CUSTOMERS", "columns": [{"name": "CUSTOMER_ID"}]}]
    assert len(calls) == 1
    clock[0] += 2
    source.discover()
    assert len(calls) == 2
