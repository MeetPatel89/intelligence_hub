"""A format 3 catalog with base queries migrates to format 4, where a dataset is the only row source."""

import json
from pathlib import Path
import sqlite3

import pytest

from ihub_semantic import refs, storage, store
from ihub_semantic.db import CATALOG_DB
from ihub_semantic.migrate import _Format3, _format3_signature, migrate
from ihub_semantic.runtime import execute_query
from ihub_semantic.semantic_query import RowsQuery
from ihub_semantic.sources import active_source
from ihub_semantic.validation import validate

ROWS_SQL = """SELECT l.AGENT_AGENCY_LIC_ID_C AS license_id, l.LIC_JURIS_ID_C AS [License State],
       UPPER(l.LIC_STATUS) AS status_code
FROM PRODUCER_LICENSES l WHERE l.LIC_STATUS = 'A'"""
JOIN_SQL = """SELECT DISTINCT l.AGENT_AGENCY_LIC_ID_C AS license_id, m.ProductLine AS product_line
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C"""
DOMAIN = "producer_licensing"
pytestmark = pytest.mark.skipif(storage.settings().kind != "sqlite", reason="migrates a SQLite catalog")


def base_query(name, sql, fields, **extra):
    return {"name": name, "domain": DOMAIN, "label": name.replace("_", " ").capitalize(), "description": "",
            "row_meaning": "", "connection": "demo", "primary_key": [fields[0][0]], "unique_keys": [],
            "fields": [{"name": f, "label": f, "description": "", "expression": {"sql": column, "dialects": []},
                        "datatype": "String", "dimension": None, "value_mapping": mapping, "ai_context": None}
                       for f, column, mapping in fields],
            "settings": {"default_columns": []}, "ai_context": None, "source": sql, "dialect": "tsql", **extra}


ACTIVE = base_query("active_license_rows", ROWS_SQL,
                    [("license_id", "license_id", None), ("state", '"License State"', "us_states"),
                     ("status_code", "status_code", None)])
LINES = base_query("license_lines", JOIN_SQL, [("license_id", "license_id", None),
                                               ("product_line", "product_line", "product_line")])
VERSION_2 = {
    ("base_query", "active_license_rows"): ACTIVE,
    ("base_query", "license_lines"): LINES,
    ("relationship", "active_row_license"): {
        "name": "active_row_license", "domain": DOMAIN, "label": "Active row license", "description": "",
        "from": "active_license_rows", "to": "licenses", "from_columns": ["license_id"], "to_columns": ["license_id"],
        "cardinality": "many_to_one", "join_type": "left_outer", "ai_context": None},
    ("relationship", "line_of_license"): {
        "name": "line_of_license", "domain": DOMAIN, "label": "Line of license", "description": "",
        "from": "license_lines", "to": "licenses", "from_columns": ["license_id"], "to_columns": ["license_id"],
        "cardinality": "many_to_one", "join_type": "left_outer", "ai_context": None},
    ("metric", "line_count"): {
        "name": "line_count", "domain": DOMAIN, "label": "Line count", "description": "", "dataset": "license_lines",
        "expression": {"sql": "COUNT(*)", "dialects": []}, "datatype": "Integer", "ai_context": None},
    ("test", "ex_lines"): {
        "name": "ex_lines", "domain": DOMAIN, "question": "License lines for AH",
        "expects": {"dataset": "license_lines", "operations": [
            {"filter": {"field": "product_line", "op": "in", "values": ["AH"]}}]}, "origin": "", "note": ""},
    ("concept", "coverage"): {
        "name": "coverage", "domain": DOMAIN, "label": "Coverage", "description": "Lines a license covers",
        "category": "concept", "bindings": ["base_query:license_lines", "base_query:license_lines/fields/product_line",
                                            "base_query:active_license_rows"], "ai_context": None},
}
QUERIES = {
    "q_lines": {"name": "q_lines", "domain": DOMAIN, "question": "How many license lines", "sql": "SELECT 1",
                "dialect": "sqlite", "status": "verified", "connection": "demo",
                "semantic_query": {"type": "metric", "metrics": [{"metric": "line_count"}]},
                "dimensions": ["product_line"]},
    "q_active": {"name": "q_active", "domain": DOMAIN, "question": "Active licenses in a state",
                 "sql": "SELECT COUNT(*) FROM PRODUCER_LICENSES WHERE LIC_STATUS = 'A' AND LIC_JURIS_ID_C = :state",
                 "dialect": "sqlite", "status": "verified", "connection": "demo",
                 "parameters": [{"name": "state", "datatype": "String", "default": "OH",
                                 "field": "active_license_rows.state"}]},
}


def normalized_query(body):
    from ihub_semantic.models import normalize
    return normalize("verified_query", body)


