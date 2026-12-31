"""Several source tables become datasets together (`dictionary.picked`).

Someone who ticks tables in the Technical catalog gets what a data dictionary that named those tables would
give: one change set, published at once with each definition marked unreviewed, or left for review. A table
that has a dataset is left as it is, a domain is never made, and what is written is what the check showed."""
import json
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from ihub_core import ChatResponse, Message, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, config, dictionary, imports, store
from ihub_semantic.db import changed
from ihub_semantic.dictionary import Options
from ihub_semantic.sources import SQLiteSource
from ihub_semantic.storage import fulltext

DEV = {"user": "j.doe", "role": "developer"}
LICENSING = "licensing"


def publish(cs_id):
    for proposal in store.list_proposals(cs_id):
        if proposal["status"] == "pending":
            store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    return store.publish_change_set(cs_id, "r.kim")


def catalog(*domains):
    """A catalog over the licensing source that holds these domains and nothing else, as people made them."""
    store.clear()
    fulltext.clear()
    changed(reset=True)
    if domains:
        made = store.create_change_set("Domains", "r.kim")["id"]
        for name in domains:
            store.add_proposal(made, "domain", name, after={"name": name, "label": name.title()}, channel="ui",
                               author="r.kim")
        publish(made)


def picked(tables, domain=LICENSING):
    return dictionary.picked(tables, domain)


def pick(tables, domain=LICENSING, options=None, **how):
    return dictionary.apply(picked(tables, domain), options or Options(), **{**DEV, **how})


def test_picked_tables_are_published_together_with_every_definition_unreviewed():
    catalog(LICENSING)
    # A name is matched whatever its case, a table named twice is one, and one the source lacks is said.
    found = picked(["PRODUCERS", "producer_licenses", "PRODUCERS", "POLICY_ARCHIVE"])
    assert (found.kind, found.title, len(found.tables)) == \
        ("tables", "PRODUCERS, producer_licenses and POLICY_ARCHIVE", 3)
    report = dictionary.check(found)
    assert store.published_version() == 1 and imports.recent() == [] and len(store.list_change_sets()) == 1
    assert (report["kind"], report["blocked"], report["plan"]["create"]) == ("tables", None, {"dataset": 2, "field": 9})
    assert report["matched"]["missing_tables"] == {"count": 1, "items": [
        {"table": "POLICY_ARCHIVE", "domain": LICENSING, "where": ""}]}
    assert report["plan"]["undescribed"] == {"datasets": 2, "fields": 9} and report["plan"]["unreviewed"] == 11
    out = dictionary.apply(found, Options(), **DEV, expected=report["token"])
    model = store.published_model()
    assert out["version"] == store.published_version() == 2 and not out["nothing"]
    producers = model.dataset("producers")
    assert (producers["label"], producers["description"], producers["source"], producers["domain"]) == \
        ("Producers", "", "PRODUCERS", LICENSING)
    # Every column is a field, and types and keys are the source's.
    assert [one["name"] for one in producers["fields"]] == ["producer_userid_c", "producer_name", "home_state"]
    assert producers["primary_key"] == ["producer_userid_c"]
    licenses = model.dataset("producer_licenses")
    assert licenses["source"] == "PRODUCER_LICENSES" and len(licenses["fields"]) == 6
    # Each definition says nobody reviewed it and that it was named from the source. The domain is a person's.
    marks = store.unreviewed()
    assert len(marks) == 11 and {mark["origin"] for mark in marks.values()} == {"source"}
    assert {mark["import_id"] for mark in marks.values()} == {out["import"]["id"]}
    assert {ref.split("/")[0] for ref in marks} == {"dataset:producers", "dataset:producer_licenses"}
    status = store.certification_status(model)
    assert status["dataset:producers"]["state"] == status["dataset:producers/fields/home_state"]["state"] == "unreviewed"
    assert model.get("domain", LICENSING)["label"] == "Licensing" and "domain:licensing" not in marks
    # One change set, so its diff, its history and a revert work as for any other.
    change_set = store.get_change_set(out["change_set"])
    assert (change_set["title"], change_set["status"], change_set["published_version"], change_set["waiver"]) == \
        ("Onboard PRODUCERS, producer_licenses and POLICY_ARCHIVE", "published", 2, dictionary.PICK_WAIVER)
    assert change_set["description"] == \
        "Picked in the Technical catalog by j.doe and published without a review of each definition"
    proposals = store.list_proposals(out["change_set"])
    assert [(p["kind"], p["element_id"], p["status"], p["channel"], p["decided_by"]) for p in proposals] == [
        ("dataset", "producers", "accepted", "technical", "j.doe"),
        ("dataset", "producer_licenses", "accepted", "technical", "j.doe")]
    assert proposals[0]["summary"] == "Add dataset “Producers” over PRODUCERS with 3 fields"
    assert proposals[0]["evidence"] == ["Table PRODUCERS of the source"]
    record = imports.get(out["import"]["id"])
    assert (record["kind"], record["title"], record["created_by"], record["version"], record["change_set_id"]) == \
        ("tables", found.title, "j.doe", 2, out["change_set"])
    assert record["options"] == {"domain": LICENSING, "tables": 3, "publish": True, "fill": False}
    summary = record["summary"]
    assert (summary["create"], summary["made"], summary["skipped"], summary["unreviewed"], summary["domains"]) == \
        ({"dataset": 2, "field": 9}, ["producers", "producer_licenses"], 0, 11, [LICENSING])
    assert summary["matched"] == {"tables": 2, "of": 3, "columns": 0, "columns_of": 0}


