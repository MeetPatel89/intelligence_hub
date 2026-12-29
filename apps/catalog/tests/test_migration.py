"""A catalog/v1 database (frozen before the format change) migrates to the Ossie-aligned format."""

import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

from ihub_semantic import storage, store
from ihub_semantic.db import CATALOG_DB
from ihub_semantic.migrate import migrate
from ihub_semantic.runtime import ask, run_examples
from ihub_semantic.sources import active_source
from ihub_semantic.studio.provenance import receipt, schema_signature
from ihub_semantic.validation import validate

# Older formats exist only in SQLite catalogs: a server store is created at the current one.
pytestmark = pytest.mark.skipif(storage.settings().kind != "sqlite", reason="migrates a SQLite catalog")
FIXTURE = Path(__file__).parent / "fixtures" / "catalog_v1.json"
_spec = importlib.util.spec_from_file_location("golden_answers", Path(__file__).with_name("test_golden_answers.py"))
golden = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(golden)
CASES, rows_digest = golden.CASES, golden.rows_digest


def load_v1():
    tables = json.loads(FIXTURE.read_text())["tables"]
    con = sqlite3.connect(CATALOG_DB)
    for table, rows in tables.items():
        if table in ("sqlite_sequence", "meta"):
            continue
        con.execute(f"DELETE FROM {table}")
        for row in rows:
            cols = ", ".join(row)
            con.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))
    con.execute("DELETE FROM meta")
    con.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    con.commit()
    con.close()


@pytest.fixture()
def migrated():
    load_v1()
    with pytest.raises(store.OutdatedCatalog, match="catalog migrate"):
        store.require_current()
    report = migrate()
    assert report["migrated"] and store.schema_version() == 4
    assert Path(report["backup"]).exists()
    yield report
    Path(report["backup"]).unlink()


def test_published_answers_and_history_survive(migrated):
    model = store.published_model()
    assert not [i for i in validate(model) if i["level"] == "error"]
    for domain, question, dataset, columns, count, digest in CASES:
        result = ask(question, model, domain)
        if "erminated" in question and domain == "producer_licensing":
            # Near misses of the published recipe "How many terminated licenses" offer it as a suggestion,
            # and answer from the catalog when the person declines it.
            assert [x["name"] for x in result["suggestions"]] == ["query_a898f789e47d86b037bec649"], question
            result = ask(question, model, domain, route="catalog")
        assert [c["key"] for c in result["columns"]] == columns, question
        assert (result["row_count"], rows_digest(result["rows"])) == (count, digest), question
    assert all(r["passed"] for r in run_examples(model))

    # The release receipt was re-signed for the migrated dependency closure, so the recipe still answers.
    query = model.get("verified_query", "query_a898f789e47d86b037bec649")
    assert query["semantic_query"]["type"] == "metric" and receipt(model, query)
    # The fixture was frozen against another copy of the source; record this copy's schema signature.
    with sqlite3.connect(CATALOG_DB) as con:
        con.execute("UPDATE studio_releases SET schema_hash = ?",
                    (schema_signature(active_source().metadata({"PRODUCER_LICENSES"})),))
    recipe = ask("How many terminated licenses", model, "producer_licensing")
    assert recipe["planner"] == "published_recipe" and recipe["rows"] == [[22]]

    for version in (1, 2):
        old = store.model_at_version(version)
        assert not [i for i in validate(old, data=False) if i["level"] == "error"], version
    assert store.model_at_version(1).get("verified_query", "query_a898f789e47d86b037bec649") is None
    history = store.element_history("relationship", "licenses_held_by")
    assert [h["version"] for h in history] == [1]


def test_objects_are_renamed_and_relationships_follow_ossie(migrated):
    model = store.published_model()
    # The v1 SQL dataset joins three tables, so it became a draft verified query that keeps its SQL, and the
    # relationship that used it as a row source is gone. The report says so.
    assert set(model.elements["relationship"]) == {"licenses_held_by", "contracts_held_by"}
    assert "base_query" not in model.elements and not model.dataset("license_product_lines")
    kept = model.get("verified_query", "license_product_lines")
    assert kept["sql"].startswith("SELECT DISTINCT") and kept["status"] == "draft"
    assert kept["tags"] == ["converted_base_query"]
    item = next(i for i in migrated["items"] if i["name"] == "license_product_lines")
    assert item["outcome"] == "verified_query" and "relationship:covers_product_line" in item["removed"]
    assert migrated["renamed"]["dataset:license_product_lines"] == "verified_query:license_product_lines"
    assert model.value_mapping("license_status")["domain"] == "producer_licensing"
    assert "Qualify" in model.get("domain", "producer_licensing")["ai_context"]["instructions"]
    assert {"dataset:licenses/relationships/held_by": "relationship:licenses_held_by",
            "vocabulary:us_states": "value_mapping:us_states"}.items() <= migrated["renamed"].items()
    with sqlite3.connect(CATALOG_DB) as con:
        elements = [r[0] for r in con.execute("SELECT element FROM decisions")]
    assert not any(e.startswith(("vocabulary:", "rule:", "reference_query:")) or "/relationships/" in e
                   for e in elements)


def test_studio_contracts_become_metrics_and_verified_queries(migrated):
    model = store.published_model()
    count = model.get("verified_query", "query_a898f789e47d86b037bec649")
    metric = model.get("metric", count["semantic_query"]["metrics"][0]["metric"])
    assert metric["expression"]["sql"] == "COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'T')"
    georgia = model.get("verified_query", "query_92b35c869963459831cd182f")
    assert georgia["sql"] == "SELECT a.LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = :state"
    assert georgia["parameters"][0]["default"] == "GA" and georgia["semantic_query"]["dataset"] == "licenses"
    assert not model.elements.get("rule") and not model.elements.get("reference_query")
    assert migrated["renamed"]["rule:count_non_null_853e53636fa417da8aee"] == f"metric:{metric['name']}"


def test_certifications_and_open_change_sets_carry_over(migrated):
    status = store.certification_status(store.published_model())
    assert status["relationship:licenses_held_by"]["state"] == "certified"
    assert status["dataset:producers"]["state"] == "certified"
    assert status["value_mapping:license_status"]["state"] == "certified"
    assert "relationship:covers_product_line" not in status

    open_cs = next(cs for cs in store.list_change_sets("open") if cs["title"].startswith("Edit licenses"))
    draft = store.get_model(open_cs["id"])
    assert draft.field("licenses", "license_number")["label"] == "State license number"
    assert draft.relationship("licenses_held_by")["join_type"] == "inner"
    assert {"value": "S", "label": "Suspended", "description": "", "synonyms": []} in \
        draft.value_mapping("license_status")["values"]
    kinds = sorted(p["kind"] for p in store.list_proposals(open_cs["id"]))
    assert kinds == ["dataset", "relationship", "value_mapping"]
    assert all(p["author"] == "steward" for p in store.list_proposals(open_cs["id"]))


def test_migration_is_idempotent(migrated):
    assert migrate()["migrated"] is False
