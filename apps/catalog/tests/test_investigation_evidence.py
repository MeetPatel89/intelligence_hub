"""What a run is given of the catalog and what the app says is open about it (`ihub_semantic.investigation`)."""
import json

import pytest

from catalog_api import checking
from ihub_semantic import checks, seed, sources, store
from ihub_semantic.investigation import evidence, gaps
from ihub_semantic.model import Model

METRIC, DATASET, STATUS = "metric:active_licenses", "dataset:licenses", "dataset:licenses/fields/status"


@pytest.fixture(scope="module", autouse=True)
def fresh_catalog():
    """One catalog for the module: a test that publishes seeds it again."""
    seed.reset()


@pytest.fixture
def seeded():
    seed.reset()
    yield
    seed.reset()


@pytest.fixture
def model() -> Model:
    return store.published_model()


def told(item) -> dict:
    return json.loads(item.text)


def wide(fields: int, **changes) -> Model:
    """The seeded model with a dataset of many fields, each with a value mapping of its own."""
    found = store.published_model()
    field = found.field("licenses", "state")
    body = {**found.dataset("licenses"), "name": "wide", "label": "Wide", "primary_key": [f"f{fields - 1}"],
            "fields": [{**field, "name": f"f{n}", "label": f"Field {n}", "value_mapping": f"m{n}"} for n in range(fields)], **changes}
    found.put("dataset", "wide", body)
    for n in range(fields):
        found.put("value_mapping", f"m{n}", {**found.value_mapping("us_states"), "name": f"m{n}", "label": f"Mapping {n}"})
    return found


# ---------------------------------------------------------------- what is given

def test_a_metric_brings_what_it_measures_and_what_its_fields_mean(model):
    items, waiting = evidence.supplied(model, METRIC, 60_000)
    assert [item.id for item in items] == [METRIC, DATASET, "value_mapping:license_status"] and not waiting
    metric, dataset, mapping = items
    assert told(metric)["expression"] == {"sql": "COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A')"}
    # Of its dataset, the key and the fields it uses are told in full and the others by name.
    assert [field["name"] for field in told(dataset)["fields"]] == ["license_id", "status"]
    assert "holder_key" in told(dataset)["other_fields"] and dataset.partly == "2 of 7 fields in full"
    # Naming a field is not telling what it means, so it is no evidence for a statement about it.
    assert dataset.covers == (DATASET, f"{DATASET}/fields/license_id", STATUS)
    assert [value["value"] for value in told(mapping)["values"]] == ["A", "P", "I", "T"]
    assert (metric.state, mapping.state) == ("uncertified", "certified") and told(mapping)["review"] == "certified"


def test_the_fields_a_dataset_is_filtered_by_belong_to_what_a_metric_counts(model):
    body = model.dataset("licenses")
    model.put("dataset", "licenses", {**body, "filter": {"sql": "TERMINATION_DATE IS NULL", "dialects": []}})
    _, dataset, *_ = evidence.supplied(model, METRIC, 60_000)[0]
    assert [field["name"] for field in told(dataset)["fields"]] == ["license_id", "status", "termination_date"]
    assert told(dataset)["filter"] == {"sql": "TERMINATION_DATE IS NULL"}


def test_a_dataset_brings_its_fields_values_and_relationships(model):
    items, waiting = evidence.supplied(model, DATASET, 60_000)
    assert [item.id for item in items] == [DATASET, "value_mapping:us_states", "value_mapping:license_status",
                                           "relationship:covers_product_line", "relationship:licenses_held_by"] and not waiting
    assert len(items[0].covers) == 8 and not items[0].partly
    links, total = evidence.linked(model, items, waiting)
    assert [link.id for link in links] == ["dataset:license_product_lines", "dataset:producers"] and total == 2


def test_who_owns_or_approved_a_definition_is_not_told(model):
    model.put("verified_query", "by_state", {"name": "by_state", "domain": "producer_licensing", "question": "Licenses by state?",
                                             "owner": "somebody", "verified_by": "somebody", "sql": "SELECT 1", "status": "verified"})
    text = evidence.definition(model, "verified_query:by_state", 6_000).text
    assert "somebody" not in text and "SELECT 1" in text and evidence.label(model, "verified_query:by_state") == "Licenses by state?"


@pytest.mark.parametrize("room", [600, 1_500, 6_000, 40_000])
def test_a_long_definition_is_told_in_whole_parts_within_its_room(room):
    model = wide(300)
    item = evidence.definition(model, "dataset:wide", room)
    found = told(item)
    assert len(item.text) <= room + 60
    named = [field["name"] for field in found["fields"]]
    assert len(named) + len(found.get("other_fields", [])) + found.get("more_fields", 0) == 300
    assert item.covers == ("dataset:wide", *(f"dataset:wide/fields/{name}" for name in named))
    # The key comes first, and what is told of a field is all of it.
    assert not named or "f299" in named
    assert all(field["description"] and field["expression"] for field in found["fields"])