def test_a_table_that_has_a_dataset_in_the_domain_is_left_as_it_is_and_listed():
    catalog(LICENSING, "claims")
    pick(["PRODUCERS"])
    store.mark_reviewed(["dataset:producers"], "a.patel")
    before, version = store.published_model().dataset("producers"), store.published_version()
    found = picked(["PRODUCERS", "PRODUCER_LOA"])
    report = dictionary.check(found)
    assert report["skipped"] == {"count": 1, "items": [{"table": "PRODUCERS", "dataset": "producers", "label": "Producers"}]}
    assert report["plan"]["create"] == {"dataset": 1, "field": 3} and report["plan"]["held"]["count"] == 0
    out = pick(["PRODUCERS", "PRODUCER_LOA"])
    model = store.published_model()
    assert model.dataset("producers") == before and model.dataset("producer_loa")["domain"] == LICENSING
    assert (out["import"]["summary"]["made"], out["import"]["summary"]["skipped"]) == (["producer_loa"], 1)
    assert "dataset:producers" not in store.unreviewed() and "dataset:producer_loa" in store.unreviewed()
    # Picked again there is nothing to do, and nothing is written: no change set and no version.
    again = pick(["PRODUCERS", "PRODUCER_LOA"])
    assert again["nothing"] and again["change_set"] is None and store.published_version() == version + 1
    assert dictionary.check(found)["plan"]["nothing"]
    # In another domain the table gets a dataset of its own, named apart from the first.
    other = pick(["PRODUCERS"], "claims")
    (name,) = other["import"]["summary"]["made"]
    assert name.startswith("producers_") and store.published_model().dataset(name)["domain"] == "claims"
    assert store.published_model().dataset("producers") == before


KEYED = """
CREATE TABLE REGIONS (REGION_ID INTEGER PRIMARY KEY, REGION_NAME TEXT);
CREATE TABLE CUSTOMERS (CUSTOMER_ID INTEGER PRIMARY KEY, CUSTOMER_NAME TEXT,
                        REGION_ID INTEGER REFERENCES REGIONS (REGION_ID), SEGMENT TEXT);
CREATE TABLE ORDERS (ORDER_ID INTEGER PRIMARY KEY, CUSTOMER_ID INTEGER REFERENCES CUSTOMERS (CUSTOMER_ID),
                     BILL_TO INTEGER REFERENCES CUSTOMERS (CUSTOMER_ID), ORDER_NOTE TEXT, PLACED_ON DATE);
CREATE TABLE SHIPMENTS (SHIPMENT_ID INTEGER PRIMARY KEY, ORDER_REF INTEGER, CARRIER TEXT, DEPOT TEXT);
"""


@pytest.fixture
def keyed(tmp_path):
    path = tmp_path / "sales.db"
    with sqlite3.connect(path) as c:
        c.executescript(KEYED)
    return SQLiteSource(path, "local", cache_dir=tmp_path)


