"""A lookup field reads a field of a related dataset: what it may follow, what it depends on, and how a rename,
a removal and a certification see that."""
import pytest
from pydantic import ValidationError

from ihub_semantic import lookups, refs, removal, rename
from ihub_semantic.deps import dependencies, dependents
from ihub_semantic.describe import describe_change
from ihub_semantic.diff import diff
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.validation import validate_structure


def column(name, source, **extra):
    return {"name": name, "label": name.replace("_", " ").capitalize(), "expression": {"sql": source},
            "datatype": "String", **extra}


def lookup(name, via, field, **extra):
    return {"name": name, "label": name.replace("_", " ").capitalize(), "lookup": {"via": via, "field": field},
            "datatype": "String", **extra}


def dataset(name, source, key, fields):
    return normalize("dataset", {"name": name, "domain": "d", "label": name.capitalize(), "source": source,
                                 "row_meaning": f"One {name} row", "primary_key": key, "fields": fields})


def relationship(name, frm, to, pairs, cardinality="many_to_one"):
    return normalize("relationship", {"name": name, "domain": "d", "label": name.replace("_", " "), "from": frm, "to": to,
                                      "from_columns": [a for a, _ in pairs], "to_columns": [b for _, b in pairs],
                                      "cardinality": cardinality})


def catalog(**changed) -> Model:
    """LOAs belong to a licence, a licence to a producer; a codebook is matched on a code and two lookups."""
    elements = {
        "domain": {"d": normalize("domain", {"name": "d", "label": "D"})},
        "dataset": {
            "loas": dataset("loas", "LOA", ["loa_id"], [
                column("loa_id", "LOA_ID"), column("license_id", "LIC_ID"), column("code", "CODE"),
                lookup("license_state", ["loa_license"], "state"),
                lookup("producer_type", ["loa_license", "license_producer"], "producer_type")]),
            "licenses": dataset("licenses", "LICENSES", ["license_id"], [
                column("license_id", "LIC_ID"), column("state", "STATE"), column("holder", "HOLDER")]),
            "producers": dataset("producers", "PRODUCERS", ["holder"], [
                column("holder", "HOLDER"),
                {"name": "producer_type", "label": "Producer type", "datatype": "String",
                 "expression": {"sql": "CASE WHEN IND = '1001' THEN 'Individual' WHEN IND = '1002' THEN 'Agency' END"}}]),
            "codes": dataset("codes", "CODES", [], [column("code", "CODE"), column("state", "STATE"),
                                                   column("producer_type", "PTYPE"), column("line", "LINE")]),
        },
        "relationship": {
            "loa_license": relationship("loa_license", "loas", "licenses", [("license_id", "license_id")]),
            "license_producer": relationship("license_producer", "licenses", "producers", [("holder", "holder")]),
            "loa_codes": relationship("loa_codes", "loas", "codes", [("code", "code"), ("license_state", "state"),
                                                                     ("producer_type", "producer_type")], "many_to_many"),
        },
    }
    for ref, body in changed.items():
        kind, name = ref.split("__")
        elements[kind][name] = body
    return Model(elements, 1)


def issues(model, level="error"):
    return [(i["element"], i["message"]) for i in validate_structure(model, physical=False) if i["level"] == level]


def test_a_field_holds_an_expression_or_a_lookup_and_is_stored_with_only_that_one():
    loas = catalog().dataset("loas")
    by_name = {f["name"]: f for f in loas["fields"]}
    assert "lookup" not in by_name["code"] and by_name["code"]["expression"] == {"sql": "CODE", "dialects": []}
    assert "expression" not in by_name["license_state"]
    assert by_name["license_state"]["lookup"] == {"via": ["loa_license"], "field": "state"}
    for field in ({"name": "x", "label": "X"},
                  {"name": "x", "label": "X", "expression": {"sql": "X"}, "lookup": {"via": ["r"], "field": "y"}},
                  {"name": "x", "label": "X", "lookup": {"via": [], "field": "y"}},
                  {"name": "x", "label": "X", "lookup": {"via": ["a", "b", "c", "d"], "field": "y"}}):
        with pytest.raises(ValidationError):
            dataset("t", "T", [], [field])


def test_a_lookup_follows_relationships_that_keep_one_row_and_reads_the_field_at_their_end():
    model = catalog()
    path = lookups.steps(model, "loas", {"via": ["loa_license", "license_producer"], "field": "producer_type"})
    assert [(s.base, s.other, s.pairs) for s in path] == [
        ("loas", "licenses", [("license_id", "license_id")]), ("licenses", "producers", [("holder", "holder")])]
    parent, read = lookups.target(model, "loas", model.field("loas", "producer_type")["lookup"])
    assert (parent["name"], read["name"]) == ("producers", "producer_type")
    assert lookups.origin(model, "loas", "license_state") == ("LICENSES", "STATE")
    assert lookups.origin(model, "loas", "producer_type") is None  # calculated where it is read
    assert issues(model) == []


@pytest.mark.parametrize("via, field, said", [
    (["nowhere"], "state", "Unknown relationship 'nowhere'"),
    (["license_producer"], "holder", "does not start at Loas"),
    (["loa_codes"], "line", "can match several Codes rows for one Loas row"),
    (["loa_license"], "missing", "Field 'missing' is not in Licenses"),
])
def test_a_lookup_that_cannot_be_followed_is_an_error_that_says_why(via, field, said):
    loas = catalog().dataset("loas")
    broken = dataset("loas", "LOA", ["loa_id"], [*loas["fields"], lookup("extra", via, field)])
    found = issues(catalog(dataset__loas=broken))
    assert len(found) == 1 and found[0][0] == "dataset:loas/fields/extra" and said in found[0][1]


