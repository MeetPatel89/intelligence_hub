"""The catalog store reads by index and parses a model once per change (docs/scale.md, D-7 and D-8)."""
import json
import sqlite3

import pytest

from ihub_semantic import refs, store
from ihub_semantic.config import CATALOG_DB
from ihub_semantic.db import catalog_conn, catalog_transaction

LOOKUPS = {
    "an element's history": ("SELECT * FROM element_history WHERE kind = ? AND id = ? ORDER BY revision DESC", 2),
    "a version's elements": ("SELECT kind, id, MAX(version) FROM element_history WHERE version <= ? GROUP BY kind, id", 1),
    "a change set's proposals": ("SELECT * FROM proposals WHERE change_set_id = ? ORDER BY seq", 1),
    "open change sets": ("SELECT id FROM change_sets WHERE status = ? ORDER BY created_at DESC", 1),
    "open questions": ("SELECT id FROM questions WHERE status = ? ORDER BY created_at DESC", 1),
    "a change set's questions": ("SELECT id FROM questions WHERE change_set_id = ?", 1),
    "a change set's corrections": ("SELECT id FROM corrections WHERE change_set_id = ? AND status != 'resolved'", 1),
    "an element's decisions": ("SELECT * FROM decisions WHERE element = ? OR (element >= ? AND element < ?) "
                               "ORDER BY created_at DESC LIMIT 50", 3),
    "recent decisions": ("SELECT * FROM decisions ORDER BY created_at DESC LIMIT 50", 0),
    "recent corrections": ("SELECT id FROM corrections ORDER BY created_at DESC LIMIT 50", 0),
}


@pytest.mark.parametrize("what", LOOKUPS)
def test_a_lookup_uses_an_index(what):
    sql, binds = LOOKUPS[what]
    with catalog_conn() as c:
        plan = [str(r[-1]) for r in c.execute(f"EXPLAIN QUERY PLAN {sql}", ("x",) * binds)]
    # Reading a whole table grows with it, and so does sorting a whole index; walking an index in order, or
    # sorting the rows one index search found, does not.
    scans = [step for step in plan if step.startswith("SCAN")]
    assert all("INDEX" in step for step in scans), plan
    assert not (scans and any("TEMP B-TREE" in step for step in plan)), plan


def parses(monkeypatch):
    seen, real = [], json.loads
    monkeypatch.setattr(store.json, "loads", lambda *a, **k: seen.append(1) or real(*a, **k))
    return seen


def edit(cs, name, **changes):
    current = store.get_model(cs).dataset(name)
    return store.add_proposal(cs, "dataset", name, after={**current, **changes}, author="j.doe")


def test_a_model_is_parsed_once_until_the_catalog_changes(monkeypatch):
    first = store.published_model()
    seen = parses(monkeypatch)
    again = store.published_model()
    assert not seen and again.elements == first.elements and again.version == first.version
    assert again.dataset("licenses") is not first.dataset("licenses")  # each caller has its own bodies
    again.put("dataset", "licenses", None)
    assert store.published_model().dataset("licenses") == first.dataset("licenses")
    cs = store.create_change_set("Rename", "j.doe")["id"]
    edit(cs, "licenses", label="Licences")
    seen.clear()
    assert store.get_model(cs).dataset("licenses")["label"] == "Licences"
    assert store.get_model(cs).dataset("licenses")["label"] == "Licences" and not seen


def test_a_write_from_another_process_is_seen_at_once():
    before = store.published_model().dataset("licenses")
    body = json.dumps({**before, "label": "Written elsewhere"})
    with sqlite3.connect(CATALOG_DB) as other:  # another connection, as the CLI beside a running server
        other.execute("UPDATE elements SET body = ? WHERE kind = 'dataset' AND id = 'licenses'", (body,))
    assert store.published_model().dataset("licenses")["label"] == "Written elsewhere"


def test_a_rolled_back_transaction_leaves_nothing_cached():
    cs = store.create_change_set("Edit", "j.doe")["id"]
    with pytest.raises(RuntimeError):
        with catalog_transaction():
            edit(cs, "licenses", label="Rolled back")
            assert store.get_model(cs).dataset("licenses")["label"] == "Rolled back"
            raise RuntimeError("stop")
    assert store.get_model(cs).dataset("licenses")["label"] != "Rolled back"
    # The counters now pass through the values the rolled-back transaction saw.
    edit(cs, "licenses", label="Committed")
    assert store.get_model(cs).dataset("licenses")["label"] == "Committed"


def test_a_draft_extended_by_inserts_equals_the_replayed_draft():
    cs = store.create_change_set("Bulk", "j.doe")["id"]
    with catalog_transaction():
        for name in ("licenses", "producers"):
            edit(cs, name, label=name.title() + " (edited)")
            edit(cs, name, description="Edited twice")
        store.add_proposal(cs, "dataset", "license_product_lines", after=None, author="j.doe")
    extended = store.get_model(cs)
    store._models.clear()
    replayed = store.get_model(cs)
    assert extended.elements == replayed.elements and extended.dataset("license_product_lines") is None
    assert refs.digest(extended.elements) == refs.digest(replayed.elements)  # what Studio approvals compare
    assert replayed.dataset("producers")["description"] == "Edited twice"


def test_a_caller_may_change_its_model_without_reaching_anyone_else():
    model = store.published_model()
    model.dataset("licenses")["label"] = "Changed in place"
    model.dataset("licenses")["fields"].clear()
    assert store.published_model().dataset("licenses")["label"] != "Changed in place"
    cs = store.create_change_set("Edit in place", "j.doe")["id"]
    body = store.get_model(cs).dataset("licenses")
    body["label"] = "Edited the body it was given"  # the idiom of every caller written before models were kept
    assert store.add_proposal(cs, "dataset", "licenses", after=body, author="j.doe")["changes"]
    draft = store.get_model(cs)
    draft.dataset("licenses")["label"] = "Changed again"
    assert store.get_model(cs).dataset("licenses")["label"] == "Edited the body it was given"
    with catalog_transaction():
        inside = store.get_model(cs).dataset("producers")
        inside["label"] = "Edited in a transaction"
        assert store.add_proposal(cs, "dataset", "producers", after=inside, author="j.doe")["changes"]
    assert store.get_model(cs).dataset("producers")["label"] == "Edited in a transaction"


def test_a_conflict_report_does_not_share_the_kept_draft():
    cs = store.create_change_set("Conflict", "j.doe")["id"]
    base = store.get_model(cs).dataset("licenses")
    edit(cs, "licenses", label="First")
    with pytest.raises(store.ConflictError) as raised:
        store.add_proposal(cs, "dataset", "licenses", after={**base, "label": "Second"}, base=base, use_base=True,
                           author="a.lee")
    for conflict in raised.value.conflicts:
        conflict["current"] = "overwritten by the caller"
    assert store.get_model(cs).dataset("licenses")["label"] == "First"


def test_certified_parts_are_counted_per_dataset():
    model = store.published_model()
    status = store.certification_status(model)
    for ds in model.datasets():
        base = model.ref(ds["name"])
        parts = [status[r] for r in status if r.startswith(base + "/")]
        assert status[base]["parts"] == {"total": len(parts),
                                         "certified": sum(p["state"] == "certified" for p in parts),
                                         "stale": sum(p["state"] == "stale" for p in parts)}