def test_declared_keys_join_what_is_picked_to_each_other_and_to_what_is_there(keyed):
    catalog("sales")
    first = pick(["CUSTOMERS"], "sales", source=keyed)
    assert store.published_model().all("relationship") == []
    assert first["report"]["plan"]["relationships"]["datasets_without"] == 1
    # REGIONS is referred to by the dataset that is there, ORDERS refers to it twice, and nothing declares a key
    # for SHIPMENTS.
    report = dictionary.check(picked(["ORDERS", "REGIONS", "SHIPMENTS"], "sales"), source=keyed)
    assert report["plan"]["create"] == {"dataset": 3, "field": 11, "relationship": 3}
    assert report["plan"]["relationships"] == {"from_keys": 3, "from_file": 0, "unclear": 0, "without_field": 0,
                                               "datasets_without": 1}
    out = pick(["ORDERS", "REGIONS", "SHIPMENTS"], "sales", source=keyed, expected=report["token"])
    model = store.published_model()
    assert [one["name"] for one in model.dataset("orders")["fields"]] == \
        ["order_id", "customer_id", "bill_to", "order_note", "placed_on"]
    assert {one["name"]: (one["from"], one["to"], one["from_columns"], one["to_columns"], one["cardinality"])
            for one in model.all("relationship")} == {
        "orders_customer_id_to_customers": ("orders", "customers", ["customer_id"], ["customer_id"], "many_to_one"),
        "orders_bill_to_to_customers": ("orders", "customers", ["bill_to"], ["customer_id"], "many_to_one"),
        "customers_to_regions": ("customers", "regions", ["region_id"], ["region_id"], "many_to_one")}
    marks = store.unreviewed()
    assert {(marks[f"relationship:{one['name']}"]["origin"], marks[f"relationship:{one['name']}"]["import_id"])
            for one in model.all("relationship")} == {("source", out["import"]["id"])}
    joined = [p["summary"] for p in store.list_proposals(out["change_set"]) if p["kind"] == "relationship"]
    assert len(joined) == 3 and all(summary.endswith("from the source's foreign key") for summary in joined)


def test_review_first_adds_what_is_picked_to_the_change_set_someone_works_in():
    catalog()
    working = store.create_change_set("Licensing model", "a.patel")["id"]
    store.add_proposal(working, "domain", LICENSING, after={"name": LICENSING, "label": "Licensing"}, channel="ui",
                       author="a.patel")
    found, review = picked(["PRODUCERS", "PRODUCER_LOA"]), Options(publish=False)
    # The domain is a draft: nothing can be published into it, and a pick makes no domain.
    assert dictionary.check(found)["blocked"] == \
        "The catalog has no published domain licensing. Publish the domain first, or choose “Review first” to add " \
        "the tables to the change set that makes it."
    assert dictionary.check(found, review)["blocked"] == "The catalog has no domain licensing."
    with pytest.raises(dictionary.Refused, match="no published domain"):
        dictionary.apply(found, Options(), **DEV)
    report = dictionary.check(found, review, change_set=working)
    assert report["blocked"] is None and report["plan"]["create"] == {"dataset": 2, "field": 6}
    assert report["plan"]["unreviewed"] == 0
    out = dictionary.apply(found, review, user="a.patel", role="business_owner", change_set=working,
                           expected=report["token"])
    assert (out["change_set"], out["version"], out["staged"]) == (working, None, 2)
    assert store.published_version() == 0 and store.unreviewed() == {} and len(store.list_change_sets()) == 1
    assert [(p["kind"], p["element_id"], p["status"], p["channel"], p["author"])
            for p in store.list_proposals(working)] == [
        ("domain", LICENSING, "pending", "ui", "a.patel"), ("dataset", "producers", "pending", "technical", "a.patel"),
        ("dataset", "producer_loa", "pending", "technical", "a.patel")]
    record = imports.get(out["import"]["id"])
    assert (record["kind"], record["change_set_id"], record["version"], record["options"]["publish"]) == \
        ("tables", working, None, False)
    # The draft has both now, so picked again there they are left as they are.
    again = dictionary.check(found, review, change_set=working)
    assert again["skipped"]["count"] == 2 and again["plan"]["nothing"]
    # People accept and publish it as they do any change set, and then it is reviewed.
    publish(working)
    assert store.unreviewed() == {} and len(store.published_model().datasets()) == 2
    # With no change set to add to, a pick left for review opens one of its own.
    alone = dictionary.apply(picked(["PRODUCER_KEY"]), review, user="a.patel", role="business_owner")
    opened = store.get_change_set(alone["change_set"])
    assert (opened["title"], opened["status"], opened["description"]) == \
        ("Onboard PRODUCER_KEY", "open", "Picked in the Technical catalog by a.patel for review")
    # A change set that is closed takes nothing more.
    store.abandon_change_set(alone["change_set"], "a.patel", "business_owner", "Not now")
    with pytest.raises(dictionary.Refused, match="is not open"):
        dictionary.check(picked(["PRODUCER_KEY"]), review, change_set=alone["change_set"])
    with pytest.raises(dictionary.Refused, match="is not open"):
        dictionary.check(picked(["PRODUCER_KEY"]), review, change_set="CS-NONE")


