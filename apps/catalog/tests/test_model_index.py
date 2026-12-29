"""The model is read as an index, with whole elements, cards and search on request (docs/scale.md, D-9)."""
import pytest
from fastapi.testclient import TestClient

from catalog_api import modelview
from catalog_api.app import app
from ihub_semantic import store

DEV = {"X-User": "j.doe", "X-Role": "developer"}
OWNER = {"X-User": "b.owner", "X-Role": "business_owner"}


@pytest.fixture()
def client():
    with TestClient(app) as found:
        yield found


def whole(client, kind, eid, cs=None):
    response = client.get(f"/api/model/{kind}/{eid}", params={"cs": cs} if cs else None)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_index_lists_every_element_without_fields_and_values(client):
    model = store.published_model()
    index = client.get("/api/model").json()
    assert {kind: sorted(items) for kind, items in index["elements"].items()} == \
        {kind: sorted(items) for kind, items in model.elements.items()}
    assert all("fields" not in body for body in index["elements"]["dataset"].values())
    assert all("values" not in body for body in index["elements"]["value_mapping"].values())
    licenses = model.dataset("licenses")
    assert index["elements"]["dataset"]["licenses"] == {k: v for k, v in licenses.items() if k != "fields"}
    summary = index["summary"]["dataset"]["licenses"]
    assert summary["field_count"] == len(licenses["fields"])
    assert summary["value_mappings"] == sorted({f["value_mapping"] for f in licenses["fields"] if f.get("value_mapping")})
    mapping = next(iter(model.elements["value_mapping"].values()))
    listed = index["summary"]["value_mapping"][mapping["name"]]
    assert listed["value_count"] == len(mapping["values"])
    assert listed["first_values"] == [{"value": v["value"], "label": v["label"]} for v in mapping["values"][:4]]
    # Kinds with no unbounded part are whole, and nothing nested is in the index's state.
    assert index["elements"]["relationship"] == model.elements["relationship"]
    assert index["certifications"] and not any("/" in ref for ref in index["certifications"])
    assert index["certifications"]["dataset:licenses"]["parts"]["total"] == len(licenses["fields"])


def test_an_element_is_read_whole_with_what_is_nested_in_it(client):
    licenses = store.published_model().dataset("licenses")
    found = whole(client, "dataset", "licenses")
    assert found["body"] == licenses and found["drafted"] == []
    assert sorted(found["certifications"]) == sorted(
        ["dataset:licenses", *(f"dataset:licenses/fields/{f['name']}" for f in licenses["fields"])])
    assert found["certifications"] == {ref: status for ref, status in
                                       store.certification_status(store.published_model()).items()
                                       if ref.split("/")[0] == "dataset:licenses"}
    assert found["digest"] == client.get("/api/model").json()["summary"]["dataset"]["licenses"]["digest"]
    assert client.get("/api/model/dataset/no_such_dataset").status_code == 404


def test_the_digest_changes_with_the_body_and_with_what_is_certified_inside(client):
    digest = lambda cs=None: client.get("/api/model", params={"cs": cs} if cs else None).json()["summary"]["dataset"]  # noqa: E731
    before = digest()
    licenses = store.published_model().dataset("licenses")
    field = licenses["fields"][0]["name"]
    assert client.post("/api/certify", headers=OWNER, json={
        "kind": "dataset", "element_id": f"licenses/fields/{field}", "aspect": "meaning"}).status_code == 200
    certified = digest()
    assert certified["licenses"]["digest"] != before["licenses"]["digest"]
    assert {name: d["digest"] for name, d in certified.items() if name != "licenses"} == \
        {name: d["digest"] for name, d in before.items() if name != "licenses"}
    assert whole(client, "dataset", "licenses")["digest"] == certified["licenses"]["digest"]

    cs = store.create_change_set("Rename a field", "j.doe")["id"]
    after = {**licenses, "fields": [{**f, "label": "Renamed"} if f["name"] == field else f for f in licenses["fields"]]}
    assert client.post("/api/edit", headers=DEV, json={
        "cs_id": cs, "kind": "dataset", "element_id": "licenses", "after": after, "base": licenses}).status_code == 200
    index = client.get("/api/model", params={"cs": cs}).json()
    assert index["drafted"] == ["dataset:licenses"]
    assert index["summary"]["dataset"]["licenses"]["digest"] != certified["licenses"]["digest"]
    drafted = whole(client, "dataset", "licenses", cs)
    assert drafted["drafted"] == ["dataset:licenses", f"dataset:licenses/fields/{field}"]
    assert drafted["digest"] == index["summary"]["dataset"]["licenses"]["digest"]
    assert digest() == certified  # the published model is as it was


