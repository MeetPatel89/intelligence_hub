"""The catalog store reads by index and parses a model once per change (docs/scale.md, D-7 and D-8)."""
import json

import pytest

from ihub_semantic import refs, storage, store
from ihub_semantic.db import catalog_conn, catalog_database, catalog_transaction
from ihub_semantic.storage.tables import elements

# The plans read below are SQLite's. On PostgreSQL and SQL Server the same indexes exist (`storage.tables`).
sqlite_plans = pytest.mark.skipif(storage.settings().kind != "sqlite", reason="reads SQLite query plans")

UNDER = "element = ? OR (element >= ? AND element < ?)"
LOOKUPS = {
    "an element's history": ("SELECT * FROM element_history WHERE kind = ? AND id = ? ORDER BY revision DESC LIMIT 51", 2),
    "a version's elements": ("SELECT kind, id, MAX(version) FROM element_history WHERE version <= ? GROUP BY kind, id", 1),
    "deleted objects": ("SELECT h.kind, h.id FROM element_history h WHERE h.body IS NULL AND h.revision = "
                        "(SELECT MAX(revision) FROM element_history x WHERE x.kind = h.kind AND x.id = h.id)", 0),
    "a change set's proposals": ("SELECT * FROM proposals WHERE change_set_id = ? ORDER BY seq", 1),
    "open change sets": ("SELECT * FROM change_sets WHERE status IN (?) AND rowid < ? ORDER BY rowid DESC LIMIT 51", 2),
    "open questions": ("SELECT * FROM questions WHERE status = ? AND rowid < ? ORDER BY rowid DESC LIMIT 51", 2),
    "a change set's questions": ("SELECT id FROM questions WHERE change_set_id = ?", 1),
    "an element's questions": (f"SELECT * FROM questions WHERE {UNDER.replace('element', 'about')}", 3),
    "open corrections": ("SELECT * FROM corrections WHERE status = ? ORDER BY rowid DESC LIMIT 51", 1),
    "a reporter's corrections": ("SELECT * FROM corrections WHERE reported_by = ? ORDER BY rowid DESC LIMIT 51", 1),
    "a change set's corrections": ("SELECT id FROM corrections WHERE change_set_id = ? AND status != 'resolved'", 1),
    "an element's decisions": (f"SELECT * FROM decisions WHERE {UNDER}", 3),
}
# Lists with no filter walk their table from its newest row and stop at the page.
NEWEST_FIRST = {
    "recent change sets": "SELECT * FROM change_sets WHERE rowid < ? ORDER BY rowid DESC LIMIT 51",
    "recent questions": "SELECT * FROM questions WHERE rowid < ? ORDER BY rowid DESC LIMIT 51",
    "recent corrections": "SELECT * FROM corrections WHERE rowid < ? ORDER BY rowid DESC LIMIT 51",
    "recent decisions": "SELECT * FROM decisions WHERE rowid < ? ORDER BY rowid DESC LIMIT 51",
    "recent versions": "SELECT * FROM versions WHERE version < ? ORDER BY version DESC LIMIT 51",
}


def plan_of(sql, binds):
    with catalog_conn() as c:
        return [str(r[-1]) for r in c.execute(f"EXPLAIN QUERY PLAN {sql}", ("x",) * binds)]


@sqlite_plans
@pytest.mark.parametrize("what", LOOKUPS)
def test_a_lookup_uses_an_index(what):
    plan = plan_of(*LOOKUPS[what])
    # Reading a whole table grows with it, and so does sorting a whole index; walking an index in order, or
    # sorting the rows one index search found, does not.
    scans = [step for step in plan if step.startswith("SCAN")]
    assert all("INDEX" in step for step in scans), plan
    assert not (scans and any("TEMP B-TREE" in step for step in plan)), plan


@sqlite_plans
@pytest.mark.parametrize("what", NEWEST_FIRST)
def test_an_unfiltered_page_reads_only_its_rows(what):
    plan = plan_of(NEWEST_FIRST[what], 1)
    assert len(plan) == 1 and plan[0].startswith("SEARCH") and "TEMP B-TREE" not in plan[0], plan