def test_publishing_a_pick_at_once_is_for_developers_and_reviewers_and_can_be_turned_off(monkeypatch):
    catalog(LICENSING)
    with pytest.raises(store.PermissionDenied, match="Only a developer or a reviewer publishes tables at once"):
        pick(["PRODUCERS"], user="a.patel", role="business_owner")
    assert pick(["PRODUCERS"], user="r.kim", role="reviewer")["version"] == 2
    monkeypatch.setattr(config, "QUICK_PUBLISH", False)
    with pytest.raises(store.PermissionDenied, match="Publishing tables at once is turned off here .CATALOG_QUICK_PUBLISH"):
        pick(["PRODUCER_LOA"])
    assert store.published_version() == 2 and len(imports.recent()) == 1
    assert pick(["PRODUCER_LOA"], options=Options(publish=False))["staged"] == 1


def test_a_table_someone_removed_comes_back_when_it_is_picked_by_name():
    catalog(LICENSING)
    pick(["PRODUCERS"])
    removed = store.create_change_set("Not ours", "r.kim")["id"]
    store.add_proposal(removed, "dataset", "producers", after=None, channel="ui", author="r.kim")
    publish(removed)
    assert store.published_model().dataset("producers") is None
    # A data dictionary that names the table would leave it out, since a person removed it. Someone who ticks
    # the table asks for it by name.
    report = dictionary.check(picked(["PRODUCERS"]))
    assert report["plan"]["removed"]["count"] == 0 and report["plan"]["create"] == {"dataset": 1, "field": 3}
    out = pick(["PRODUCERS"])
    assert not out["nothing"] and store.published_model().dataset("producers")["source"] == "PRODUCERS"
    assert store.unreviewed()["dataset:producers"]["import_id"] == out["import"]["id"]


def test_a_pick_stops_at_the_datasets_a_catalog_is_built_for(monkeypatch):
    catalog(LICENSING)
    pick(["PRODUCERS"])
    monkeypatch.setattr(config, "DICTIONARY_MAX_DATASETS", 2)
    # PRODUCERS is there already, so two more would make three.
    found = picked(["PRODUCERS", "PRODUCER_LOA", "PRODUCER_KEY"])
    report = dictionary.check(found)
    assert report["blocked"] == \
        "These tables would bring the catalog to 3 datasets. A catalog here holds at most 2 " \
        "(CATALOG_DICTIONARY_MAX_DATASETS, which an operator may raise to 2,000). Pick fewer tables."
    assert report["plan"] is None and report["limit"] == 2
    with pytest.raises(dictionary.Refused, match="Pick fewer tables"):
        dictionary.apply(found, Options(), **DEV)
    assert len(store.published_model().datasets()) == 1
    assert pick(["PRODUCERS", "PRODUCER_LOA"])["staged"] == 1


def test_what_was_checked_is_what_a_pick_writes():
    catalog(LICENSING)
    found = picked(["PRODUCERS", "PRODUCER_LOA"])
    token = dictionary.check(found)["token"]
    assert dictionary.check(found)["token"] == token  # the same catalog, the same check
    pick(["PRODUCER_LOA"])  # someone publishes one of them in between
    with pytest.raises(dictionary.Outdated, match="after these tables were checked"):
        dictionary.apply(found, Options(), **DEV, expected=token)
    assert store.published_model().dataset("producers") is None and len(imports.recent()) == 1
    again = dictionary.check(found)
    assert again["token"] != token and again["skipped"]["count"] == 1
    assert dictionary.apply(found, Options(), **DEV, expected=again["token"])["staged"] == 1


