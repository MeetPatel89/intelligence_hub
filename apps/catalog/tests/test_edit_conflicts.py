"""Two people editing one object in one change set: first save wins, a clashing second save is told why."""
from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_semantic import store

OWNER = {"X-User": "a.patel", "X-Role": "business_owner"}
DEV = {"X-User": "j.doe", "X-Role": "developer"}


def opened(cs_id=None):
    """The value mapping as an editor's form loaded it."""
    return store.get_model(cs_id).value_mapping("license_status")


def save(client, headers, cs_id, base, **changes):
    return client.post("/api/edit", headers=headers, json={
        "cs_id": cs_id, "kind": "value_mapping", "element_id": "license_status", "base": base,
        "after": {**base, **changes}})


def test_a_second_save_of_the_same_field_is_refused_with_who_changed_it():
    client = TestClient(app)
    cs = client.post("/api/changesets", headers=DEV, json={"title": "Wording"}).json()["id"]
    base = opened(cs)  # Both people open the same version.
    assert save(client, DEV, cs, base, description="Status of a producer license").status_code == 200
    clash = save(client, OWNER, cs, base, description="Where the license stands")
    assert clash.status_code == 409
    body = clash.json()
    assert body["detail"].startswith('Value mapping "License status" › description was changed by j.doe at ')
    assert body["detail"].endswith("after you opened it. Reload to see the current version, then make your edit again.")
    (conflict,) = body["conflicts"]
    assert conflict["path"] == ["description"] and conflict["changed_by"] == "j.doe"
    assert conflict["current"] == "Status of a producer license"
    assert opened(cs)["description"] == "Status of a producer license"  # The first save stands.


def test_saves_to_different_fields_of_one_object_both_apply():
    client = TestClient(app)
    cs = client.post("/api/changesets", headers=DEV, json={"title": "Wording"}).json()["id"]
    base = opened(cs)
    assert save(client, DEV, cs, base, description="Status of a producer license").status_code == 200
    assert save(client, OWNER, cs, base, label="License state").status_code == 200
    merged = opened(cs)
    assert (merged["description"], merged["label"]) == ("Status of a producer license", "License state")


def test_a_field_changed_by_a_publish_names_the_publisher():
    client = TestClient(app)
    base = opened()
    first = client.post("/api/changesets", headers=DEV, json={"title": "Published first"}).json()["id"]
    second = client.post("/api/changesets", headers=OWNER, json={"title": "Opened earlier"}).json()["id"]
    assert save(client, DEV, first, base, description="Published wording").status_code == 200
    for p in store.list_proposals(first):
        store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    store.publish_change_set(first, "r.kim")
    clash = save(client, OWNER, second, base, description="Stale wording")
    assert clash.status_code == 409 and " was changed by r.kim at " in clash.json()["detail"]