def test_a_long_list_of_values_and_a_long_text_are_cut_and_say_so(model):
    model.put("value_mapping", "codes", {"name": "codes", "domain": "producer_licensing", "label": "Codes", "description": "x" * 50_000,
                                         "values": [{"value": f"C{n}", "label": f"Code {n}"} for n in range(9_000)]})
    item = evidence.definition(model, "value_mapping:codes", 6_000)
    found = told(item)
    assert len(item.text) <= 6_060 and found["description"].endswith("(cut to fit)")
    assert len(found["values"]) + len(found["other_values"]) + found["more_values"] == 9_000 and "of 9000 values in full" in item.partly


def test_what_does_not_fit_is_left_to_be_read():
    model = wide(60)
    items, waiting = evidence.supplied(model, "dataset:wide", 60_000)
    assert len(items) == evidence.SUPPLIED and len(items) + len(waiting) == 61
    links, total = evidence.linked(model, items, waiting)
    assert len(links) == evidence.LINKED and total == len(waiting) and links[0].id == waiting[0]


def test_only_published_definitions_can_be_read(model):
    for ref in (METRIC, DATASET, STATUS, "relationship:licenses_held_by", "value_mapping:license_status"):
        assert evidence.published(model, ref), ref
    for ref in ("dataset:nobody", "dataset:", "", "licenses", "domain:producer_licensing", "test:ex_pa_licenses", f"{DATASET}/fields/none",
                f"{DATASET}/other/status", f"{STATUS}/more", f"{DATASET}/", "technical:PRODUCER_LICENSES", "lineage:dataset:licenses",
                "Dataset:licenses", "../dataset:licenses"):
        assert not evidence.published(model, ref), ref


def test_lineage_lists_both_ways_and_is_an_item_of_its_own(model):
    item = evidence.lineage(model, DATASET, 6_000)
    found = told(item)
    assert item.id == "lineage:dataset:licenses" and item.covers == (item.id,) and found["source"] == "PRODUCER_LICENSES"
    assert {"id": "relationship:licenses_held_by", "label": "License held by producer"} in found["rests_on"]
    assert found["used_by"] == [{"id": METRIC, "label": "Active licenses"}]  # and none of the catalog's own tests
    assert [one["id"] for one in told(evidence.lineage(model, STATUS, 6_000))["rests_on"]] == [DATASET, "value_mapping:license_status"]
    assert told(evidence.lineage(model, METRIC, 6_000))["rests_on"][0]["id"] == DATASET
    crowded = evidence.lineage(wide(400), "dataset:wide", 2_000)
    assert 1_900 < len(crowded.text) <= 2_000 and len(told(crowded)["rests_on"]) + told(crowded)["more_rests_on"] == 400
    # A list that is long leaves half of the room to the other.
    for n in range(100):
        model.put("metric", f"count_{n}", {**model.get("metric", "active_licenses"), "name": f"count_{n}", "label": f"Count {n}"})
        model.put("relationship", f"held_{n}", {**model.relationship("licenses_held_by"), "name": f"held_{n}", "label": f"Held {n}"})
    both = evidence.lineage(model, DATASET, 2_000)
    assert len(both.text) <= 2_000 and len(told(both)["rests_on"]) > 10 and len(told(both)["used_by"]) > 10


# ---------------------------------------------------------------- what is open

def open_about(model, ref=METRIC) -> list[tuple[str, str, str]]:
    return [(gap.kind, gap.about, gap.text) for gap in gaps.found(model, evidence.supplied(model, ref, 60_000)[0])]


def test_a_code_nobody_explained_is_open_once_the_data_was_checked(seeded, model):
    assert open_about(model) == [("unchecked", DATASET, "The data of “Licenses” has not been checked, so what it holds that nobody "
                                                        "explained would not show here.")]
    checking.run(model, ref=DATASET)
    assert open_about(model) == [("codes", STATUS, "Code S appears in the data, and “License status” does not explain it.")]
    gap, = gaps.found(model, evidence.supplied(model, METRIC, 60_000)[0])
    assert (gap.label, gap.role) == ("Licenses › Status", "business_owner") and gap.seen_at
    assert "S" not in gap.plain.split() and gap.plain.startswith("A code appears in the data")