def format3_catalog():
    """Version 2 of the seeded catalog, written by format 3: base queries and what uses them, with receipts,
    an open change set that adds a base query, a closed one with an empty base query row, and a Studio selection."""
    published = store.published_model()
    bodies = {**VERSION_2, **{("verified_query", k): normalized_query(v) for k, v in QUERIES.items()}}
    stamp = "2026-11-01T00:00:00+00:00"
    bundle = {k: dict(v) for k, v in published.elements.items()}
    for (kind, eid), body in bodies.items():
        bundle.setdefault(kind, {})[eid] = body
    old = _Format3(bundle, 2)
    with sqlite3.connect(CATALOG_DB) as con:
        con.execute("INSERT INTO versions VALUES (2, 'CS-V2', 'Base queries', ?, 'j.doe')", (stamp,))
        con.execute("INSERT INTO change_sets VALUES ('CS-V2', 'Base queries', '', 'published', 'j.doe', ?, 1, 2, "
                    "NULL, '[]')", (stamp,))
        for (kind, eid), body in bodies.items():
            con.execute("INSERT INTO elements VALUES (?,?,?,1,2,?,'j.doe')", (kind, eid, json.dumps(body), stamp))
            con.execute("INSERT INTO element_history VALUES (?,?,1,2,?,'CS-V2',?,'j.doe')",
                        (kind, eid, json.dumps(body), stamp))
        for qid in QUERIES:
            con.execute("INSERT INTO studio_releases VALUES (2, ?, ?, 'schema', 'S-test')",
                        (qid, _format3_signature(old, bundle["verified_query"][qid])))
        con.execute("INSERT INTO certifications VALUES ('base_query', 'active_license_rows', 'meaning', 1, 'r.kim', ?, "
                    "'{}')", (stamp,))
        con.execute("INSERT INTO certifications VALUES ('base_query', 'active_license_rows', 'implementation', 1, "
                    "'r.kim', ?, '{}')", (stamp,))
        # An open change set: a new one-table base query and an unrelated edit.
        draft = base_query("draft_rows", "SELECT p.PRODUCER_USERID_C AS holder_key FROM PRODUCERS p",
                           [("holder_key", "holder_key", None)])
        licenses = published.dataset("licenses")
        relabelled = {**licenses, "label": "Producer licenses"}
        from ihub_semantic.diff import diff
        con.execute("INSERT INTO change_sets VALUES ('CS-OPEN', 'Draft rows', '', 'open', 'j.doe', ?, 2, NULL, NULL, "
                    "'[]')", (stamp,))
        for seq, (pid, kind, eid, before, after) in enumerate([
                ("P-draft", "base_query", "draft_rows", None, draft),
                ("P-edit", "dataset", "licenses", licenses, relabelled)], start=1):
            con.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, "CS-OPEN", seq, kind, eid, json.dumps(before) if before else None, json.dumps(after),
                         json.dumps(diff(before, after)), "", "ui", "j.doe", "[]", None, "pending", None, None, stamp,
                         None))
        # A superseded change set left an empty base query row by an earlier migration.
        con.execute("INSERT INTO change_sets VALUES ('CS-OLD', 'Old', '', 'superseded', 'j.doe', ?, 1, NULL, NULL, "
                    "'[]')", (stamp,))
        con.execute("INSERT INTO proposals VALUES ('P-husk', 'CS-OLD', 1, 'base_query', 'producer_licenses', NULL, NULL, "
                    "'[]', 'Add Dataset', 'ui', 'j.doe', '[]', NULL, 'pending', NULL, NULL, ?, NULL)", (stamp,))
        # A Studio selection that matched the published catalog: the digest covered the base query kind.
        con.execute("INSERT INTO studio_sessions (id, domain, title, owner, request_key, request_hash, context, state, "
                    "revision, base_version, created_at, updated_at) VALUES ('S-test', ?, 'Test', 'j.doe', 'k', 'h', "
                    "'{}', 'draft', 1, 2, ?, ?)", (DOMAIN, stamp, stamp))
        kinds = [*published.elements, "base_query"]
        con.execute("INSERT INTO studio_selections VALUES ('S-test', ?, '[]', '{}', '{}')",
                    (refs.digest({**{k: {} for k in kinds}, **bundle}),))
        con.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")


def rows(sql):
    return sorted(map(tuple, active_source().query(sql, max_rows=50_000)["rows"]))


@pytest.fixture()
def migrated():
    format3_catalog()
    with pytest.raises(store.OutdatedCatalog):
        store.require_current()
    report = migrate()
    assert report["migrated"] and store.schema_version() == 4
    yield report
    Path(report["backup"]).unlink()
    Path(report["report"]).unlink()


