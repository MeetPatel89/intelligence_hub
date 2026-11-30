"""Reviewed SQL uploads for Knowledge Studio: the documented CSV and JSON formats."""
from pathlib import Path
import json

from fastapi.testclient import TestClient
import pytest

from catalog_api import uploads
from catalog_api.app import app
from ihub_semantic import store
from ihub_semantic.studio import persistence

http = TestClient(app)
REVIEWER = {"X-User": "steward", "X-Role": "reviewer"}
SAMPLE = Path(__file__).parents[3] / "samples/producer_licensing/studio_queries.csv"


def preview(name, text, status=200):
    r = http.post("/api/studio/preview", files={"file": (name, text)}, headers=REVIEWER)
    assert r.status_code == status, r.text
    return r.json()


def parse(name, text):
    return uploads.parse(name, text.encode(), dialect="tsql", connection="demo")


def test_the_template_and_the_sample_follow_the_documented_columns():
    r = http.get("/api/studio/template.csv", headers=REVIEWER)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0] == "query,label,description,ai_context"
    [row] = preview("template.csv", r.text)
    assert row["label"] == "Georgia licenses" and row["question"] == "List the Georgia license numbers"
    assert row["sql"].startswith("SELECT") and row["ai_context"].startswith("Use for")
    rows = preview("studio_queries.csv", SAMPLE.read_text())
    assert len(rows) == 3 and all(r["label"] and r["question"] and r["sql"] for r in rows)


def test_headers_match_case_insensitively_with_aliases():
    [row] = parse("q.csv", "SQL , Label,Question,AI Context\nSELECT 1,One,What is one?,Constant\n")
    assert (row["sql"], row["label"], row["question"], row["ai_context"]) == ("SELECT 1", "One", "What is one?", "Constant")
    assert row["description"] == "" and row["dialect"] == "tsql" and row["connection"] == "demo"


def test_a_csv_names_the_columns_it_is_missing():
    with pytest.raises(ValueError, match="needs the column label"):
        parse("q.csv", "query,description\nSELECT 1,One\n")
    assert "needs the columns label, description" in preview("q.csv", "sql\nSELECT 1\n", 400)["detail"]


def test_json_and_sql_files_keep_working():
    rows = parse("q.json", json.dumps({"queries": [
        {"question": "What is one?", "sql": "SELECT 1"},
        {"question": "What is two?", "description": "Two, as a constant", "sql": "SELECT 2",
         "ai_context": {"instructions": "Constant"}, "label": "Two"}]}))
    assert rows[0]["question"] == "What is one?" and rows[0]["label"] == ""
    assert (rows[1]["question"], rows[1]["description"], rows[1]["ai_context"]) == ("What is two?", "Two, as a constant", "Constant")
    assert parse("q.sql", "-- What is one?\nSELECT 1")[0]["sql"].endswith("SELECT 1")
    with pytest.raises(ValueError, match="1 to 64"):
        parse("q.json", "[]")
    with pytest.raises(ValueError, match="CSV, JSON or SQL"):
        parse("q.xlsx", "")


def test_label_and_guidance_reach_the_verified_query():
    q = {"connection": "demo", "dialect": "tsql", "question": "List the Georgia license numbers",
         "sql": "SELECT a.LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = 'GA'",
         "label": "Georgia licenses", "ai_context": "Use for state lookups"}
    r = http.post("/api/studio/sessions", json={"title": "Uploads", "domain": "producer_licensing",
                                                 "request_key": "uploads", "queries": [q]}, headers=REVIEWER)
    assert r.status_code == 201, r.text
    s = r.json()
    # A later import of the same SQL without guidance keeps what the first one gave.
    r = http.post(f"/api/studio/sessions/{s['id']}/queries", headers=REVIEWER,
                  json={"revision": s["revision"], "queries": [{**q, "label": "", "ai_context": "", "question": "Georgia license numbers"}]})
    assert r.status_code == 200, r.text
    [item] = persistence.items(s["id"])
    assert (item["label"], item["ai_context"]) == ("Georgia licenses", "Use for state lookups")
    r = http.post(f"/api/studio/sessions/{s['id']}/analyze", json={"revision": r.json()["revision"]}, headers=REVIEWER)
    assert r.status_code == 202, r.text
    model = store.get_model(http.get("/api/studio/sessions/" + s["id"], headers=REVIEWER).json()["cs_id"])
    from ihub_semantic.studio import drafts
    preview_model = drafts.Selection.load(s["id"]).preview(model)
    [vq] = [v for v in preview_model.all("verified_query") if v["artifact"] == item["artifact"]]
    assert vq["label"] == "Georgia licenses" and vq["ai_context"]["instructions"] == "Use for state lookups"


def test_replay_ignores_empty_guidance():
    q = {"connection": "demo", "dialect": "tsql", "question": "List the Georgia license numbers",
         "sql": "SELECT a.LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = 'GA'"}
    body = {"title": "Replay", "domain": "producer_licensing", "request_key": "replay", "queries": [q]}
    first = http.post("/api/studio/sessions", json=body, headers=REVIEWER).json()
    again = http.post("/api/studio/sessions", json={**body, "queries": [{**q, "label": "", "ai_context": ""}]}, headers=REVIEWER)
    assert again.status_code == 201 and again.json()["id"] == first["id"]
