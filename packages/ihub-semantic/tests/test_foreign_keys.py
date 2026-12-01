"""Relationships seeded from the foreign keys a source declares."""
import sqlite3

import pytest

from ihub_semantic.extract import discovered_dataset, discovered_relationships
from ihub_semantic.model import Model
from ihub_semantic.sources import SQLiteSource
from ihub_semantic.studio.provenance import schema_signature


@pytest.fixture()
def source(tmp_path):
    path = tmp_path / "source.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE CUSTOMERS(CUSTOMER_ID INTEGER PRIMARY KEY, REGION TEXT, CODE TEXT, UNIQUE(REGION, CODE));
        CREATE TABLE ORDERS(ORDER_ID INTEGER PRIMARY KEY, CUSTOMER_ID INTEGER REFERENCES CUSTOMERS(CUSTOMER_ID),
          SHIP_TO INTEGER, PARENT_ID INTEGER REFERENCES ORDERS(ORDER_ID),
          CONSTRAINT fk_ship_to FOREIGN KEY (SHIP_TO) REFERENCES CUSTOMERS(CUSTOMER_ID));
        CREATE TABLE ACCOUNTS(REGION TEXT, CODE TEXT, BALANCE REAL,
          FOREIGN KEY (REGION, CODE) REFERENCES CUSTOMERS(REGION, CODE));
        CREATE TABLE ORDER_NOTES(ORDER_ID INTEGER PRIMARY KEY REFERENCES ORDERS(ORDER_ID), NOTE TEXT);
        """)
    return SQLiteSource(path, "licensing")


def model_of(source, *tables, relationships=()):
    found = {t["name"]: t for t in source.discover()}
    datasets = {}
    for name in tables:
        ds = discovered_dataset(found[name], "sales")
        datasets[ds["name"]] = ds
    return Model({"dataset": datasets, "relationship": {r["name"]: r for r in relationships},
                  "domain": {"sales": {"name": "sales", "label": "Sales"}}})


def bodies(model, dataset, source):
    return [r["body"] for r in discovered_relationships(model, dataset, source.foreign_keys())]


def test_foreign_keys_keep_each_constraint_whole(source):
    keys = source.foreign_keys()
    assert {(k["table"], tuple(k["columns"]), k["ref_table"], tuple(k["ref_columns"])) for k in keys} == {
        ("ACCOUNTS", ("REGION", "CODE"), "CUSTOMERS", ("REGION", "CODE")),
        ("ORDERS", ("CUSTOMER_ID",), "CUSTOMERS", ("CUSTOMER_ID",)),
        ("ORDERS", ("SHIP_TO",), "CUSTOMERS", ("CUSTOMER_ID",)),
        ("ORDERS", ("PARENT_ID",), "ORDERS", ("ORDER_ID",)),
        ("ORDER_NOTES", ("ORDER_ID",), "ORDERS", ("ORDER_ID",)),
    }
    assert next(k for k in keys if k["columns"] == ["SHIP_TO"])["name"] == "fk_ship_to"


def test_discovery_output_and_its_signature_are_unchanged(source):
    orders = source.metadata({"ORDERS"})[0]
    assert set(orders) == {"name", "row_count", "columns", "foreign_keys", "source_id", "asset_type"}
    assert {k["column"] for k in orders["foreign_keys"]} == {"CUSTOMER_ID", "SHIP_TO", "PARENT_ID"}
    assert schema_signature(source.metadata({"ORDERS"})) == schema_signature([orders])


def test_both_publish_orders_give_the_same_relationships(source):
    model = model_of(source, "CUSTOMERS", "ORDERS")
    assert bodies(model, "orders", source) == bodies(model, "customers", source)
    assert bodies(model_of(source, "ORDERS"), "orders", source) == []  # the other table is not published yet


def test_several_keys_to_one_table_are_named_by_their_fields(source):
    rels = bodies(model_of(source, "CUSTOMERS", "ORDERS"), "orders", source)
    assert [(r["name"], r["label"], r["from_columns"], r["to_columns"], r["cardinality"]) for r in rels] == [
        ("orders_customer_id_to_customers", "Orders to Customers (Customer id)", ["customer_id"], ["customer_id"],
         "many_to_one"),
        ("orders_ship_to_to_customers", "Orders to Customers (Ship to)", ["ship_to"], ["customer_id"], "many_to_one"),
    ]
    assert all(r["from"] == "orders" and r["to"] == "customers" and r["domain"] == "sales" for r in rels)


def test_composite_key_is_one_relationship_and_evidence_names_the_constraint(source):
    model = model_of(source, "CUSTOMERS", "ACCOUNTS", "ORDERS")
    rel, = bodies(model, "accounts", source)
    assert (rel["name"], rel["from_columns"], rel["to_columns"]) == (
        "accounts_to_customers", ["region", "code"], ["region", "code"])
    ship, = [r for r in discovered_relationships(model, "orders", source.foreign_keys())
             if r["body"]["from_columns"] == ["ship_to"]]
    assert ship["evidence"] == ["Foreign key fk_ship_to: ORDERS.SHIP_TO → CUSTOMERS.CUSTOMER_ID"]


def test_key_that_is_the_whole_primary_key_is_one_to_one(source):
    rel, = bodies(model_of(source, "ORDERS", "ORDER_NOTES"), "order_notes", source)
    assert (rel["from"], rel["to"], rel["cardinality"]) == ("order_notes", "orders", "one_to_one")


def test_unique_key_columns_make_the_relationship_one_to_one(tmp_path):
    path = tmp_path / "unique.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE C(ID INTEGER PRIMARY KEY, R TEXT, K TEXT, UNIQUE(R, K));
        CREATE TABLE INLINE(PID INTEGER PRIMARY KEY, CID INTEGER UNIQUE REFERENCES C(ID));
        CREATE TABLE NAMED(PID INTEGER PRIMARY KEY, CID INTEGER REFERENCES C(ID), CONSTRAINT u UNIQUE(CID));
        CREATE TABLE INDEXED(PID INTEGER PRIMARY KEY, CID INTEGER REFERENCES C(ID));
        CREATE UNIQUE INDEX ix_indexed ON INDEXED(CID);
        CREATE TABLE FILTERED(PID INTEGER PRIMARY KEY, CID INTEGER REFERENCES C(ID));
        CREATE UNIQUE INDEX ix_filtered ON FILTERED(CID) WHERE CID > 5;
        CREATE TABLE PLAIN(PID INTEGER PRIMARY KEY, CID INTEGER REFERENCES C(ID));
        CREATE TABLE PART(R TEXT, K TEXT, N INT, PRIMARY KEY(R, K, N), FOREIGN KEY(R, K) REFERENCES C(R, K));
        """)
    source = SQLiteSource(path, "licensing")
    assert {k["table"]: k["unique"] for k in source.foreign_keys()} == {
        "INLINE": True, "NAMED": True, "INDEXED": True, "FILTERED": False, "PLAIN": False, "PART": False}
    model = model_of(source, "C", "INLINE", "PLAIN")
    assert [r["cardinality"] for r in bodies(model, "inline", source)] == ["one_to_one"]
    assert [r["cardinality"] for r in bodies(model, "plain", source)] == ["many_to_one"]