def test_a_one_table_base_query_becomes_a_dataset_with_the_same_rows(migrated):
    model = store.published_model()
    ds = model.dataset("active_license_rows")
    assert ds["source"] == "PRODUCER_LICENSES" and ds["filter"]["sql"] == "LIC_STATUS = 'A'"
    assert [f["expression"]["sql"] for f in ds["fields"]] == ["AGENT_AGENCY_LIC_ID_C", "LIC_JURIS_ID_C", "UPPER(LIC_STATUS)"]
    answer = execute_query(RowsQuery(dataset="active_license_rows", columns=["license_id", "state", "status_code"],
                                     limit=50_000), model)
    assert sorted(map(tuple, answer["rows"])) == rows(ROWS_SQL.replace("[License State]", "license_state"))
    item = next(i for i in migrated["items"] if i["name"] == "active_license_rows")
    assert item["outcome"] == "dataset" and item["review"] == ["status_code"]
    # Names do not change, so the relationship and the parameter field still point at it.
    assert model.relationship("active_row_license")["from"] == "active_license_rows"
    assert model.get("verified_query", "q_active")["parameters"][0]["field"] == "active_license_rows.state"
    # The dataset keeps what was certified about its meaning, not about how a base query implemented it.
    with sqlite3.connect(CATALOG_DB) as con:
        certs = con.execute("SELECT kind, element_id, aspect FROM certifications WHERE element_id = "
                            "'active_license_rows'").fetchall()
    assert certs == [("dataset", "active_license_rows", "meaning")]


def test_a_join_becomes_a_draft_verified_query_and_what_needed_it_goes(migrated):
    model = store.published_model()
    kept = model.get("verified_query", "license_lines")
    assert kept["sql"] == JOIN_SQL and kept["status"] == "draft" and kept["dialect"] == "tsql"
    assert not model.relationship("line_of_license") and not model.get("metric", "line_count")
    assert not model.get("test", "ex_lines")
    q = model.get("verified_query", "q_lines")
    assert q["semantic_query"] is None and q["dimensions"] == [] and q["sql"] == "SELECT 1"
    assert model.get("concept", "coverage")["bindings"] == ["verified_query:license_lines",
                                                           "dataset:active_license_rows"]
    item = next(i for i in migrated["items"] if i["name"] == "license_lines")
    assert item["outcome"] == "verified_query" and "joins" in item["reason"]
    assert {"relationship:line_of_license", "metric:line_count", "test:ex_lines"} <= set(item["removed"])
    assert "verified_query:q_lines" in item["edited"]
    assert not [i for i in validate(model, data=False) if i["level"] == "error"]


def test_receipts_history_and_change_sets_follow(migrated):
    from ihub_semantic.studio.provenance import receipt
    model = store.published_model()
    for qid in QUERIES:
        assert receipt(model, model.get("verified_query", qid)), qid
    for version in (1, 2):
        old = store.model_at_version(version)
        assert "base_query" not in old.elements or not old.elements["base_query"]
        assert not [i for i in validate(old, data=False) if i["level"] == "error"], version
    assert [h["version"] for h in store.element_history("dataset", "active_license_rows")] == [2]
    assert [h["version"] for h in store.element_history("dataset", "licenses")] == [1]

    proposals = {p["id"]: p for p in store.list_proposals("CS-OPEN")}
    assert proposals["P-draft"]["kind"] == "dataset" and proposals["P-edit"]["kind"] == "dataset"
    draft = store.get_model("CS-OPEN")
    assert draft.dataset("draft_rows")["source"] == "PRODUCERS"
    assert draft.dataset("licenses")["label"] == "Producer licenses"
    husk = next(p for p in store.list_proposals("CS-OLD") if p["id"] == "P-husk")
    assert husk["kind"] == "dataset"
    store.draft_model("CS-OLD")

    with sqlite3.connect(CATALOG_DB) as con:
        revision = con.execute("SELECT draft_revision FROM studio_selections WHERE session_id = 'S-test'").fetchone()[0]
    assert revision == refs.digest(model.elements)
    assert json.loads(Path(migrated["report"]).read_text())["items"]


def test_dry_run_changes_nothing():
    format3_catalog()
    with sqlite3.connect(CATALOG_DB) as con:
        before = con.execute("SELECT kind, id, body FROM elements ORDER BY kind, id").fetchall()
    report = migrate(dry_run=True)
    assert report["dry_run"] and not report["migrated"] and report["backup"] is None
    assert {i["name"] for i in report["items"]} >= {"active_license_rows", "license_lines", "draft_rows"}
    assert store.schema_version() == 3
    with sqlite3.connect(CATALOG_DB) as con:
        assert con.execute("SELECT kind, id, body FROM elements ORDER BY kind, id").fetchall() == before
