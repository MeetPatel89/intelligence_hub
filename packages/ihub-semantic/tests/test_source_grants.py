"""What the source reads on SQL Server as a user who may only SELECT.

SQL Server hides the text of a definition, such as an index's filter, from a user without VIEW DEFINITION, and says
nothing about it. Set CATALOG_TEST_STORE_MSSQL_DSN to a test database to run these; each works in a schema and with
users of its own.
"""
import os
import secrets

import pytest
import sqlalchemy as sa

from ihub_semantic.sources import AzureSqlSource

TABLES = ("PARENT", "PLAIN", "CONSTRAINED", "INDEXED", "FILTERED")


@pytest.fixture()
def source(tmp_path, monkeypatch):
    dsn = os.environ.get("CATALOG_TEST_STORE_MSSQL_DSN")
    if not dsn:
        pytest.skip("Set CATALOG_TEST_STORE_MSSQL_DSN to a test database to read a source on SQL Server")
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "dsn")
    monkeypatch.setenv("CATALOG_SOURCE_DSN", dsn)
    s = "ihub_t_" + secrets.token_hex(5)
    found = AzureSqlSource("blank", s, cache_dir=tmp_path)
    child = "(ID INT NOT NULL PRIMARY KEY, PID INT NOT NULL REFERENCES {s}.PARENT(ID), LIVE BIT NOT NULL{more})"
    make = [f"CREATE SCHEMA {s}", f"CREATE TABLE {s}.PARENT(ID INT NOT NULL PRIMARY KEY)",
            f"CREATE TABLE {s}.PLAIN" + child.format(s=s, more=""),
            f"CREATE TABLE {s}.CONSTRAINED" + child.format(s=s, more=", UNIQUE(PID)"),
            f"CREATE TABLE {s}.INDEXED" + child.format(s=s, more=""),
            f"CREATE UNIQUE INDEX ix ON {s}.INDEXED(PID) INCLUDE (LIVE)",
            f"CREATE TABLE {s}.FILTERED" + child.format(s=s, more=""),
            f"CREATE UNIQUE INDEX ix ON {s}.FILTERED(PID) WHERE LIVE = 1",
            f"CREATE USER {s}_select WITHOUT LOGIN", f"GRANT SELECT ON SCHEMA::{s} TO {s}_select",
            f"CREATE USER {s}_both WITHOUT LOGIN", f"GRANT SELECT, VIEW DEFINITION ON SCHEMA::{s} TO {s}_both"]
    drop = [f"DROP USER IF EXISTS {s}_select", f"DROP USER IF EXISTS {s}_both",
            *(f"DROP TABLE IF EXISTS {s}.{t}" for t in reversed(TABLES)), f"DROP SCHEMA IF EXISTS {s}"]
    with found.reader.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        try:
            for statement in make:
                conn.exec_driver_sql(statement)
            yield found
        finally:
            for statement in drop:
                conn.exec_driver_sql(statement)
    found.reader.dispose()


@pytest.mark.parametrize("grants, sees_text", [("select", False), ("both", True)])
def test_a_filtered_index_is_not_a_unique_key_whatever_the_user_may_see(source, grants, sees_text):
    with source.reader.connect() as conn:
        conn.exec_driver_sql(f"EXECUTE AS USER = '{source.schema}_{grants}'")
        try:
            text = conn.execute(sa.text("SELECT filter_definition FROM sys.indexes WHERE has_filter = 1 "
                                        "AND object_id = OBJECT_ID(:t)"), {"t": f"{source.schema}.FILTERED"}).scalars().all()
            read = source._reflect(conn, list(TABLES), "table")
        finally:
            conn.exec_driver_sql("REVERT")
    assert len(text) == 1 and (text[0] is not None) is sees_text
    assert {name: sorted(extra["unique"]) for name, (_, extra) in read.items() if name != "PARENT"} == {
        "PLAIN": [["id"]], "CONSTRAINED": [["id"], ["pid"]], "INDEXED": [["id"], ["pid"]], "FILTERED": [["id"]]}


def test_a_foreign_key_on_a_filtered_index_is_not_one_to_one(source):
    assert {k["table"]: k["unique"] for k in (source.discover() and source.foreign_keys())} == {
        "PLAIN": False, "CONSTRAINED": True, "INDEXED": True, "FILTERED": False}


def test_only_a_table_with_a_filtered_unique_index_is_read_again(source):
    # What the fingerprint was when such an index was taken for a unique key.
    before = AzureSqlSource.FINGERPRINTS.replace("is_unique & ~has_filter", "is_unique")
    assert before != AzureSqlSource.FINGERPRINTS
    with source.reader.connect() as conn:
        new = {r[0]: tuple(r) for r in conn.exec_driver_sql(source.FINGERPRINTS, (source.schema,)).all()}
        old = {r[0]: tuple(r) for r in conn.exec_driver_sql(before, (source.schema,)).all()}
    assert {name for name in new if new[name] != old[name]} == {"FILTERED"} and set(new) == set(TABLES)
