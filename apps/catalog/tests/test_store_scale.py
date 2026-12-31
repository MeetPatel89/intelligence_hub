"""The catalog store reads by index and parses a model once per change (docs/scale.md, D-7 and D-8)."""
import json

import pytest
import sqlalchemy as sa

from ihub_semantic import refs, storage, store
from ihub_semantic.db import catalog_conn, catalog_database, catalog_transaction
from ihub_semantic.storage.tables import elements, proposal_outcomes

# The plans read below are SQLite's. On PostgreSQL and SQL Server the same indexes exist (`storage.tables`).
sqlite_plans = pytest.mark.skipif(storage.settings().kind != "sqlite", reason="reads SQLite query plans")

UNDER = "element = ? OR (element >= ? AND element < ?)"
LOOKUPS = {
    "an element's history": ("SELECT * FROM element_history WHERE kind = ? AND id = ? ORDER BY revision DESC LIMIT 51", 2),
    "a version's elements": ("SELECT kind, id, MAX(version) FROM element_history WHERE version <= ? GROUP BY kind, id", 1),
    "deleted objects": ("SELECT h.kind, h.id FROM element_history h WHERE h.body IS NULL AND h.revision = "
                        "(SELECT MAX(revision) FROM element_history x WHERE x.kind = h.kind AND x.id = h.id)", 0),
    "a change set's proposals": ("SELECT * FROM proposals WHERE change_set_id = ? ORDER BY seq", 1),
    "a change set's newest proposals": ("SELECT * FROM proposals WHERE change_set_id = ? AND kind = ? AND element_id "
                                        "IN (?, ?) ORDER BY seq DESC LIMIT 21", 4),
    "a change set's proposal counts": ("SELECT status, COUNT(*) FROM proposals WHERE change_set_id = ? GROUP BY status", 1),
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
    for odd in ("not a cursor", store._cursor(10 ** 40), store._cursor(-1)):
        with pytest.raises(ValueError, match="cursor"):
            store.page_decisions(cursor=odd)
    assert len(store.page_decisions(limit=10_000)["items"]) <= store.PAGE_MAX


def test_a_change_set_id_that_is_taken_is_drawn_again(monkeypatch):
    class Same:
        hex = "abcdef0123456789" * 2

    monkeypatch.setattr(store.uuid, "uuid4", lambda: Same)
    first, second = (store.create_change_set(f"Set {n}", "j.doe") for n in range(2))
    assert (first["id"], second["id"]) == ("CS-ABCDE", "CS-ABCDEF01")
    assert [store.get_change_set(cs["id"])["title"] for cs in (first, second)] == ["Set 0", "Set 1"]


def test_proposals_about_elements_are_read_newest_within_a_limit_and_the_rest_counted():
    cs, other = (store.create_change_set(name, "j.doe")["id"] for name in ("Labels", "Elsewhere"))
    made = [edit(cs, name, label=f"{name} {n}")["id"] for n, name in enumerate(
        ["licenses", "producers", "licenses", "license_product_lines", "licenses"])]
    edit(other, "licenses", label="Not this set")
    about = store.proposals_about(cs, [("dataset", "licenses"), ("dataset", "licenses"), ("relationship", "licenses")])
    # In the order they were drafted, described as in review, and only this change set's.
    assert [p["id"] for p in about["items"]] == [made[0], made[2], made[4]] and not about["more"]
    assert about["items"][0]["refs"] == ["dataset:licenses"] and about["items"][0]["descriptions"]
    newest = store.proposals_about(cs, [("dataset", "licenses")], limit=2)
    assert [p["id"] for p in newest["items"]] == [made[2], made[4]] and newest["more"]
    assert [p["id"] for p in store.proposals_about(cs, None, limit=3)["items"]] == made[2:]
    assert store.proposals_about(cs, []) == {"items": [], "more": False}
    assert store.proposals_about(cs, [("dataset", "nothing")]) == {"items": [], "more": False}
    store.decide_proposal(made[1], "reject", "r.kim", "reviewer", "No")
    assert store.proposal_counts(cs) == {"total": 5, "by_status": {"pending": 4, "rejected": 1}, "elements": [
        {"ref": "dataset:licenses", "proposals": 3}, {"ref": "dataset:license_product_lines", "proposals": 1},
        {"ref": "dataset:producers", "proposals": 1}]}
    assert store.proposal_counts(cs, elements=1)["elements"] == [{"ref": "dataset:licenses", "proposals": 3}]
    assert store.proposal_counts("CS-NONE") == {"total": 0, "by_status": {}, "elements": []}


def outcomes(*pids):
    with catalog_conn() as c:
        found = {row["proposal_id"]: (row["decision"], row["edited"]) for row in c.all(sa.select(proposal_outcomes))}
    return [found.get(pid) for pid in pids]


def test_accepting_many_proposals_together_decides_what_was_shown_and_the_role_may_accept():
    cs, other = (store.create_change_set(name, "j.doe")["id"] for name in ("Labels", "Elsewhere"))
    first, second, third = (edit(cs, name, label=label)["id"] for name, label in (
        ("licenses", "Licences"), ("producers", "Agents"), ("licenses", "Licences held")))
    producers = store.get_model(cs).dataset("producers")
    owned = store.add_proposal(cs, "dataset", "producers", after={**producers, "description": "What a producer is"},
                               author="j.doe", needs_confirmation_by="business_owner")["id"]
    refused = edit(cs, "license_product_lines", label="Lines")["id"]
    shown = [first, second, third, owned, refused, edit(other, "producers", label="Not this set")["id"], "P-unknown"]
    # Decided and drafted after the page was read: neither is what the person was shown as waiting.
    store.decide_proposal(refused, "reject", "a.patel", "business_owner", "Keep the name")
    later = edit(cs, "license_product_lines", description="Drafted since")["id"]
    assert store.accept_proposals(cs, shown, "j.doe", "developer") == {"accepted": 3, "waiting": {"business_owner": 1}}
    found = {p["id"]: (p["status"], p["decided_by"]) for p in store.list_proposals(cs)}
    assert found == {first: ("accepted", "j.doe"), second: ("accepted", "j.doe"), third: ("accepted", "j.doe"),
                     owned: ("pending", None), refused: ("rejected", "a.patel"), later: ("pending", None)}
    assert store.proposal_counts(other)["by_status"] == {"pending": 1}
    # Recorded as one accepted by itself is: the first label was edited in the draft before it was accepted.
    assert outcomes(first, second, third, owned, later) == [("accept", 1), ("accept", 0), ("accept", 0), None, None]
    assert store.accept_proposals(cs, shown, "r.kim", "reviewer") == {"accepted": 1, "waiting": {}}
    assert store.accept_proposals(cs, shown, "r.kim", "reviewer") == {"accepted": 0, "waiting": {}}
    store.abandon_change_set(cs, "j.doe", "developer")
    with pytest.raises(ValueError, match="open change set"):
        store.accept_proposals(cs, [later], "r.kim", "reviewer")


def test_accepting_many_proposals_takes_a_bounded_number_of_statements():
    cs = store.create_change_set("Many", "j.doe")["id"]
    names = [f"made_{n}" for n in range(900)]
    store.stage(cs, [{"kind": "domain", "id": name, "after": {"name": name, "label": name}} for name in names],
                channel="ui", author="j.doe")
    shown, sent = [p["id"] for p in store.list_proposals(cs)], []

    def count(conn, cursor, statement, parameters, *_):
        sent.append(len(parameters))
    engine = catalog_database().engine
    sa.event.listen(engine, "before_cursor_execute", count)
    try:
        assert store.accept_proposals(cs, shown, "r.kim", "reviewer")["accepted"] == 900
    finally:
        sa.event.remove(engine, "before_cursor_execute", count)
    assert len(sent) <= 30 and max(sent) <= 500, sent
    assert store.proposal_counts(cs)["by_status"] == {"accepted": 900}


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


def test_a_revision_is_a_digest_of_what_a_draft_holds_whatever_else_is_written():
    cs, other = (store.create_change_set(name, "j.doe")["id"] for name in ("Mine", "Someone else's"))
    model, read_at = store.model_at(cs)
    published, published_at = store.model_at(None)
    # The value a browser is given as `draft_revision`. A draft that changes nothing yet holds the published model.
    assert read_at == store.draft_revision(cs) == refs.digest(store.get_model(cs).elements)
    assert published_at == store.draft_revision(None) == refs.digest(store.published_model().elements) == read_at
    assert model.dataset("licenses") == store.get_model(cs).dataset("licenses") and published.version == store.published_version()
    store.add_decision("dataset:licenses", "note", "Reviewed the label", author="j.doe")
    store.create_change_set("A third", "j.doe")
    edit(other, "producers", label="Edited elsewhere")
    # A proposal in another change set is no part of this draft, nor of the published model.
    assert store.draft_revision(cs) == read_at == store.draft_revision(None) != store.draft_revision(other)
    with catalog_transaction():
        assert store.draft_revision(cs) == read_at
        mine = edit(cs, "licenses", label="Edited here")
        assert store.draft_revision(cs) != read_at  # a writer sees its own write
    changed = store.draft_revision(cs)
    assert store.model_at(cs)[1] == changed == refs.digest(store.get_model(cs).elements) != read_at
    # A draft that is made what it was has the revision it had.
    store.decide_proposal(mine["id"], "reject", "r.kim", "reviewer")
    assert store.draft_revision(cs) == read_at
    for proposal in store.list_proposals(other):
        store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    store.publish_change_set(other, "r.kim")
    now_published, now_at = store.model_at(None)
    assert now_published.dataset("producers")["label"] == "Edited elsewhere"
    assert published_at != now_at == refs.digest(store.published_model().elements) == store.draft_revision(cs)


def test_a_revision_is_worked_out_once_for_each_state_of_a_draft(monkeypatch):
    cs = store.create_change_set("Mine", "j.doe")["id"]
    edit(cs, "licenses", label="Edited here")
    digests = []
    digest = refs.digest
    monkeypatch.setattr(refs, "digest", lambda value: digests.append(1) or digest(value))
    first = store.draft_revision(cs)
    assert store.draft_revision(cs) == store.model_at(cs)[1] == first and len(digests) == 1
    edit(cs, "licenses", label="Edited again")
    assert store.draft_revision(cs) != first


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
                                         "stale": sum(p["state"] == "stale" for p in parts),
                                         "unreviewed": 0}
