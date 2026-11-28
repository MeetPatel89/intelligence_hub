from ihub_semantic.diff import apply, diff


def ds(**kw):
    base = {
        "id": "d", "label": "D",
        "fields": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
        "relationships": [{"id": "r", "uses": ["expand"]}],
    }
    base.update(kw)
    return base


def test_keyed_list_changes_are_atomic_and_merge_with_concurrent_edits():
    before = ds()
    mine = ds(relationships=[{"id": "r", "uses": ["expand", "qualify"]}])
    theirs = ds(fields=[{"id": "a", "label": "A renamed"}, {"id": "b", "label": "B"}])
    changes = diff(before, mine)
    assert changes == [{"path": ["relationships", {"id": "r"}, "uses"], "before": ["expand"],
                        "after": ["expand", "qualify"]}]
    merged, conflicts = apply(theirs, changes)
    assert not conflicts
    assert merged["fields"][0]["label"] == "A renamed"
    assert merged["relationships"][0]["uses"] == ["expand", "qualify"]


def test_conflict_detected_when_same_attribute_changed():
    before = ds()
    mine = ds(fields=[{"id": "a", "label": "Mine"}, {"id": "b", "label": "B"}])
    theirs = ds(fields=[{"id": "a", "label": "Theirs"}, {"id": "b", "label": "B"}])
    _, conflicts = apply(theirs, diff(before, mine))
    assert conflicts and conflicts[0]["current"] == "Theirs"


def test_add_remove_and_reorder_items():
    before = ds()
    after = ds(fields=[{"id": "b", "label": "B"}, {"id": "c", "label": "C"}])
    out, conflicts = apply(before, diff(before, after))
    assert not conflicts and out == after