def test_several_codes_are_named_up_to_a_few(monkeypatch, model):
    def results(codes):
        issue = checks.issue("warning", STATUS, "In words.", "values", codes=codes)
        return lambda plan: ({DATASET: {"issues": [issue], "checked_at": "2026-12-31T00:00:00Z"}}, [])

    def text(codes):
        monkeypatch.setattr(checks, "cached", results(codes))
        return open_about(model)[0][2]
    assert text(["S", "X"]) == "Codes S and X appear in the data, and “License status” does not explain them."
    assert text(list("ABCDEFG")).startswith("Codes A, B, C, D, E and 2 more appear")
    assert len(text(["x" * 500])) < 160
    # Results kept by an earlier version hold the sentence alone.
    issue = {"level": "warning", "element": STATUS, "message": "In words.", "check": "values"}
    monkeypatch.setattr(checks, "cached", lambda plan: ({DATASET: {"issues": [issue], "checked_at": "2026-12-31T00:00:00Z"}}, []))
    assert open_about(model)[0][2] == "In words."


def test_only_what_the_run_is_given_is_open(monkeypatch, model):
    # Another field of the dataset holds an unexplained code. This metric does not use it.
    issue = checks.issue("warning", f"{DATASET}/fields/state", "Elsewhere.", "values", codes=["ZZ"])
    monkeypatch.setattr(checks, "cached", lambda plan: ({DATASET: {"issues": [issue], "checked_at": "2026-12-31T00:00:00Z"}}, []))
    assert open_about(model) == []
    assert [about for _, about, _ in open_about(model, DATASET)] == [f"{DATASET}/fields/state"]


def test_a_dataset_without_a_key_or_a_meaning_for_its_rows_is_open(model):
    model.put("dataset", "licenses", {**model.dataset("licenses"), "primary_key": [], "row_meaning": " "})
    found = {kind: text for kind, _, text in open_about(model)}
    assert found["row_meaning"] == "Nobody has written what one row of “Licenses” is."
    assert found["key"].startswith("“Licenses” has no primary key")


def test_a_failed_check_is_open(monkeypatch, model):
    issue = checks.issue("error", DATASET, "Primary key (license_id) is not unique: 3 duplicated key(s)", "identity")
    monkeypatch.setattr(checks, "cached", lambda plan: ({DATASET: {"issues": [issue], "checked_at": "2026-12-31T00:00:00Z"}}, []))
    assert open_about(model) == [("check", DATASET, issue["message"])]


def test_the_words_of_a_database_error_stay_out_of_a_gap(monkeypatch, model):
    # They can quote a row, and they go to the chat model.
    issue = checks.issue("error", DATASET, "Data check failed: Conversion failed when converting the varchar value 'A2345678'", "data")
    monkeypatch.setattr(checks, "cached", lambda plan: ({DATASET: {"issues": [issue], "checked_at": "2026-12-31T00:00:00Z"}}, []))
    assert open_about(model) == [("unchecked", DATASET, "The data of “Licenses” could not be checked, so what it holds that nobody "
                                                        "explained would not show here.")]


def test_what_nobody_reviewed_is_open(seeded):
    body = {**store.published_model().dataset("licenses"), "name": "copied", "label": "Copied"}
    cs = store.create_change_set("Import", "j.doe")["id"]
    store.stage(cs, [{"kind": "dataset", "id": "copied", "after": body}], channel="dictionary", author="j.doe", accepted_by="j.doe")
    marks = ["dataset:copied", *(f"dataset:copied/fields/{field['name']}" for field in body["fields"])]
    store.publish_change_set(cs, "j.doe", marks={ref: {"origin": "dictionary"} for ref in marks})

    def text() -> str:
        return next(text for kind, _, text in open_about(store.published_model(), "dataset:copied") if kind == "unreviewed")
    assert text() == "Nobody has reviewed “Copied” and its fields License ID, License number, License state, Status, Termination date and 2 more."
    store.mark_reviewed(["dataset:copied"], "r.kim")
    assert text().startswith("Nobody has reviewed the fields License ID, License number,") and text().endswith("of “Copied”.")
    store.mark_reviewed(marks[1:-1], "r.kim")
    assert text() == "Nobody has reviewed the field Holder producer type of “Copied”."
    store.mark_reviewed(marks, "r.kim")
    assert not [kind for kind, _, _ in open_about(store.published_model(), "dataset:copied") if kind == "unreviewed"]


def test_looking_for_what_is_open_asks_nothing_of_the_source(monkeypatch, model):
    def asked(*args, **kwargs):
        raise AssertionError("The source was asked")
    monkeypatch.setattr(sources.SqlSource, "_ensure_current", asked)
    monkeypatch.setattr(sources.SQLiteSource, "make_engine", asked)
    monkeypatch.setattr(checks, "run_source_query", asked)
    assert open_about(model) and open_about(model, DATASET)
    with pytest.raises(AssertionError, match="The source was asked"):
        checks.plan(model, {DATASET})  # as a page plans them: brought up to date first


def test_a_source_that_cannot_be_read_leaves_the_data_unchecked(monkeypatch, model):
    def gone():
        raise ValueError("No source is set up")
    monkeypatch.setattr(checks, "active_source", gone)
    assert [kind for kind, _, _ in open_about(model)] == ["unchecked"]