def test_an_index_entry_cannot_be_saved_in_place_of_the_element(client):
    index = client.get("/api/model").json()["elements"]
    licenses = store.published_model().dataset("licenses")
    for sent in ({"after": index["dataset"]["licenses"], "base": licenses},
                 {"after": licenses, "base": index["dataset"]["licenses"]}):
        response = client.post("/api/edit", headers=DEV, json={"kind": "dataset", "element_id": "licenses", **sent})
        assert response.status_code == 422 and "with its fields" in response.json()["detail"]
    assert store.published_model().dataset("licenses") == licenses


def test_cards_show_small_datasets_whole_and_wide_ones_by_their_keys(client):
    model = store.published_model()
    names = [d["name"] for d in model.datasets()]
    cards = client.post("/api/model/cards", json={"datasets": [*names, "no_such_dataset"]}).json()
    assert sorted(cards) == sorted(names)
    for name, card in cards.items():
        fields = model.dataset(name)["fields"]
        assert card["field_count"] == len(fields) and 0 < len(card["fields"]) <= modelview.CARD_FIELDS
        assert len(fields) > modelview.CARD_FIELDS or len(card["fields"]) == len(fields)
        assert [f["name"] for f in card["fields"]] == [f["name"] for f in fields if f["name"] in
                                                       {c["name"] for c in card["fields"]}]  # the dataset's order

    licenses = model.dataset("licenses")
    wide = {**licenses, "name": "wide", "label": "Wide", "primary_key": ["extra_29"], "fields": licenses["fields"][:1] + [
        {**licenses["fields"][0], "name": f"extra_{n}", "label": f"Extra {n}"} for n in range(30)]}
    cs = store.create_change_set("A wide dataset", "j.doe")["id"]
    store.add_proposal(cs, "dataset", "wide", after=wide, author="j.doe")
    card = client.post("/api/model/cards", json={"cs_id": cs, "datasets": ["wide"]}).json()["wide"]
    shown = [f["name"] for f in card["fields"]]
    # Its first fields and its key, in the dataset's order, not the other 25.
    assert card["field_count"] == 31 and shown == [*(f["name"] for f in wide["fields"][:5]), "extra_29"]
    assert client.post("/api/model/cards", json={"datasets": ["x"] * 201}).status_code == 422


def test_certification_state_is_read_for_named_references(client):
    licenses = store.published_model().dataset("licenses")
    wanted = [f"dataset:licenses/fields/{licenses['fields'][0]['name']}", "dataset:licenses", "dataset:nowhere/fields/x",
              "relationship:no_such"]
    found = client.post("/api/model/certifications", json={"refs": wanted}).json()
    everything = store.certification_status(store.published_model())
    assert found == {ref: everything[ref] for ref in wanted[:2]}
    assert client.post("/api/model/certifications", json={"refs": ["x"] * 201}).status_code == 422