def test_a_pick_needs_a_table_and_a_domain_the_catalog_has():
    catalog(LICENSING)
    assert dictionary.check(picked([" ", ""]))["blocked"] == "Pick at least one table."
    assert dictionary.check(picked(["PRODUCERS"], "finance"))["blocked"].startswith(
        "The catalog has no published domain finance.")
    unknown = dictionary.check(picked(["POLICY_ARCHIVE"]))
    assert unknown["blocked"] is None and unknown["plan"]["nothing"] and unknown["matched"]["missing_tables"]["count"] == 1
    # How much of the source comes in is the tables picked, whatever a caller says of a scope.
    wide = dictionary.check(picked(["PRODUCERS"]), Options(scope="everything"))
    assert wide["plan"]["create"] == {"dataset": 1, "field": 3} and wide["options"]["scope"] == "dictionary"
    assert store.published_version() == 1 and imports.recent() == []


# ---------------------------------------------------------------- over HTTP

DEVELOPER = {"X-User": "j.doe", "X-Role": "developer"}
OWNER = {"X-User": "a.patel", "X-Role": "business_owner"}
REVIEWER = {"X-User": "r.kim", "X-Role": "reviewer"}
VIEWER = {"X-User": "m.chen", "X-Role": "viewer"}
STREAM = {"Accept": "text/event-stream"}


@pytest.fixture
def http():
    catalog(LICENSING)
    return TestClient(app)


def post(http, path="", headers=DEVELOPER, **body):
    return http.post(f"/api/technical/datasets{path}", json={"domain": LICENSING, **body}, headers=headers)


def writer():
    """A model that writes every text it is asked for."""
    def reply(request):
        asked = json.loads(request.messages[-1].text)

        def texts(entry):
            name = entry["name"].replace("_", " ").title()
            made = {"label": f"{name} (AI)", "description": f"What {name} holds, as a model read it.",
                    "row_meaning": f"One {name} record", "synonyms": [f"{name} alias".lower()]}
            return {attribute: made[attribute] for attribute in entry["write"]}
        out = {"dataset": texts(asked["dataset"]), "fields": {entry["name"]: texts(entry) for entry in asked["fields"]}}
        return ChatResponse(Message.from_text("assistant", json.dumps(out)), Usage(900, 120))
    return FakeChatModel(reply)


def ended(http, import_id):
    for _ in range(600):
        record = http.get(f"/api/dictionary/imports/{import_id}", headers=DEVELOPER).json()
        if record["fill_state"] in imports.ENDED:
            return record
        time.sleep(0.05)
    raise AssertionError(f"the fill-in is still {record['fill_state']}")


def frames(res):
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    out = []
    for block in res.text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            event = next(line[7:] for line in lines if line.startswith("event: "))
            out.append((event, json.loads("".join(line[6:] for line in lines if line.startswith("data: ")))))
    return out


def test_a_check_writes_nothing_and_publishing_does_what_it_showed(http):
    tables = ["PRODUCERS", "PRODUCER_LICENSES", "PRODUCER_LOA"]
    report = post(http, "/check", tables=tables).json()
    assert (report["kind"], report["blocked"], report["matched"]["tables"]) == ("tables", None, 3)
    assert report["plan"]["create"] == {"dataset": 3, "field": 12} and report["plan"]["unreviewed"] == 15
    assert report["options"]["publish"] is True and report["publish_now"] == {"allowed": True, "reason": None}
    assert report["fill"]["available"] is False and "No chat model" in report["fill"]["reason"]
    assert store.published_version() == 1 and imports.recent() == [] and len(store.list_change_sets()) == 1

    done = post(http, tables=tables, token=report["token"]).json()
    record = done["import"]
    assert (done["version"], done["nothing"], done["staged"], done["held"]) == (2, False, 3, 0)
    assert done["datasets"] == ["producers", "producer_licenses", "producer_loa"] and "fill_error" not in done
    assert (record["kind"], record["created_by"], record["version"]) == ("tables", "j.doe", 2)
    # It is an import like a file's: listed with them, and by its own kind.
    listed = http.get("/api/dictionary/imports", headers=DEVELOPER).json()["imports"]
    assert [one["id"] for one in listed] == [record["id"]]
    assert http.get("/api/dictionary/imports", params={"kind": "tables"}, headers=DEVELOPER).json()["imports"] == listed
    assert http.get("/api/dictionary/imports", params={"kind": "dictionary"}, headers=DEVELOPER).json()["imports"] == []
    # Everything it published reads as unreviewed wherever certification is read.
    producers = http.get("/api/model").json()["certifications"]["dataset:producers"]
    assert (producers["state"], producers["unreviewed"]["origin"], producers["unreviewed"]["import_id"]) == (
        "unreviewed", "source", record["id"])
    review = http.get("/api/review").json()
    assert review["unreviewed"] == 15 and review["origins"] == {"source": 15}
    # The check the person read no longer describes what publishing would do.
    again = post(http, "/check", tables=tables).json()
    assert again["plan"]["nothing"] is True and again["skipped"]["count"] == 3 and again["token"] != report["token"]
    stale = post(http, tables=tables, token=report["token"])
    assert stale.status_code == 409 and "Check them again" in stale.json()["detail"]
    assert store.published_version() == 2


