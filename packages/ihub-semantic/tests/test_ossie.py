"""Strict Apache Ossie export and import, checked against the vendored schema and examples (tests/ossie)."""

import json
from pathlib import Path

import pytest

from ihub_semantic import files, ossie
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.seed import seed_elements
from ihub_semantic.yaml_io import ParseIssue

HERE = Path(__file__).parent / "ossie"
SCHEMA = json.loads((HERE / "ossie-schema.json").read_text())


def seeded() -> Model:
    model = Model(version=1)
    for kind, body in seed_elements():
        body = normalize(kind, body)
        model.put(kind, body["name"], body)
    return model


def test_models_mirror_the_pinned_schema():
    assert SCHEMA["properties"]["version"]["const"] == ossie.OSSIE_VERSION
    defs = SCHEMA["$defs"]
    pairs = {"SemanticModel": ossie.OSemanticModel, "Dataset": ossie.ODataset, "Field": ossie.OField,
             "Relationship": ossie.ORelationship, "Metric": ossie.OMetric, "Expression": ossie.OExpression,
             "DialectExpression": ossie.ODialectExpression, "Dimension": ossie.ODimension,
             "NonportableExtension": ossie.OExtension}
    for name, model in pairs.items():
        keys = {f.alias or k for k, f in model.model_fields.items()}
        spec = set(defs[name]["properties"]) | ({"version"} if name == "SemanticModel" else set())
        assert keys == spec, name
        required = {f.alias or k for k, f in model.model_fields.items() if f.is_required()}
        spec_required = set(defs[name].get("required", [])) | ({"version"} if name == "SemanticModel" else set())
        if name == "SemanticModel":
            spec_required |= set(SCHEMA["required"])
        assert required == spec_required, name
    assert list(ossie.DataType.__args__) == defs["DataType"]["enum"]


def test_export_is_strict_ossie_and_imports_back_unchanged():
    model = seeded()
    doc, report = ossie.export_domain(model, "producer_licensing")
    assert doc["version"] == ossie.OSSIE_VERSION and doc["name"] == "producer_licensing"
    # Strict Ossie: our extra keys are only in INTELLIGENCE_HUB extensions.
    licenses = next(d for d in doc["datasets"] if d["name"] == "licenses")
    assert "label" not in licenses and "row_meaning" not in licenses
    assert licenses["nonportable_extensions"][0]["vendor_name"] == ossie.VENDOR
    assert "label" not in licenses["fields"][0]
    rel = doc["relationships"][0]
    assert set(rel) <= {"name", "from", "to", "from_columns", "to_columns", "ai_context", "nonportable_extensions"}
    assert report["moved_to_extensions"]["label"] > 0 and report["carried_in_model_extension"]["value_mappings"] > 0
    metric = next(m for m in doc["metrics"] if m["name"] == "active_licenses")
    assert metric["expression"]["sql"].startswith("COUNT(licenses.license_id) FILTER")

    docs, back = ossie.import_document(ossie.read(ossie.dump(doc)), connection="demo")
    assert back == {"defaults": [], "dropped": []}
    assert files.plan_apply(docs, model) == []


def test_export_needs_a_dataset_and_reports_cross_domain_joins():
    model = seeded()
    model.put("domain", "empty", normalize("domain", {"name": "empty", "label": "Empty"}))
    with pytest.raises(ValueError, match="no datasets"):
        ossie.export_domain(model, "empty")
    other = dict(model.dataset("producers"), name="other_producers", domain="empty")
    model.put("dataset", "other_producers", other)
    model.put("relationship", "to_other", normalize("relationship", {
        "name": "to_other", "domain": "producer_licensing", "label": "To other", "from": "licenses",
        "to": "other_producers", "from_columns": ["holder_key"], "to_columns": ["producer_key"]}))
    _, report = ossie.export_domain(model, "producer_licensing")
    assert any("to_other" in d for d in report["dropped"])


