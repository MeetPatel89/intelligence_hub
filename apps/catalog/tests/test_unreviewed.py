"""What is published without a review is marked unreviewed, and the mark follows what happens to the definition.

Also here: staging and publishing many objects at once (`store.stage`, docs/scale.md D-31), and the record of an
import with the hold a worker has on it (`ihub_semantic.imports`)."""
import pytest
import sqlalchemy as sa

from catalog_api.app import RenameIn, rename_element
from ihub_semantic import imports, refs, store
from ihub_semantic.db import catalog_database

DEV = {"name": "j.doe", "role": "developer"}
COPY = "dataset:licenses_copy"


def copy_of(name, new, **changes):
    """A dataset over the same table as a seeded one, under a new name."""
    return {**store.published_model().dataset(name), "name": new, "label": new.replace("_", " ").title(), **changes}


def marks_of(body, origin="dictionary", **given):
    return {ref: {"origin": origin, **given} for ref in refs.element_refs("dataset", body["name"], body)}


def bring(bodies, *, origin="dictionary", import_id=None):
    """Publish datasets at once, as an import does: staged as accepted, each reference marked."""
    cs = store.create_change_set("Import", "j.doe")["id"]
    staged = store.stage(cs, [{"kind": "dataset", "id": body["name"], "after": body} for body in bodies],
                         channel="dictionary", author="j.doe", accepted_by="j.doe")
    assert staged == len(bodies)
    marks = {ref: mark for body in bodies for ref, mark in marks_of(body, origin).items()}
    return store.publish_change_set(cs, "j.doe", marks=marks, import_id=import_id)


def publish(cs_id):
    for proposal in store.list_proposals(cs_id):
        if proposal["status"] == "pending":
            store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    return store.publish_change_set(cs_id, "r.kim")


def status(ref=None):
    found = store.certification_status(store.published_model())
    return found[ref] if ref else found


def field_ref(body, n):
    return f"dataset:{body['name']}/fields/{body['fields'][n]['name']}"


def test_what_an_import_publishes_at_once_is_unreviewed_and_says_where_it_came_from():
    body = copy_of("licenses", "licenses_copy")
    before = status()
    version = bring([body], import_id="IMP-1")
    assert store.published_version() == version and store.get_model(None).dataset("licenses_copy") == body
    found, fields = status(), len(body["fields"])
    own = found[COPY]
    assert own["state"] == "unreviewed"
    assert own["unreviewed"] == {"origin": "dictionary", "written": [], "given": [], "import_id": "IMP-1",
                                 "at": own["unreviewed"]["at"]}
    assert own["parts"] == {"total": fields, "certified": 0, "stale": 0, "unreviewed": fields}
    assert all(found[field_ref(body, n)]["state"] == "unreviewed" for n in range(fields))
    # What people published before is as it was, and says nothing about a review.
    assert {ref: s for ref, s in found.items() if not ref.startswith(COPY)} == before
    assert "unreviewed" not in found["dataset:licenses"] and found["dataset:licenses"]["parts"]["unreviewed"] == 0
    # One element's state is read from its own rows, and is the same.
    assert store.certification_status(store.published_model(), "dataset", "licenses_copy") == \
        {ref: s for ref, s in found.items() if ref.split("/")[0] == COPY}
    # Several of a kind are read together, a statement for many of them, and each is the same.
    names = ["licenses", *(f"gone_{n}" for n in range(store.RANGES)), "licenses_copy", "licenses"]
    assert store.certification_status(store.published_model(), "dataset", names) == \
        {ref: s for ref, s in found.items() if ref.split("/")[0] in ("dataset:licenses", COPY)}
    assert store.unreviewed_counts() == [
        {"kind": "dataset", "element": "licenses_copy", "origin": "dictionary", "count": fields + 1}]
    # The publication is an ordinary version: its change set, its history and its decision are there.
    assert store.element_history("dataset", "licenses_copy")[0]["version"] == version
    assert [d["type"] for d in store.list_decisions(COPY)] == ["published"]