def test_who_may_not_publish_at_once_leaves_drafts_for_review(http, monkeypatch):
    tables = ["PRODUCERS", "PRODUCER_LOA"]
    report = post(http, "/check", OWNER, tables=tables).json()
    assert report["publish_now"] == {"allowed": False, "reason": "Publishing tables at once is for developers and "
                                     "reviewers. Yours are left for one of them to review."}
    assert report["options"]["publish"] is False and report["plan"]["unreviewed"] == 0
    refused = post(http, headers=OWNER, tables=tables)
    assert refused.status_code == 403 and "Only a developer or a reviewer publishes tables at once" in refused.json()["detail"]
    # Left for review they are drafts: in the change set the person works in, or in one opened for them.
    working = store.create_change_set("Licensing model", "a.patel")["id"]
    done = post(http, headers=OWNER, tables=tables, publish="review", cs_id=working, token=report["token"]).json()
    assert (done["change_set"], done["version"], done["staged"], done["datasets"]) == \
        (working, None, 2, ["producers", "producer_loa"])
    assert store.published_version() == 1 and store.unreviewed() == {}
    alone = post(http, headers=OWNER, tables=["PRODUCER_KEY"], publish="review").json()
    assert alone["change_set"] != working and store.get_change_set(alone["change_set"])["title"] == "Onboard PRODUCER_KEY"
    closed = post(http, headers=OWNER, tables=["PRODUCER_KEY"], publish="review", cs_id="CS-NONE")
    assert closed.status_code == 400 and "is not open" in closed.json()["detail"]
    # Turned off, nobody publishes at once.
    monkeypatch.setattr(config, "QUICK_PUBLISH", False)
    off = post(http, "/check", tables=["PRODUCER_LICENSES"]).json()
    assert off["publish_now"]["allowed"] is False and "CATALOG_QUICK_PUBLISH" in off["publish_now"]["reason"]
    assert post(http, tables=["PRODUCER_LICENSES"]).status_code == 403
    # A viewer reads published answers and nothing of the technical catalog.
    assert post(http, "/check", VIEWER, tables=tables).status_code == 403
    assert post(http, headers=VIEWER, tables=tables).status_code == 403


def test_tables_picked_into_a_domain_that_is_a_draft_join_it_as_drafts(http):
    working = store.create_change_set("Appointments", "j.doe")["id"]
    store.add_proposal(working, "domain", "appointments", after={"name": "appointments", "label": "Appointments"},
                       channel="ui", author="j.doe")
    tables = ["PRODUCERS", "PRODUCER_LOA"]
    # Asked to publish at once, the check says why that cannot be and works out the drafts instead.
    report = post(http, "/check", tables=tables, domain="appointments", cs_id=working).json()
    assert report["publish_now"] == {"allowed": False, "reason": (
        f"Appointments is still a draft in {working}, so its tables are added there as drafts. Once {working} is "
        "published, tables can be published into Appointments at once.")}
    assert (report["blocked"], report["options"]["publish"], report["plan"]["unreviewed"]) == (None, False, 0)
    assert report["plan"]["create"] == {"dataset": 2, "field": 6}
    assert store.published_version() == 1 and len(store.list_proposals(working)) == 1
    done = post(http, tables=tables, domain="appointments", publish="review", cs_id=working, token=report["token"]).json()
    assert (done["change_set"], done["version"], done["datasets"]) == (working, None, ["producers", "producer_loa"])
    assert [(p["kind"], p["status"], p["author"]) for p in store.list_proposals(working)] == [
        ("domain", "pending", "j.doe"), ("dataset", "pending", "j.doe"), ("dataset", "pending", "j.doe")]
    assert store.published_version() == 1 and store.unreviewed() == {}
    # Publishing at once stays refused, and so does a change set that does not make the domain.
    more = {"tables": ["PRODUCER_KEY"], "domain": "appointments"}
    refused = post(http, **more, cs_id=working)
    assert refused.status_code == 400 and "no published domain appointments" in refused.json()["detail"]
    other = store.create_change_set("Something else", "j.doe")["id"]
    assert "no published domain appointments" in post(http, "/check", **more, cs_id=other).json()["blocked"]
    # Published, the domain takes tables at once, also while someone changes it in a change set.
    publish(working)
    changing = store.create_change_set("Say what it is", "j.doe")["id"]
    domain = store.published_model().get("domain", "appointments")
    store.add_proposal(changing, "domain", "appointments", after={**domain, "description": "Who may sell what"},
                       channel="ui", author="j.doe")
    report = post(http, "/check", **more, cs_id=changing).json()
    assert report["publish_now"] == {"allowed": True, "reason": None} and report["options"]["publish"] is True
    assert post(http, **more, cs_id=changing, token=report["token"]).json()["version"] == 3


