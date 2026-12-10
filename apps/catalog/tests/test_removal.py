"""Deleting objects and domains through a change set, restoring them from history, and abandoning change sets."""

import json

from fastapi.testclient import TestClient

from ihub_semantic import store
from ihub_semantic.cards import planner_context
from ihub_semantic.db import catalog_conn
from catalog_api.app import app

DEV = {"X-User": "j.doe", "X-Role": "developer"}
REVIEWER = {"X-User": "r.kim", "X-Role": "reviewer"}
VIEWER = {"X-User": "v.iew", "X-Role": "viewer"}


def client():
    return TestClient(app)


def publish(c, cs_id):
    for p in store.list_proposals(cs_id):
        if p["status"] == "pending":
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    r = c.post(f"/api/changesets/{cs_id}/publish", headers=REVIEWER, json={"waiver": "test"})
    assert r.status_code == 200, r.text
    return r.json()["version"]


def test_deleting_a_dataset_takes_its_relationships_and_names_what_still_uses_it():
    c = client()
    preview = c.get("/api/removal", params={"kind": "dataset", "id": "licenses"}).json()
    assert [r["ref"] for r in preview["remove"]] == [
        "relationship:covers_product_line", "relationship:licenses_held_by", "dataset:licenses"]
    used = {r["ref"] for r in preview["used_by"]}
    assert {"metric:active_licenses", "test:ex_pa_licenses", "domain:producer_licensing"} <= used
    assert next(r for r in preview["used_by"] if r["ref"] == "metric:active_licenses")["label"]

    r = c.post("/api/remove", headers=DEV, json={"kind": "dataset", "element_id": "licenses"}).json()
    cs = r["change_set_id"]
    assert store.get_change_set(cs)["title"].startswith("Delete ")
    assert [p["after"] for p in r["proposals"]] == [None, None, None]
    review = c.get(f"/api/changesets/{cs}").json()
    assert any(p["summary"].startswith("Delete") for p in review["proposals"])
    assert any(v["level"] == "error" for v in review["validation"])
    assert not store.get_model(cs).get("dataset", "licenses")
    # Nothing is published yet.
    assert store.published_model().get("dataset", "licenses")


def test_a_domain_goes_with_everything_in_it_and_comes_back_from_history():
    c = client()
    before = store.published_model()
    owned = {(k, i) for k, items in before.elements.items() for i, b in items.items()
             if b.get("domain") == "producer_licensing"} | {("domain", "producer_licensing")}
    r = c.post("/api/remove", headers=DEV, json={"kind": "domain", "element_id": "producer_licensing"}).json()
    assert {(p["kind"], p["element_id"]) for p in r["proposals"]} == owned
    assert all(p["needs_confirmation_by"] == "reviewer" for p in r["proposals"])
    # The contracting domain's relationship to producers is left pointing at nothing.
    assert [u["ref"] for u in r["used_by"]] == ["relationship:contracts_held_by"]
    version = publish(c, r["change_set_id"])

    after = store.published_model()
    assert not [1 for k, i in owned if after.get(k, i)]
    assert "producer_licensing" not in json.dumps(c.get("/api/model").json()["elements"])
    assert "licenses" not in planner_context(after, "contracting", [], "2026-01-01")[0].lower()
    assert "producer_licensing" not in c.get("/api/export.zip").content.decode("latin-1")
    with catalog_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM element_history WHERE version = ? AND body IS NULL",
                            (version,)).fetchone()[0] == len(owned)

    gone = c.get("/api/deleted").json()
    assert [(d["kind"], d["id"]) for d in gone] == [("domain", "producer_licensing")]
    assert gone[0]["deleted_by"] == "r.kim" and gone[0]["version"] == version

    r = c.post("/api/restore", headers=DEV, json={"kind": "domain", "element_id": "producer_licensing"}).json()
    assert r["proposals"][0]["kind"] == "domain"
    publish(c, r["change_set_id"])
    restored = store.published_model()
    for kind, eid in owned:
        assert restored.get(kind, eid) == before.get(kind, eid)
    assert c.get("/api/deleted").json() == []


def test_restoring_a_dataset_brings_back_its_relationships():
    c = client()
    before = store.published_model()
    publish(c, c.post("/api/remove", headers=DEV, json={"kind": "dataset", "element_id": "licenses"}).json()["change_set_id"])
    assert [(d["kind"], d["id"]) for d in c.get("/api/deleted").json()] == [("dataset", "licenses")]
    r = c.post("/api/restore", headers=DEV, json={"kind": "dataset", "element_id": "licenses"}).json()
    assert {p["element_id"] for p in r["proposals"]} == {"licenses", "covers_product_line", "licenses_held_by"}
    publish(c, r["change_set_id"])
    assert store.published_model().get("relationship", "licenses_held_by") == before.get("relationship", "licenses_held_by")
    assert c.post("/api/restore", headers=DEV, json={"kind": "dataset", "element_id": "licenses"}).status_code == 404


