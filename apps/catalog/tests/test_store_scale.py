"""The catalog store reads by index (docs/scale.md, D-7)."""
import pytest

from ihub_semantic.db import catalog_conn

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