def test_drafts_of_a_draft_domain_answer_in_ask_and_are_accepted_together(http):
    """Nothing is published until the reviewer's last step, and nobody has to be to try the tables."""
    working = store.create_change_set("Appointments", "j.doe")["id"]
    store.add_proposal(working, "domain", "appointments", after={"name": "appointments", "label": "Appointments"},
                       channel="ui", author="j.doe")
    asked = {"tables": ["PRODUCERS", "PRODUCER_LOA"], "domain": "appointments", "cs_id": working, "publish": "review"}
    token = post(http, "/check", **asked).json()["token"]
    assert post(http, **asked, token=token).json()["datasets"] == ["producers", "producer_loa"]
    question = {"question": "How many producers are there?", "domain": "appointments", "cs_id": working}
    answer = http.post("/api/ask", headers=DEVELOPER, json=question).json()
    assert (answer["query"]["dataset"], len(answer["rows"])) == ("producers", 1) and store.published_version() == 1
    # What the page showed is accepted in one step by whoever may accept, and published by a reviewer as before.
    path, shown = f"/api/changesets/{working}", [p["id"] for p in store.list_proposals(working)]
    assert http.post(f"{path}/accept", headers=VIEWER, json={"proposals": shown}).status_code == 403
    assert http.post(f"{path}/accept", headers=DEVELOPER, json={"proposals": []}).status_code == 422
    assert http.post("/api/changesets/CS-NONE/accept", headers=DEVELOPER, json={"proposals": shown}).status_code == 404
    done = http.post(f"{path}/accept", headers=DEVELOPER, json={"proposals": shown})
    assert (done.status_code, done.json()) == (200, {"accepted": 3, "waiting": {}})
    assert http.post(f"{path}/publish", headers=DEVELOPER, json={}).status_code == 403
    assert http.post(f"{path}/publish", headers=REVIEWER, json={"waiver": "Trying it"}).json() == {"version": 2}
    assert store.unreviewed() == {} and set(store.published_model().elements["dataset"]) == {"producers", "producer_loa"}


def test_what_cannot_be_published_is_refused_with_what_to_do(http, monkeypatch):
    assert post(http, "/check", tables=[]).status_code == 422
    assert post(http, "/check", tables=["T"] * 2001).status_code == 422
    assert post(http, "/check", tables=["PRODUCERS"], publish="later").status_code == 422
    assert http.post("/api/technical/datasets/check", json={"tables": ["PRODUCERS"]}, headers=DEVELOPER).status_code == 422
    blocked = post(http, "/check", tables=["PRODUCERS"], domain="finance").json()
    assert blocked["blocked"].startswith("The catalog has no published domain finance.") and blocked["plan"] is None
    refused = post(http, tables=["PRODUCERS"], domain="finance")
    assert refused.status_code == 400 and refused.json()["detail"] == blocked["blocked"]
    monkeypatch.setattr(config, "DICTIONARY_MAX_DATASETS", 1)
    many = post(http, "/check", tables=["PRODUCERS", "PRODUCER_LOA"]).json()
    assert "would bring the catalog to 2 datasets" in many["blocked"] and many["limit"] == 1
    assert post(http, tables=["PRODUCERS", "PRODUCER_LOA"]).status_code == 400
    assert store.published_version() == 1 and imports.recent() == []


