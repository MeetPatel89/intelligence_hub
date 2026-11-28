"""Renames retain reviewed meaning and memory only when the changes are published."""

import pytest

from ihub_semantic import refs, store
from catalog_api.app import RenameIn, rename_element

DEV = {"name": "j.doe", "role": "developer"}


def publish(cs_id):
    for proposal in store.list_proposals(cs_id):
        if proposal["status"] == "pending":
            store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    store.publish_change_set(cs_id, "r.kim")


@pytest.mark.parametrize(("old", "new_id", "new"), [
    ("dataset:licenses/fields/status", "license_status", "dataset:licenses/fields/license_status"),
    ("dataset:licenses/relationships/held_by", "holder", "dataset:licenses/relationships/holder"),
    ("dataset:licenses", "license_records", "dataset:license_records"),
    ("vocabulary:license_status", "lic_status", "vocabulary:lic_status"),
])
def test_published_rename_preserves_certifications_and_decisions(old, new_id, new):
    before = store.certification_status(store.published_model())[old]
    store.add_decision(old, "rejected", "Keep this definition", author="a.patel")
    question = store.create_question(old, "j.doe", "business_owner", "Confirm this definition")
    correction = store.create_correction("m.chen", "question", {"element": old}, None, old,
                                        "wrong_rows_included", "observed", "expected")
    result = rename_element(RenameIn(ref=old, new_id=new_id), DEV)
    assert store.list_decisions(old)
    assert not store.list_decisions(new)
    assert store.get_question(question["id"])["about"] == old
    publish(result["change_set_id"])

    after = store.certification_status(store.published_model())[new]
    assert after == before
    decisions = store.list_decisions(new)
    original = next(d for d in decisions if d["text"] == "Keep this definition")
    assert original["author"] == "a.patel" and not original["element_changed"]
    assert not store.list_decisions(old)
    assert store.get_question(question["id"])["about"] == new
    assert store.get_correction(correction["id"])["element"] == new
    assert store.get_correction(correction["id"])["trace"]["element"] == old  # original answer stays intact
    if old == "dataset:licenses":
        assert store.certification_status(store.published_model())[new + "/fields/status"]["state"] == "certified"
    if old == "vocabulary:license_status":
        assert store.certification_status(store.published_model())["dataset:licenses/fields/status"]["state"] == "certified"


def test_rename_with_semantic_edit_revokes_only_edited_aspect():
    result = rename_element(RenameIn(ref="dataset:licenses/fields/status", new_id="license_status"), DEV)
    cs = result["change_set_id"]
    draft = store.get_model(cs)
    draft.field("licenses", "license_status")["description"] = "A changed business definition"
    store.add_proposal(cs, "dataset", "licenses", after=draft.dataset("licenses"))
    publish(cs)
    status = store.certification_status(store.published_model())["dataset:licenses/fields/license_status"]
    assert status["aspects"]["meaning"] is None
    assert status["aspects"]["implementation"]


def test_rejected_rename_does_not_move_memory():
    old = "dataset:licenses/fields/status"
    store.add_decision(old, "answer", "Active means A", author="a.patel")
    result = rename_element(RenameIn(ref=old, new_id="license_status"), DEV)
    cs = result["change_set_id"]
    for p in result["proposals"]:
        store.decide_proposal(p["id"], "reject", "r.kim", "reviewer")
    ds = store.get_model(cs).dataset("licenses")
    store.add_proposal(cs, "dataset", "licenses", after={**ds, "description": "Another change"})
    publish(cs)
    assert store.list_decisions(old)
    assert not any(d["text"] == "Active means A" for d in
                   store.list_decisions("dataset:licenses/fields/license_status"))
    assert store.certification_status(store.published_model())[old]["state"] == "certified"


def test_already_stale_memory_stays_stale_through_rename():
    old = "dataset:licenses/fields/status"
    store.add_decision(old, "rejected", "Old definition", author="a.patel")
    cs = store.create_change_set("Change mapping", "j.doe")["id"]
    vocab = store.published_model().vocab("license_status")
    vocab["values"].append({"id": "suspended", "label": "Suspended", "literals": ["S"]})
    store.add_proposal(cs, "vocabulary", "license_status", after=vocab)
    publish(cs)
    assert store.certification_status(store.published_model())[old]["state"] == "stale"
    result = rename_element(RenameIn(ref=old, new_id="license_status"), DEV)
    publish(result["change_set_id"])
    assert store.certification_status(store.published_model())["dataset:licenses/fields/license_status"]["state"] == "stale"


def test_chained_dataset_and_field_renames_keep_child_memory():
    old = "dataset:licenses/fields/status"
    store.add_decision(old, "answer", "Keep the status mapping", author="a.patel")
    result = rename_element(RenameIn(ref="dataset:licenses", new_id="license_records"), DEV)
    cs = result["change_set_id"]
    rename_element(RenameIn(cs_id=cs, ref="dataset:license_records/fields/status", new_id="license_status"), DEV)
    publish(cs)
    new = "dataset:license_records/fields/license_status"
    assert refs.body_of(store.published_model(), new)
    assert store.certification_status(store.published_model())[new]["state"] == "certified"
    assert any(d["text"] == "Keep the status mapping" for d in store.list_decisions(new))


def test_unknown_rename_is_rejected():
    with pytest.raises(ValueError, match="Unknown element"):
        rename_element(RenameIn(ref="dataset:licenses/fields/missing", new_id="renamed"), DEV)