def test_a_domain_with_an_unfinished_studio_session_cannot_be_deleted():
    c = client()
    with catalog_conn() as conn:
        conn.execute("INSERT INTO studio_sessions (id, domain, title, owner, request_key, request_hash, context, state,"
                     " revision, base_version, created_at, updated_at) VALUES ('S-1', 'contracting', 't', 'j.doe', 'k',"
                     " 'h', '{}', 'draft', 1, 1, 'now', 'now')")
    assert c.get("/api/removal", params={"kind": "domain", "id": "contracting"}).json()["blocked_by_sessions"] == ["S-1"]
    r = c.post("/api/remove", headers=DEV, json={"kind": "domain", "element_id": "contracting"})
    assert r.status_code == 400 and "S-1" in r.json()["detail"]


def test_viewers_cannot_delete_restore_or_abandon():
    c = client()
    cs = store.create_change_set("Mine", "j.doe")["id"]
    assert c.post("/api/remove", headers=VIEWER, json={"kind": "metric", "element_id": "active_licenses"}).status_code == 403
    assert c.post("/api/restore", headers=VIEWER, json={"kind": "metric", "element_id": "active_licenses"}).status_code == 403
    assert c.post(f"/api/changesets/{cs}/abandon", headers=VIEWER, json={}).status_code == 403
    assert c.get("/api/removal", params={"kind": "metric", "id": "nope"}).status_code == 404


def test_abandon_and_reopen_are_logged_and_only_move_between_open_and_abandoned():
    c = client()
    cs = store.create_change_set("Experiment", "j.doe")["id"]
    store.review_change_set(cs, "j.doe", "developer", "approve")
    r = c.post(f"/api/changesets/{cs}/abandon", headers=DEV, json={"reason": "Tried another way"}).json()
    assert r["status"] == "abandoned"
    assert r["reviews"][-1] | {"at": None} == {"by": "j.doe", "role": "developer", "decision": "abandon",
                                                "note": "Tried another way", "at": None}
    assert c.post(f"/api/changesets/{cs}/abandon", headers=DEV, json={}).status_code == 400
    edit = c.post("/api/edit", headers=DEV, json={"cs_id": cs, "kind": "metric", "element_id": "active_licenses", "after": None})
    assert edit.status_code == 400
    assert [x["id"] for x in c.get("/api/changesets", params={"status": "abandoned"}).json()["items"]] == [cs]

    r = c.post(f"/api/changesets/{cs}/reopen", headers=DEV).json()
    assert r["status"] == "open"
    assert [x["decision"] for x in r["reviews"]] == ["approve", "abandon", "reopen"]
    # A later review replaces the person's earlier approval but keeps the log entries.
    store.review_change_set(cs, "j.doe", "developer", "request_changes", "x")
    assert [x["decision"] for x in store.get_change_set(cs)["reviews"]] == ["abandon", "reopen", "request_changes"]
    assert c.post(f"/api/changesets/{cs}/reopen", headers=DEV).status_code == 400
    assert c.post("/api/changesets/CS-NONE/abandon", headers=DEV, json={}).status_code == 404


def test_status_is_not_patchable_and_published_change_sets_cannot_be_abandoned():
    c = client()
    cs = store.create_change_set("Patch", "j.doe")["id"]
    assert c.patch(f"/api/changesets/{cs}", headers=DEV, json={"status": "published"}).status_code == 422
    assert c.patch(f"/api/changesets/{cs}", headers=DEV, json={"title": "Renamed"}).json()["title"] == "Renamed"
    published = store.versions()[0]["change_set_id"]
    assert c.post(f"/api/changesets/{published}/abandon", headers=DEV, json={}).status_code == 400


def test_a_studio_managed_change_set_is_abandoned_from_its_session():
    c = client()
    cs = store.create_change_set("Managed", "j.doe")["id"]
    with catalog_conn() as conn:
        conn.execute("INSERT INTO studio_changesets (cs_id, session_id) VALUES (?, 'S-9')", (cs,))
    assert c.post(f"/api/changesets/{cs}/abandon", headers=DEV, json={}).status_code == 403