def test_a_check_and_a_publication_stream_their_steps(http):
    tables = ["PRODUCERS", "PRODUCER_LOA"]
    streamed = frames(post(http, "/check", {**DEVELOPER, **STREAM}, tables=tables))
    kinds = [kind for kind, _ in streamed]
    assert kinds[-1] == "result" and set(kinds[:-1]) == {"progress"}
    done = frames(post(http, headers={**DEVELOPER, **STREAM}, tables=tables, token=streamed[-1][1]["token"]))
    assert done[-1][0] == "result" and done[-1][1]["version"] == 2
    assert any("Writing the catalog" in json.dumps(event) for kind, event in done if kind == "progress")
    refused = frames(post(http, headers={**DEVELOPER, **STREAM}, tables=tables, token="another"))
    assert refused[-1] == ("error", {"status": 409, "detail": refused[-1][1]["detail"]})


def test_a_model_fills_what_picked_tables_lack_and_its_work_is_followed(http):
    tables = ["PRODUCERS", "PRODUCER_LOA"]
    with ai.use(ai.Services(chat=writer())):
        report = post(http, "/check", tables=tables, fill=True).json()
        estimate = report["fill"]
        # Nothing of a picked table is described: every definition lacks text.
        assert (estimate["available"], estimate["datasets"], estimate["definitions"]) == (True, 2, 8)
        later = post(http, "/check", tables=tables, fill=True, publish="review").json()["fill"]
        assert later["available"] is False and "Review first" in later["reason"]
        done = post(http, tables=tables, fill=True, token=report["token"]).json()
        assert done["import"]["fill_state"] in ("queued", "running", "done") and "fill_error" not in done
        record = ended(http, done["import"]["id"])
    fill = record["fill"]
    assert (record["fill_state"], fill["done"], fill["failed"], fill["left"]) == ("done", 2, 0, 0)
    assert fill["written"] == estimate["attributes"] and fill["scope"]["datasets"] == ["producers", "producer_loa"]
    loa = store.published_model().dataset("producer_loa")
    assert loa["row_meaning"] == "One Producer Loa record"
    assert store.unreviewed("dataset", "producer_loa")["dataset:producer_loa"]["origin"] == "ai"
    # Without a model the tables are published all the same, and the answer says why nothing was filled.
    bare = post(http, tables=["PRODUCER_KEY"], fill=True).json()
    assert bare["version"] == store.published_version() and "No chat model" in bare["fill_error"]
    assert store.published_model().dataset("producer_key")["description"] == ""


def test_select_all_that_match_names_the_tables_without_a_dataset_up_to_the_room_there_is(http, monkeypatch):
    def names(**params):
        return http.get("/api/technical/table-names", params={"domain": LICENSING, **params}, headers=DEVELOPER).json()
    every = names()
    assert every["total"] == 7 and len(every["names"]) == 7 and every["room"] == 500
    whole = http.get("/api/technical/tables", params={"domain": LICENSING}, headers=DEVELOPER).json()
    assert every["names"] == [row["name"] for row in whole["tables"]]  # in the listing's order
    # Matched as the listing matches: by table name first, then by a column's name.
    assert names(q="loa")["names"] == ["PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"]
    listed = http.get("/api/technical/tables", params={"domain": LICENSING, "q": "loa"}, headers=DEVELOPER).json()
    assert [row["name"] for row in listed["tables"]][:2] == ["PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"]
    assert listed["room"] == 500
    # A table that has a dataset in the domain, published or draft, is not offered.
    post(http, tables=["PRODUCER_LOA"])
    working = post(http, tables=["PRODUCERS"], publish="review").json()["change_set"]
    assert names(q="loa") == {"names": ["RegEd_LOA_Codes_Licenses"], "total": 1, "room": 499}
    assert "PRODUCERS" in names()["names"] and "PRODUCERS" not in names(cs=working)["names"]
    assert names(cs=working)["room"] == 498
    # In another domain it is still free.
    assert names(domain="claims", q="loa")["total"] == 2
    # No more names than the catalog has room for, however many match.
    monkeypatch.setattr(config, "DICTIONARY_MAX_DATASETS", 3)
    few = names()
    assert (len(few["names"]), few["total"], few["room"]) == (2, 6, 2)