def test_nothing_is_published_unreviewed_without_a_record_of_where_it_came_from():
    body = copy_of("licenses", "licenses_copy")
    cs = store.create_change_set("Import", "j.doe")["id"]
    store.stage(cs, [{"kind": "dataset", "id": body["name"], "after": body}], channel="dictionary", author="j.doe",
                accepted_by="j.doe")
    marks = marks_of(body)
    version = store.published_version()
    with pytest.raises(ValueError, match="without a review and without a record"):
        store.publish_change_set(cs, "j.doe", marks={r: m for r, m in marks.items() if r != field_ref(body, 0)})
    with pytest.raises(ValueError, match="not where a definition can come from"):
        store.publish_change_set(cs, "j.doe", marks={**marks, field_ref(body, 0): {"origin": "a guess"}})
    # Refused whole: no version, no object, no mark, and the change set is still open.
    assert store.published_version() == version and store.published_model().dataset("licenses_copy") is None
    assert store.unreviewed() == {} and store.get_change_set(cs)["status"] == "open"
    assert store.publish_change_set(cs, "j.doe", marks=marks) == version + 1


def test_marking_reviewed_clears_one_definition_or_a_dataset_with_its_fields():
    body = copy_of("licenses", "licenses_copy")
    bring([body])
    first, second, fields = field_ref(body, 0), field_ref(body, 1), len(body["fields"])
    assert store.mark_reviewed([first], "a.patel") == {"cleared": 1}
    assert status(first)["state"] == "uncertified" and "unreviewed" not in status(first)
    assert status(second)["state"] == "unreviewed" and status(COPY)["state"] == "unreviewed"
    assert status(COPY)["parts"]["unreviewed"] == fields - 1
    assert store.mark_reviewed([first, "dataset:no_such_dataset"], "a.patel") == {"cleared": 0}
    # Without `nested` a dataset's own mark goes and its fields keep theirs.
    assert store.mark_reviewed([COPY], "a.patel") == {"cleared": 1}
    assert status(COPY)["state"] == "uncertified" and status(COPY)["parts"]["unreviewed"] == fields - 1
    assert store.mark_reviewed([COPY], "r.kim", nested=True) == {"cleared": fields - 1}
    assert {s["state"] for s in store.certification_status(store.published_model(), "dataset", "licenses_copy").values()} \
        == {"uncertified"}
    assert store.unreviewed() == {}
    said = [d["text"] for d in store.list_decisions(COPY) if d["type"] == "reviewed"]
    assert said == [f"{fields - 1} fields marked reviewed by r.kim", "Marked reviewed by a.patel",
                    "1 field marked reviewed by a.patel"]
    with pytest.raises(ValueError, match="at most 500"):
        store.mark_reviewed([f"dataset:wide/fields/f{n}" for n in range(store.REVIEWED_AT_ONCE + 1)], "r.kim")


def test_certifying_an_aspect_accepts_the_definition():
    body = copy_of("licenses", "licenses_copy")
    bring([body])
    store.certify("dataset", "licenses_copy", "meaning", "a.patel", "business_owner")
    own = status(COPY)
    assert own["state"] == "uncertified" and "unreviewed" not in own and own["aspects"]["meaning"]["by"] == "a.patel"
    assert own["parts"]["unreviewed"] == len(body["fields"])  # its fields were not vouched for


def test_an_accepted_edit_clears_the_mark_of_what_it_changes_and_of_nothing_else():
    body = copy_of("licenses", "licenses_copy")
    bring([body])
    name = body["fields"][0]["name"]
    cs = store.create_change_set("Correct a description", "a.patel")["id"]
    fields = [{**f, "description": "Read and corrected"} if f["name"] == name else f for f in body["fields"]]
    store.add_proposal(cs, "dataset", "licenses_copy", after={**body, "fields": fields[::-1]}, author="a.patel")
    publish(cs)
    assert status(field_ref(body, 0))["state"] == "uncertified"
    # Neither the dataset's own text nor its other fields were changed, and moving fields is no review.
    assert status(COPY)["state"] == "unreviewed" and status(COPY)["parts"]["unreviewed"] == len(fields) - 1
    assert status(field_ref(body, 1))["state"] == "unreviewed"