def test_search_finds_datasets_fields_relationships_and_values(client):
    def search(**params):
        return client.get("/api/model/search", params=params).json()

    model = store.published_model()
    licenses = model.dataset("licenses")
    assert search(q=licenses["label"])["hits"][0] == {"ref": "dataset:licenses", "kind": "dataset", "label": licenses["label"]}
    field = licenses["fields"][0]
    by_source = search(q=field["name"], kinds="field")["hits"]
    assert {"ref": f"dataset:licenses/fields/{field['name']}", "kind": "field",
            "label": f"{licenses['label']} › {field['label']}"} in by_source
    assert all(hit["kind"] == "field" for hit in by_source)
    mapping = next(iter(model.elements["value_mapping"].values()))
    assert any(hit["ref"] == f"value_mapping:{mapping['name']}" for hit in
               search(q=mapping["values"][0]["label"], kinds="value", limit=50)["hits"])
    # A picker that has not been typed in yet gets the first of what it asked for, and is told there is more.
    first = search(kinds="field", limit=3)
    assert len(first["hits"]) == 3 and first["more"] is True
    assert search(q="no such thing anywhere")["hits"] == []
    # One dataset's fields, for a field picker; a domain with the datasets its relationships reach; metrics on request.
    assert {hit["ref"].split("/")[0] for hit in search(kinds="field", dataset="licenses", limit=50)["hits"]} == {"dataset:licenses"}
    domain = licenses["domain"]
    own = {d["name"] for d in model.datasets(domain)}
    reached = own | {end for r in model.all("relationship") if r["from"] in own or r["to"] in own for end in (r["from"], r["to"])}
    assert {hit["ref"][8:] for hit in search(kinds="dataset", domain=domain, related="true", limit=50)["hits"]} == reached
    metrics = model.all("metric")
    assert {hit["ref"] for hit in search(kinds="metric", limit=50)["hits"]} == {f"metric:{m['name']}" for m in metrics}
    assert not any(hit["kind"] == "metric" for hit in search(q=metrics[0]["label"] if metrics else "x")["hits"])
    # Value mappings by their own name, for a picker, and a preferred domain's elements first.
    assert {hit["ref"] for hit in search(kinds="value_mapping", limit=50)["hits"]} == \
        {f"value_mapping:{name}" for name in model.elements["value_mapping"]}
    assert search(q=mapping["label"], kinds="value_mapping")["hits"][0] == {
        "ref": f"value_mapping:{mapping['name']}", "kind": "value_mapping", "label": mapping["label"]}
    cs = store.create_change_set("Another domain", "j.doe")["id"]
    store.add_proposal(cs, "domain", "aaa_other", after={"name": "aaa_other", "label": "Aaa other"}, author="j.doe")
    store.add_proposal(cs, "dataset", "aaa_first", author="j.doe",
                       after={**licenses, "name": "aaa_first", "label": "Aaa first", "domain": "aaa_other"})
    listed = [hit["ref"] for hit in search(kinds="dataset", cs=cs, limit=50)["hits"]]
    preferred = [hit["ref"] for hit in search(kinds="dataset", cs=cs, prefer=domain, limit=50)["hits"]]
    mine = [f"dataset:{name}" in {f"dataset:{d}" for d in own} for name in (ref[8:] for ref in preferred)]
    assert listed[0] == "dataset:aaa_first" and sorted(listed) == sorted(preferred)
    assert mine == sorted(mine, reverse=True) and mine[0] and not mine[preferred.index("dataset:aaa_first")]
    assert client.get("/api/model/search", params={"limit": 500}).status_code == 422


def test_a_value_mapping_names_the_fields_that_use_it(client, monkeypatch):
    found = whole(client, "value_mapping", "us_states")
    model = store.published_model()
    using = [(d["name"], f["name"]) for d in model.all("dataset") for f in d["fields"] if f.get("value_mapping") == "us_states"]
    assert found["used_by"]["total"] == len(using) > 0
    first = found["used_by"]["fields"][0]
    dataset, field = using[0]
    assert first == {"ref": f"dataset:{dataset}/fields/{field}", "dataset": dataset, "field": field,
                     "label": f"{model.dataset(dataset)['label']} › {model.field(dataset, field)['label']}"}
    assert "used_by" not in whole(client, "dataset", "licenses")
    # The first fields are named and the rest are counted; a mapping no field uses says so.
    monkeypatch.setattr(modelview, "USED_BY", 1)
    wide = model.copy()
    wide.dataset("licenses")["fields"].append({**model.field(dataset, field), "name": "second_state"})
    wide.put("value_mapping", "spare", {**model.value_mapping("us_states"), "name": "spare"})
    assert len(modelview.used_by(wide, "us_states")["fields"]) == 1
    assert modelview.used_by(wide, "us_states")["total"] == len(using) + 1
    assert modelview.used_by(wide, "spare") == {"fields": [], "total": 0}
