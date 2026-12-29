"""What a deletion takes with it and what it leaves pointing at nothing, from the model alone."""
import pytest

from ihub_semantic.deps import dependents
from ihub_semantic.model import Model
from ihub_semantic.removal import plan


def ds(name, domain, fields=(), mapping=None):
    return {"name": name, "domain": domain, "label": name.title(),
            "fields": [{"name": f, "value_mapping": mapping if f == "status" else None} for f in fields]}


def rel(name, domain, a, b):
    return {"name": name, "domain": domain, "label": name, "from": a, "to": b, "from_columns": ["id"], "to_columns": ["id"]}


MODEL = Model({
    "domain": {"sales": {"name": "sales", "label": "Sales"}, "hr": {"name": "hr", "label": "HR"}},
    "dataset": {"orders": ds("orders", "sales", ["id", "status"], "order_status"),
                "people": ds("people", "sales", ["id"]), "staff": ds("staff", "hr", ["id"])},
    "relationship": {"orders_by": rel("orders_by", "sales", "orders", "people"),
                     "staff_is": rel("staff_is", "hr", "staff", "people")},
    "value_mapping": {"order_status": {"name": "order_status", "domain": "sales", "label": "Status", "values": []}},
})


def test_dependents_include_users_of_fields():
    assert dependents(MODEL, "dataset:people") == ["relationship:orders_by", "relationship:staff_is"]
    assert dependents(MODEL, "value_mapping:order_status") == ["dataset:orders"]


def test_a_dataset_goes_with_its_relationships():
    assert plan(MODEL, "dataset", "people") == {
        "remove": ["relationship:orders_by", "relationship:staff_is", "dataset:people"], "used_by": []}


def test_an_object_goes_alone_and_names_its_users():
    assert plan(MODEL, "value_mapping", "order_status") == {
        "remove": ["value_mapping:order_status"], "used_by": ["dataset:orders"]}


def test_a_domain_goes_with_its_objects_users_first():
    assert plan(MODEL, "domain", "sales") == {
        "remove": ["relationship:orders_by", "dataset:orders", "dataset:people", "value_mapping:order_status",
                   "domain:sales"],
        "used_by": ["relationship:staff_is"]}


def test_a_missing_object_is_an_error():
    with pytest.raises(KeyError):
        plan(MODEL, "metric", "nope")