@pytest.mark.parametrize(("old", "new_id", "new"), [
    (COPY, "licence_records", "dataset:licence_records"),
    (COPY + "/fields/status", "licence_status", COPY + "/fields/licence_status"),
])
def test_a_renamed_definition_is_as_unreviewed_as_it_was(old, new_id, new):
    body = copy_of("licenses", "licenses_copy")
    bring([body], origin="source", import_id="IMP-7")
    marked = len(store.unreviewed())
    before = status(old)["unreviewed"]
    publish(rename_element(RenameIn(ref=old, new_id=new_id), DEV)["change_set_id"])
    assert status(new)["state"] == "unreviewed" and status(new)["unreviewed"] == before
    assert old not in store.unreviewed() and len(store.unreviewed()) == marked
    if old == COPY:  # its fields moved with it
        assert status(new)["parts"]["unreviewed"] == len(body["fields"])
        assert store.unreviewed("dataset", "licenses_copy") == {}
        assert {m["element"] for m in store.unreviewed_counts()} == {"licence_records"}


def test_a_deleted_definition_leaves_no_mark_and_comes_back_reviewed_when_people_add_it():
    body, other = copy_of("licenses", "licenses_copy"), copy_of("producers", "producers_copy")
    bring([body, other])
    cs = store.create_change_set("Remove", "j.doe")["id"]
    store.add_proposal(cs, "dataset", "licenses_copy", after={**body, "fields": body["fields"][1:]}, author="j.doe")
    store.add_proposal(cs, "dataset", "producers_copy", after=None, author="j.doe")
    publish(cs)
    left = store.unreviewed()
    assert field_ref(body, 0) not in left and COPY in left and field_ref(body, 1) in left
    assert store.unreviewed("dataset", "producers_copy") == {}
    cs = store.create_change_set("Add again", "j.doe")["id"]
    store.add_proposal(cs, "dataset", "producers_copy", after=other, author="j.doe")
    publish(cs)
    assert status("dataset:producers_copy")["state"] == "uncertified"


def test_a_model_s_text_on_a_marked_definition_keeps_the_mark_and_says_what_it_wrote():
    body = copy_of("licenses", "licenses_copy")
    bring([body], origin="source", import_id="IMP-1")
    first = field_ref(body, 0)
    cs = store.create_change_set("Describe", "j.doe")["id"]
    fields = [{**f, "description": "Written by a model"} if n == 0 else f for n, f in enumerate(body["fields"])]
    store.stage(cs, [{"kind": "dataset", "id": "licenses_copy", "after": {**body, "fields": fields}}],
                channel="describe", author="j.doe", accepted_by="j.doe")
    store.publish_change_set(cs, "j.doe", marks={first: {"origin": "ai", "written": ["description", "description"],
                                                         "given": ["label"], "import_id": "IMP-1"}}, import_id="IMP-2")
    # What a model wrote and what the file gave are both kept, so neither is taken for the other's.
    assert status(first)["unreviewed"] | {"at": None} == {"origin": "ai", "written": ["description"], "given": ["label"],
                                                          "import_id": "IMP-1", "at": None}
    assert status(field_ref(body, 1))["unreviewed"]["origin"] == "source"
    assert {(m["origin"], m["count"]) for m in store.unreviewed_counts()} == {("ai", 1), ("source", len(fields))}


def test_a_model_s_answer_that_is_the_text_already_there_is_recorded_on_the_mark():
    body = copy_of("licenses", "licenses_copy")
    bring([body], origin="source", import_id="IMP-1")
    first, second = field_ref(body, 0), field_ref(body, 1)
    version = store.published_version()
    assert store.mark_answered({first: ["label"], second: [], "dataset:no_such/fields/x": ["label"]}, import_id="IMP-2") == 1
    assert status(first)["unreviewed"] | {"at": None} == {"origin": "ai", "written": ["label"], "given": [],
                                                          "import_id": "IMP-2", "at": None}
    # Nothing was published, and nothing else was touched.
    assert status(second)["unreviewed"]["origin"] == "source" and store.published_version() == version
    assert store.mark_answered({first: ["label"]}) == 0  # said already
    # A definition people reviewed has no mark, and gets none.
    store.mark_reviewed([first], "r.kim")
    assert store.mark_answered({first: ["label"]}) == 0 and first not in store.unreviewed("dataset", "licenses_copy")
    with pytest.raises(ValueError, match="not a reference"):
        store.mark_answered({"nonsense": ["label"]})


