"""Live feedback for dataset authoring: how many rows, whether chosen fields identify one, which values a field holds."""

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_semantic import store
from ihub_semantic.db import run_source_query


def post(client, path, **body):
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_key_check_counts_repeats_of_the_chosen_fields():
    with TestClient(app) as client:
        total = run_source_query("SELECT COUNT(*) FROM PRODUCER_LICENSES")["rows"][0][0]
        ok = post(client, "/api/technical/key_check", dataset="licenses", fields=["license_id"])
        assert ok == {"rows": total, "fields": ["license_id"], "keys": total, "repeated": 0, "unique": True}
        pairs = run_source_query("SELECT COUNT(*) FROM (SELECT DISTINCT LIC_JURIS_ID_C, LIC_STATUS FROM PRODUCER_LICENSES) d")
        repeats = post(client, "/api/technical/key_check", dataset="licenses", fields=["state", "status"])
        assert repeats["keys"] == pairs["rows"][0][0] and repeats["repeated"] > 0 and repeats["unique"] is False
        assert post(client, "/api/technical/key_check", dataset="licenses")["unique"] is None


def test_key_check_follows_an_unsaved_draft_and_its_distinct_rows():
    with TestClient(app) as client:
        draft = {**store.published_model().dataset("licenses"), "distinct": True}
        draft["fields"] = [f for f in draft["fields"] if f["name"] in ("state", "status")]
        draft["primary_key"], draft["settings"] = ["state", "status"], {"default_columns": []}
        pairs = run_source_query("SELECT COUNT(*) FROM (SELECT DISTINCT LIC_JURIS_ID_C, LIC_STATUS FROM PRODUCER_LICENSES) d")
        result = post(client, "/api/technical/key_check", body=draft, fields=["state", "status"])
        assert result["rows"] == pairs["rows"][0][0] and result["unique"] is True
        bad = client.post("/api/technical/key_check", json={"body": {**draft, "fields": "nope"}})
        assert bad.status_code == 400
        assert client.post("/api/technical/key_check", json={"dataset": "missing"}).status_code == 404
        assert client.post("/api/technical/key_check", json={"dataset": "licenses", "fields": ["nope"]}).status_code == 400


def test_profile_returns_more_top_values_on_request_and_profiles_drafts():
    with TestClient(app) as client:
        few = post(client, "/api/technical/profile", dataset="licenses", column="state")
        many = post(client, "/api/technical/profile", dataset="licenses", column="state", top=200)
        assert len(few["top_values"]) == min(15, few["distinct"]) and len(many["top_values"]) == many["distinct"]
        draft = store.published_model().dataset("licenses")
        draft["fields"].append({"name": "number_again", "label": "Number", "expression": {"sql": "LICENSE_NUMBER"}})
        assert post(client, "/api/technical/profile", body=draft, column="number_again")["rows"] == few["rows"]
        assert client.post("/api/technical/profile", json={"dataset": "licenses", "column": "state", "top": 500}).status_code == 422