def test_self_reference_and_expressed_relationships_are_skipped(source):
    model = model_of(source, "CUSTOMERS", "ORDERS")
    assert all(r["from"] != r["to"] for r in bodies(model, "orders", source))
    # A person's relationship on the key's fields wins, whatever its direction, name or cardinality.
    existing = {"name": "placed_by", "domain": "sales", "label": "Placed by", "from": "customers", "to": "orders",
                "from_columns": ["customer_id"], "to_columns": ["customer_id"], "cardinality": "one_to_one"}
    model = model_of(source, "CUSTOMERS", "ORDERS", relationships=[existing])
    assert [r["from_columns"] for r in bodies(model, "orders", source)] == [["ship_to"]]


def test_key_without_a_field_that_reads_its_column_is_skipped(source):
    model = model_of(source, "CUSTOMERS", "ORDERS")
    orders = model.dataset("orders")
    orders["fields"] = [f for f in orders["fields"] if f["name"] != "ship_to"]
    assert [r["from_columns"] for r in bodies(model, "orders", source)] == [["customer_id"]]


def test_relationship_joining_ignores_direction_and_pair_order():
    rel = {"name": "r", "from": "b", "to": "a", "from_columns": ["x", "y"], "to_columns": ["p", "q"]}
    model = Model({"relationship": {"r": rel}})
    assert model.relationship_joining("a", "b", [("q", "y"), ("p", "x")]) is rel
    assert model.relationship_joining("a", "b", [("p", "x")]) is None
    assert model.relationship_joining("a", "b", [("p", "x"), ("q", "y")], exclude="r") is None


def test_names_already_taken_get_a_counter(source):
    taken = {"name": "accounts_to_customers", "domain": "sales", "label": "Other", "from": "accounts",
             "to": "customers", "from_columns": ["balance"], "to_columns": ["customer_id"]}
    rel, = bodies(model_of(source, "CUSTOMERS", "ACCOUNTS", relationships=[taken]), "accounts", source)
    assert rel["name"] == "accounts_to_customers_2"