def test_the_marks_of_several_objects_are_read_together():
    first, second = copy_of("licenses", "licenses_copy"), copy_of("producers", "producers_copy")
    bring([first, second], import_id="IMP-1")
    both = store.unreviewed("dataset", ["licenses_copy", "producers_copy", "licenses_copy", "no_such_dataset"])
    assert both == {**store.unreviewed("dataset", "licenses_copy"), **store.unreviewed("dataset", "producers_copy")}
    assert len(both) == 2 + len(first["fields"]) + len(second["fields"]) and store.unreviewed("dataset", []) == {}


def test_staging_many_objects_records_the_proposals_one_at_a_time_would():
    model = store.published_model()
    licenses, producers = model.dataset("licenses"), model.dataset("producers")
    items = [
        {"kind": "dataset", "id": "licenses_copy", "after": copy_of("licenses", "licenses_copy")},
        {"kind": "dataset", "id": "licenses", "after": {**licenses, "description": "Every licence ever issued"}},
        {"kind": "dataset", "id": "producers", "after": producers},  # changes nothing: left out
        {"kind": "dataset", "id": "licenses", "changes": [
            {"path": ["label"], "before": licenses["label"], "after": "Licences"}], "summary": "British spelling"},
        {"kind": "dataset", "id": "licenses_copy", "after": None},  # sees the first item's object
    ]
    one, many = (store.create_change_set(title, "j.doe")["id"] for title in ("One at a time", "At once"))
    for item in items:
        given = {k: item[k] for k in ("after", "changes", "summary") if k in item}
        store.add_proposal(one, item["kind"], item["id"], channel="dictionary", author="j.doe", **given)
    assert store.stage(many, items, channel="dictionary", author="j.doe") == 4
    told = ("seq", "kind", "element_id", "before", "after", "changes", "summary", "channel", "author", "status",
            "decided_by", "refs", "descriptions")
    assert [{k: p[k] for k in told} for p in store.list_proposals(many)] == \
        [{k: p[k] for k in told} for p in store.list_proposals(one)]
    assert store.get_model(many).elements == store.get_model(one).elements
    assert store.draft_revision(many) == store.draft_revision(one)
    # Recorded as accepted when a person chose to publish them without a review of each.
    accepted = store.create_change_set("Accepted", "j.doe")["id"]
    store.stage(accepted, items[:2], channel="dictionary", author="j.doe", accepted_by="r.kim")
    assert {(p["status"], p["decided_by"]) for p in store.list_proposals(accepted)} == {("accepted", "r.kim")}
    assert store.stage(accepted, [], channel="dictionary", author="j.doe") == 0


def test_staging_stops_whole_at_a_change_that_does_not_fit_the_draft():
    cs = store.create_change_set("Import", "j.doe")["id"]
    items = [{"kind": "dataset", "id": "licenses_copy", "after": copy_of("licenses", "licenses_copy")},
             {"kind": "dataset", "id": "licenses", "changes": [
                 {"path": ["label"], "before": "Not its label", "after": "Licences"}]}]
    with pytest.raises(store.ConflictError, match="Licenses"):
        store.stage(cs, items, channel="dictionary", author="j.doe")
    assert store.list_proposals(cs) == [] and store.get_model(cs).dataset("licenses_copy") is None
    with pytest.raises(ValueError, match="Unknown object kind"):
        store.stage(cs, [{"kind": "table", "id": "x", "after": {}}], channel="dictionary", author="j.doe")
    store.abandon_change_set(cs, "j.doe", "developer")
    with pytest.raises(ValueError, match="not open"):
        store.stage(cs, items[:1], channel="dictionary", author="j.doe")