@pytest.mark.parametrize("name", ["minimal.yaml", "renamed_fields.yaml", "tpcds_semantic_model.yaml"])
def test_upstream_examples_import_with_stated_defaults(name):
    docs, report = ossie.import_document(ossie.read((HERE / name).read_text(), name), connection="local")
    kinds = {d["kind"] for d in docs}
    assert "domain" in kinds and "dataset" in kinds
    for d in docs:
        if d["kind"] == "dataset":
            assert d["body"]["label"] and d["body"]["connection"] == "local"
        if d["kind"] == "relationship":
            assert d["body"]["cardinality"] == "many_to_one" and d["body"]["join_type"] == "left_outer"
    if name == "tpcds_semantic_model.yaml":
        # A dataset-scoped metric's single-part names are qualified with its dataset.
        quantity = next(d["body"] for d in docs if d["id"] == "total_quantity")
        assert quantity["dataset"] == "store_sales" and quantity["expression"]["sql"] == "SUM(store_sales.ss_quantity)"
        assert any("SALESFORCE extension" in r for r in report["dropped"])
        assert any("many_to_one, left_outer" in r for r in report["defaults"])


def test_an_ossie_field_label_round_trips_as_a_category():
    raw = ossie.read((HERE / "minimal.yaml").read_text())
    raw["datasets"][0]["fields"][0]["label"] = "identifier"
    docs, _ = ossie.import_document(raw)
    orders = next(d["body"] for d in docs if d["kind"] == "dataset")
    assert orders["fields"][0]["label"] == "Order id"
    assert orders["fields"][0]["ai_context"]["category"] == "identifier"
    model = files.model_from(docs)
    doc, _ = ossie.export_domain(model, "minimal")
    field = doc["datasets"][0]["fields"][0]
    assert field["label"] == "identifier" and "ai_context" not in field


def test_invalid_documents_are_rejected_with_paths():
    raw = ossie.read((HERE / "minimal.yaml").read_text())
    with pytest.raises(ParseIssue, match="version"):
        ossie.import_document({**raw, "version": "0.2.0"})
    with pytest.raises(ParseIssue, match="label_text"):
        ossie.import_document({**raw, "label_text": "not in Ossie"})
    with pytest.raises(ParseIssue, match="datasets"):
        ossie.import_document({**raw, "datasets": []})


def with_lookup() -> Model:
    """The seeded model with a lookup field: a licence reads its holder's name."""
    model = seeded()
    licenses = model.dataset("licenses")
    model.put("dataset", "licenses", normalize("dataset", {**licenses, "fields": [*licenses["fields"], {
        "name": "holder_name", "label": "Holder name", "datatype": "String",
        "lookup": {"via": ["licenses_held_by"], "field": "name"}}]}))
    return model


def test_a_lookup_field_is_exported_as_the_subquery_it_stands_for_and_imports_back_as_a_lookup():
    model = with_lookup()
    doc, report = ossie.export_domain(model, "producer_licensing")
    field = next(f for d in doc["datasets"] if d["name"] == "licenses" for f in d["fields"] if f["name"] == "holder_name")
    # Ossie has no lookup: the field is an expression any Ossie tool can read, over the row as t.
    assert field["expression"] == {"dialects": [{"dialect": "ANSI_SQL", "expression": (
        '(SELECT l1."name" FROM (SELECT t."PRODUCER_USERID_C" AS "holder_key", t."PRODUCER_NAME" AS "name" '
        'FROM PRODUCERS AS t) AS l1 WHERE l1."holder_key" = t."PRODUCER_USERID_C")')}]}
    assert field["nonportable_extensions"][0]["data"]["lookup"] == {"via": ["licenses_held_by"], "field": "name"}
    assert report["moved_to_extensions"]["lookup"] == 1 and not report["dropped"]
    docs, back = ossie.import_document(ossie.read(ossie.dump(doc)), connection="demo")
    assert back == {"defaults": [], "dropped": []}
    assert files.plan_apply(docs, model) == []  # nothing differs: the lookup came back as a lookup
    # A lookup that cannot be followed is said, and the document stays valid.
    model.put("relationship", "licenses_held_by", normalize("relationship", {
        **model.relationship("licenses_held_by"), "cardinality": "many_to_many"}))
    broken, report = ossie.export_domain(model, "producer_licensing")
    assert "its lookup cannot be followed" in report["dropped"][0]


def test_export_validates_against_the_published_json_schema():
    jsonschema = pytest.importorskip("jsonschema")
    for model in (seeded(), with_lookup()):
        doc, _ = ossie.export_domain(model, "producer_licensing")
        jsonschema.validate(json.loads(json.dumps(doc)), SCHEMA)