def test_pages_follow_one_another_without_gaps_or_repeats():
    seeded = store.page_decisions("dataset:licenses")["total"]
    for n in range(7):
        store.add_decision("dataset:licenses" if n % 2 else "dataset:licenses/fields/status", "note", f"decision {n}")
    store.add_decision("dataset:licenses_archive", "note", "another dataset whose name starts the same")
    first = store.page_decisions("dataset:licenses", limit=3)
    assert [d["text"] for d in first["items"]] == ["decision 6", "decision 5", "decision 4"] and first["total"] == seeded + 7
    store.add_decision("dataset:licenses", "note", "added while paging")  # does not shift the pages after
    second = store.page_decisions("dataset:licenses", limit=3, cursor=first["next"])
    third = store.page_decisions("dataset:licenses", limit=3, cursor=second["next"])
    assert [d["text"] for d in second["items"] + third["items"]][:4] == [f"decision {n}" for n in (3, 2, 1, 0)]
    assert bool(third["next"]) == bool(seeded) and second["total"] == seeded + 8
    assert store.decided("dataset:licenses", "note", None) is False
    with pytest.raises(ValueError, match="cursor"):
        store.page_decisions(cursor="not a cursor")
    assert len(store.page_decisions(limit=10_000)["items"]) <= store.PAGE_MAX


def test_a_change_set_id_that_is_taken_is_drawn_again(monkeypatch):
    class Same:
        hex = "abcdef0123456789" * 2

    monkeypatch.setattr(store.uuid, "uuid4", lambda: Same)
    first, second = (store.create_change_set(f"Set {n}", "j.doe") for n in range(2))
    assert (first["id"], second["id"]) == ("CS-ABCDE", "CS-ABCDEF01")
    assert [store.get_change_set(cs["id"])["title"] for cs in (first, second)] == ["Set 0", "Set 1"]


def test_change_set_pages_filter_by_status_and_count_proposals():
    ids = [store.create_change_set(f"Set {n}", "j.doe")["id"] for n in range(5)]
    edit(ids[0], "licenses", label="Licences")
    store.abandon_change_set(ids[4], "j.doe", "developer")
    page = store.page_change_sets("open", limit=2)
    assert [c["id"] for c in page["items"]] == ids[3:1:-1] and page["total"] == 4 and page["next"]
    rest = store.page_change_sets("open", limit=2, cursor=page["next"])
    assert [c["id"] for c in rest["items"]] == ids[1::-1] and rest["items"][1]["counts"] == {"pending": 1}
    assert [c["id"] for c in store.page_change_sets(("abandoned", "cancelled"))["items"]] == [ids[4]]
    assert ids[4] not in [c["id"] for c in store.page_change_sets(exclude=("abandoned",))["items"]]


def test_listed_corrections_carry_the_steps_but_not_the_recorded_answer():
    trace = {"steps": [{"text": "Read licenses", "element": "dataset:licenses", "sql": "SELECT 1"}] * 60,
             "rows": [[n] for n in range(5000)], "row_count": 5000, "model_version": 1}
    made = [store.create_correction("a.patel" if n % 2 else "j.doe", f"Question {n}", trace, 0, "dataset:licenses",
                                    "wrong_result", "saw", "expected") for n in range(4)]
    assert len({c["id"] for c in made}) == 4 and len(made[0]["id"]) > len("ISSUE-1234")
    store.update_correction(made[0]["id"], status="resolved")
    listed = store.page_corrections(open=True)
    assert [c["id"] for c in listed["items"]] == [c["id"] for c in made[:0:-1]] and listed["total"] == 3
    shown = listed["items"][0]["trace"]
    assert set(shown) == {"steps", "row_count", "model_version", "run_id"} and len(shown["steps"]) == store.LISTED_STEPS
    assert set(shown["steps"][0]) == {"text", "element"}
    assert store.get_correction(made[1]["id"])["trace"]["rows"][-1] == [4999]
    mine = store.page_corrections(status="resolved", reported_by="j.doe", acknowledged=False)
    assert [c["id"] for c in mine["items"]] == [made[0]["id"]]
    assert store.page_corrections(open=False)["total"] == 1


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
    # Written past the store module, as the CLI or another server beside this one writes.
    with catalog_database().connect() as other:
        other.execute(elements.update().where(elements.c.kind == "dataset", elements.c.id == "licenses").values(body=body))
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