def test_a_relationship_followed_from_its_one_side_is_refused():
    licenses = catalog().dataset("licenses")
    back = dataset("licenses", "LICENSES", ["license_id"], [*licenses["fields"], lookup("a_code", ["loa_license"], "code")])
    assert "many-to-one from Licenses" in issues(catalog(dataset__licenses=back))[0][1]


def test_a_lookup_cannot_depend_on_itself():
    # The codebook match uses the lookup, so a lookup that follows the codebook match to read its own key is a loop.
    model = catalog(relationship__loa_codes=relationship(
        "loa_codes", "loas", "codes", [("code", "code"), ("license_state", "state")]))
    loas = model.dataset("loas")
    fields = [f if f["name"] != "license_state" else lookup("license_state", ["loa_codes"], "state") for f in loas["fields"]]
    found = issues(catalog(relationship__loa_codes=model.relationship("loa_codes"),
                           dataset__loas=dataset("loas", "LOA", ["loa_id"], fields)))
    assert any(ref == "dataset:loas/fields/license_state" and "depends on itself" in said for ref, said in found)


def test_a_data_type_that_differs_from_the_field_read_is_a_warning():
    loas = catalog().dataset("loas")
    fields = [{**f, "datatype": "Integer"} if f["name"] == "license_state" else f for f in loas["fields"]]
    model = catalog(dataset__loas=dataset("loas", "LOA", ["loa_id"], fields))
    assert issues(model) == []
    assert [said for ref, said in issues(model, "warning") if ref.endswith("/license_state")] == [
        "Data type Integer differs from Licenses › State, which it reads (String)"]


def test_a_dataset_depends_on_the_relationships_its_lookups_follow_and_the_fields_they_read():
    model = catalog()
    needs = dependencies(model, "dataset", model.dataset("loas"))
    assert {"relationship:loa_license", "relationship:license_producer", "dataset:licenses/fields/state",
            "dataset:producers/fields/producer_type"} <= set(needs)
    assert "dataset:loas" in dependents(model, "relationship:license_producer")
    assert "dataset:loas" in removal.plan(model, "relationship", "license_producer")["used_by"]
    assert "dataset:loas" in removal.plan(model, "dataset", "producers")["used_by"]


def test_a_certified_lookup_goes_stale_when_its_path_or_the_field_it_reads_changes():
    model, ref = catalog(), "dataset:loas/fields/producer_type"
    certified = refs.deps(model, ref, "implementation")
    assert refs.stale_reasons(certified, refs.deps(catalog(), ref, "implementation")) == []
    looser = catalog(relationship__license_producer=relationship(
        "license_producer", "licenses", "producers", [("holder", "holder")], "many_to_many"))
    assert refs.stale_reasons(certified, refs.deps(looser, ref, "implementation")) == ["Relationship “license producer”"]
    producers = model.dataset("producers")
    recalculated = [{**f, "expression": {"sql": "IND"}} if f["name"] == "producer_type" else f for f in producers["fields"]]
    changed = catalog(dataset__producers=dataset("producers", "PRODUCERS", ["holder"], recalculated))
    assert refs.stale_reasons(certified, refs.deps(changed, ref, "implementation")) == ["Field Producers › Producer type"]
    # A field that reads a column keeps the fingerprint it had before lookups existed.
    assert list(refs.deps(model, "dataset:loas/fields/code", "implementation")) == ["Source of Loas"]


def test_renaming_a_relationship_or_a_field_updates_the_lookups_that_use_it():
    model = catalog()
    assert "lookup field Loas › License state" in rename.references(model, "relationship:loa_license")
    assert "lookup field Loas › License state" in rename.references(model, "dataset:licenses/fields/state")
    renamed = rename.rewrite(model, "relationship:loa_license", "loa_of_license")
    assert renamed.field("loas", "license_state")["lookup"]["via"] == ["loa_of_license"]
    assert renamed.field("loas", "producer_type")["lookup"]["via"] == ["loa_of_license", "license_producer"]
    renamed = rename.rewrite(model, "dataset:licenses/fields/state", "jurisdiction")
    assert renamed.field("loas", "license_state")["lookup"]["field"] == "jurisdiction"
    assert renamed.field("codes", "state")  # a field of the same name elsewhere is left alone
    assert issues(renamed) == []
    # Two lookups are told apart when a draft drops one field and adds another.
    assert rename._sig("field", model.field("loas", "license_state")) != rename._sig("field", model.field("loas", "producer_type"))


def test_a_lookup_is_made_once_and_named_after_what_it_reads():
    model = catalog()
    loas = model.dataset("loas")
    assert lookups.make(model, loas, ["loa_license"], "state") == ("license_state", None)
    name, added = lookups.make(model, loas, ["loa_license"], "holder")
    assert name == "licenses_holder" and added == {
        "name": "licenses_holder", "label": "Licenses › Holder", "datatype": "String",
        "description": "Holder of the Licenses row this row belongs to.", "lookup": {"via": ["loa_license"], "field": "holder"}}
    assert [[s.relationship["name"] for s in path] for path in lookups.reachable(model, "loas")] == [
        ["loa_license"], ["loa_license", "license_producer"]]
    assert lookups.reachable(model, "producers") == []


def test_a_change_to_a_lookup_is_described_in_words():
    before = catalog().dataset("loas")
    name, added = lookups.make(catalog(), before, ["loa_license"], "holder")
    after = {**before, "fields": [*before["fields"], added]}
    said = [describe_change("dataset", before, after, change) for change in diff(before, normalize("dataset", after))]
    assert said == ['Dataset "Loas": add field "Licenses › Holder" (looked up: holder via loa_license)']
