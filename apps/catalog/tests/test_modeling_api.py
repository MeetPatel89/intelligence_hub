"""The modelling UI's server side: checked YAML edits, canonical text, review diffs and saved diagram layouts."""

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_semantic import store

DEV = {"X-User": "j.doe", "X-Role": "developer"}
VIEWER = {"X-User": "v.lee", "X-Role": "viewer"}
METRIC = """apiVersion: catalog/v2
kind: Metric
name: active_count
domain: producer_licensing
label: Active count
dataset: licenses
expression:
  sql: COUNT(licenses.{field})
"""


def test_yaml_check_reports_parse_errors_changes_and_model_issues_without_proposing():
    with TestClient(app) as client:
        text = client.get("/api/yaml/dataset/licenses").json()["text"]
        assert client.post("/api/yaml/validate", json={"text": text}).json() == {
            "ok": True, "errors": [], "changes": [], "issues": []}

        broken = client.post("/api/yaml/validate", json={"text": text.replace("primary_key:", "primary_keys:")}).json()
        assert not broken["ok"] and broken["errors"][0]["line"] and "primary_keys" in broken["errors"][0]["message"]

        unknown = client.post("/api/yaml/validate", json={"text": METRIC.format(field="nope")}).json()
        assert unknown["changes"] == [{"kind": "metric", "id": "active_count", "action": "create", "count": 1}]
        assert not unknown["ok"] and unknown["issues"][0]["element"] == "metric:active_count"
        assert unknown["issues"][0]["line"] == 3  # the line naming the object

        fine = client.post("/api/yaml/validate", json={"text": METRIC.format(field="license_id")}).json()
        assert fine["ok"] and fine["issues"] == []
        assert store.published_model().get("metric", "active_count") is None


def test_render_returns_the_exported_text_or_the_validation_errors():
    with TestClient(app) as client:
        body = {"name": "m", "domain": "producer_licensing", "label": "M", "expression": {"sql": "COUNT(*)"}}
        text = client.post("/api/yaml/render", json={"kind": "metric", "body": body}).json()["text"]
        assert text.startswith("apiVersion: catalog/v2\nkind: Metric\nname: m\n")
        as_json = client.post("/api/yaml/render", json={"kind": "metric", "body": body, "format": "json"}).json()["text"]
        assert '"kind": "Metric"' in as_json
        bad = client.post("/api/yaml/render", json={"kind": "metric", "body": {"name": "m"}})
        assert bad.status_code == 422 and any("expression" in e["message"] for e in bad.json()["errors"])
        assert client.post("/api/yaml/render", json={"kind": "nope", "body": {}}).status_code == 422


def test_review_carries_before_and_after_text_for_the_diff_view():
    with TestClient(app) as client:
        text = client.get("/api/yaml/dataset/licenses").json()["text"]
        cs = client.put("/api/yaml", json={"text": text.replace("label: Licenses", "label: License records", 1)},
                        headers=DEV).json()["change_set_id"]
        entry = next(d for d in client.get(f"/api/changesets/{cs}").json()["yaml_diff"] if d["id"] == "licenses")
        assert entry["before"] == text and "label: License records" in entry["after"]
        assert "+label: License records" in entry["diff"]


def test_a_proposal_can_be_located_even_when_the_change_set_is_hidden(monkeypatch):
    http = TestClient(app)
    cs = store.create_change_set("Update labels", "j.doe")["id"]
    body = store.published_model().dataset("licenses")
    proposal = store.add_proposal(cs, "dataset", "licenses", after={**body, "label": "Permits"}, author="j.doe")
    path = f"/api/proposals/{proposal['id']}/location"
    expected = {"id": proposal["id"], "change_set_id": cs}
    assert http.get(path, headers=DEV).json() == expected
    store.abandon_change_set(cs, "j.doe", "developer")
    assert http.get(path, headers=DEV).json() == expected
    assert http.get("/api/proposals/P-missing/location", headers=DEV).status_code == 404
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "test-boundary")
    for identity, status in [(VIEWER, 403), (DEV, 200)]:
        assert http.get(path, headers={**identity, "X-Catalog-Gateway-Key": "test-boundary"}).status_code == status


def test_layout_is_saved_per_domain_and_only_editors_change_it():
    with TestClient(app) as client:
        assert client.get("/api/layout/producer_licensing").json()["positions"] == {}
        saved = client.put("/api/layout/producer_licensing", json={"positions": {"licenses": {"x": 10.04, "y": -3}}},
                           headers=DEV).json()
        assert saved["positions"] == {"licenses": {"x": 10.0, "y": -3.0}} and saved["updated_by"] == "j.doe"
        assert client.put("/api/layout/producer_licensing", json={"positions": {}}, headers=VIEWER).status_code == 403
        assert client.get("/api/layout/producer_licensing").json()["positions"] == {"licenses": {"x": 10.0, "y": -3.0}}
        assert client.get("/api/layout/other_domain").json()["positions"] == {}