def test_what_a_publication_sends_the_store_does_not_grow_with_each_object():
    engine = catalog_database().engine

    def statements(datasets):
        sent = []

        def count(conn, cursor, statement, *_):
            sent.append(statement)
        start = store.published_version()
        bodies = [copy_of("licenses", f"copy_{start}_{n}") for n in range(datasets)]
        cs = store.create_change_set("Import", "j.doe")["id"]
        marks = {ref: mark for body in bodies for ref, mark in marks_of(body).items()}
        sa.event.listen(engine, "before_cursor_execute", count)
        try:
            store.stage(cs, [{"kind": "dataset", "id": b["name"], "after": b} for b in bodies], channel="dictionary",
                        author="j.doe", accepted_by="j.doe")
            staged = len(sent)
            store.publish_change_set(cs, "j.doe", marks=marks)
        finally:
            sa.event.remove(engine, "before_cursor_execute", count)
        assert len(store.unreviewed()) >= len(marks)
        return staged, len(sent) - staged

    few, many = statements(4), statements(44)
    # Forty more datasets with their 280 fields: a handful more statements of many rows, not ten for each.
    assert many[0] - few[0] <= 3 and many[1] - few[1] <= 10, (few, many)
    assert many[1] < 60, many


def test_an_import_is_one_record_and_one_worker_holds_its_fill_in(monkeypatch):
    record = imports.create("dictionary", "licensing.xlsx", "j.doe", {"scope": "dictionary", "fill": True},
                            {"datasets": 3})
    key = record["id"]
    assert key.startswith("IMP-") and record["options"] == {"scope": "dictionary", "fill": True}
    assert record["summary"] == {"datasets": 3} and record["fill_state"] is None and record["fill"] is None
    assert "run_token" not in record
    updated = imports.update(key, change_set_id="CS-1", version=2, summary={"datasets": 3, "fields": 21})
    assert (updated["change_set_id"], updated["version"], updated["summary"]["fields"]) == ("CS-1", 2, 21)
    with pytest.raises(ValueError, match="Cannot set"):
        imports.update(key, fill_state="done")
    with pytest.raises(ValueError, match="one of"):
        imports.create("upload", "x", "j.doe", {})
    later = imports.create("describe", "Licensing", "r.kim", {"domain": "producer_licensing"})
    assert [r["id"] for r in imports.recent()] == [later["id"], key]
    assert [r["id"] for r in imports.recent(kind="dictionary")] == [key] and imports.get("IMP-none") is None

    assert imports.queue(key, {"total": 3, "done": 0})["fill_state"] == "queued"
    assert [r["id"] for r in imports.working()] == [key]
    token = imports.claim(key)
    assert token and imports.claim(key) is None and imports.get(key)["fill_state"] == "running"
    with pytest.raises(ValueError, match="already at work"):
        imports.queue(key, {})
    assert imports.beat(key, token, {"total": 3, "done": 1}) == "running" and imports.get(key)["fill"]["done"] == 1
    assert imports.beat(key, "another-worker", {"total": 3, "done": 3}) is None and imports.get(key)["fill"]["done"] == 1
    assert imports.stop(key)["fill_state"] == "stopping" and imports.beat(key, token, {"total": 3, "done": 2}) == "stopping"
    with pytest.raises(ValueError, match="ends as one of"):
        imports.finish(key, token, "running", {})
    assert imports.finish(key, token, "stopped", {"total": 3, "done": 2}) and not imports.finish(key, token, "done", {})
    assert imports.get(key)["fill_state"] == "stopped" and imports.working() == []

    # A worker that stopped renewing its hold leaves the record interrupted, for a person to continue or end.
    imports.queue(key, {"total": 3, "done": 2})
    token = imports.claim(key)
    monkeypatch.setattr(imports, "STALE_S", -5.0)
    assert imports.get(key)["fill_state"] == "interrupted" and [r["fill_state"] for r in imports.working()] == ["interrupted"]
    assert imports.queue(key, {"total": 3, "done": 2})["fill"] == {"total": 3, "done": 2}
    assert imports.beat(key, token, {"total": 3, "done": 3}) is None  # the old worker's hold is gone
    assert imports.stop(key)["fill_state"] == "stopped"
