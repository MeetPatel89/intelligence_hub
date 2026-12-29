"""A source table's card is embedded whole: one too long for the embedding input is told in parts (D-5)."""
from ihub_retrieval import MAX_EMBED_CHARS

from ihub_semantic import cards


def wide(columns, references=0):
    return {"name": "POLICY_FACTS",
            "columns": [{"name": f"MEASURE_{i:04d}_AMOUNT", "type": "DECIMAL(18, 2)", "pk": i < 2} for i in range(columns)],
            "foreign_keys": [{"column": f"MEASURE_{i:04d}_AMOUNT", "ref_table": "DIM", "ref_column": "ID"}
                             for i in range(references)]}


def test_a_table_that_fits_has_one_card_with_its_earlier_text():
    table = {"name": "AGENCIES", "columns": [{"name": "ID", "type": "INTEGER", "pk": True}, {"name": "NAME"}],
             "foreign_keys": [{"column": "PARENT", "ref_table": "AGENCIES", "ref_column": "ID"}]}
    assert cards.table_cards(table) == ["Source table AGENCIES\nKey: ID\nColumns: ID (INTEGER), NAME\n"
                                        "References: PARENT → AGENCIES.ID"]
    assert cards.table_cards({"name": "EMPTY"}) == ["Source table EMPTY"]
    fits = wide(150)
    assert len(cards.table_cards(fits)) == 1 and len(cards.table_cards(fits)[0]) <= MAX_EMBED_CHARS


def test_a_wide_table_is_told_in_parts_the_provider_reads_whole():
    table = wide(1000, references=400)
    parts = cards.table_cards(table)
    assert len(parts) > 4 and all(len(part) <= MAX_EMBED_CHARS == cards.TABLE_CARD_CHARS for part in parts)
    for number, part in enumerate(parts, 1):
        head, key, body = part.split("\n")
        assert head == f"Source table POLICY_FACTS (part {number} of {len(parts)})"
        assert key == "Key: MEASURE_0000_AMOUNT, MEASURE_0001_AMOUNT"
        assert body.startswith(("Columns: ", "References: ")) and not body.endswith((",", ";", " "))
    told = "\n".join(parts)
    # Every column and reference is told once, whole and in order.
    columns = [item for part in parts for line in part.split("\n") if line.startswith("Columns: ")
               for item in line.removeprefix("Columns: ").split("), ")]
    assert [c.split(" (")[0] for c in columns] == [c["name"] for c in table["columns"]]
    assert told.count("→ DIM.ID") == 400 and told.count("MEASURE_0999_AMOUNT (DECIMAL(18, 2))") == 1
    # A smaller limit gives more parts, never a longer one.
    small = cards.table_cards(table, limit=1000)
    assert len(small) > len(parts) and max(map(len, small)) <= 1000


def test_a_long_key_does_not_crowd_the_columns_out():
    table = wide(600)
    for column in table["columns"]:
        column["pk"] = True
    parts = cards.table_cards(table)
    assert all(len(part) <= MAX_EMBED_CHARS for part in parts)
    assert all(part.split("\n")[1].endswith(" …") and len(part.split("\n")[1]) <= MAX_EMBED_CHARS // 4 for part in parts)
    assert "\n".join(parts).count("MEASURE_0599_AMOUNT (") == 1


# ---------------------------------------------------------------- the planner's context (D-6)

from ihub_semantic.model import Model  # noqa: E402


def dataset(name, fields, key=("id",), description=""):
    return {"name": name, "label": name.replace("_", " ").title(), "domain": "d", "source": name.upper(),
            "row_meaning": f"One row per {name}", "primary_key": list(key), "description": description,
            "fields": [{"name": f, "label": f.replace("_", " ").title(), "datatype": "String", "expression": {"sql": f},
                        "description": text} for f, text in fields.items()]}


def catalog(datasets, relationships=(), metrics=()):
    return Model({"domain": {"d": {"name": "d", "label": "D"}}, "dataset": {d["name"]: d for d in datasets},
                  "relationship": {r["name"]: r for r in relationships}, "metric": {m["name"]: m for m in metrics}}, 1)


def relationship(a, b):
    return {"name": f"{a}_to_{b}", "label": f"{a} to {b}", "from": a, "to": b, "from_columns": ["id"],
            "to_columns": ["id"], "cardinality": "many_to_one"}


def test_a_context_that_fits_is_whole_and_says_nothing_is_omitted():
    model = catalog([dataset("orders", {"id": "", "placed_on": "When it was placed"}), dataset("lines", {"id": ""}),
                     dataset("notes", {"id": ""})], [relationship("lines", "orders")],
                    [{"name": "revenue", "label": "Revenue", "domain": "d", "expression": {"sql": "SUM(x)"},
                      "dataset": "orders"}])
    text, full = cards.planner_context(model, "d", ["orders", "lines"], "2026-01-01", question="orders placed")
    assert full == ["orders", "lines", "notes"] and "omitted" not in text
    assert text.split("\n") == [
        "Today is 2026-01-01.",
        "DATASET orders (Orders): One row per orders", "  field id (Id; String, key)",
        "  field placed_on (Placed On; String): When it was placed",
        "DATASET lines (Lines): One row per lines", "  field id (Id; String, key)",
        "DATASET notes (Notes): One row per notes", "  field id (Id; String, key)",
        "RELATIONSHIP lines_to_orders (lines to orders): lines.id = orders.id (many_to_one)",
        "METRIC revenue (Revenue): SUM(x) over orders"]


def test_a_dataset_too_wide_for_the_context_keeps_its_key_and_the_fields_the_question_names():
    fields = {"id": "The key"} | {f"measure_{i:03d}": f"Measure {i}" + " explained at length" * 12 for i in range(400)}
    model = catalog([dataset("facts", fields, description="Facts"), dataset("other", {"id": ""})])
    budget = cards.PLANNER_CONTEXT_TOKENS * 4
    text, full = cards.planner_context(model, "d", ["facts", "other"], "2026-01-01", question="sum of measure 250")
    lines = text.split("\n")
    assert full == ["facts"] and len(text) <= budget
    # Every field is told. The key and the field the question names keep their whole line, though "measure" is in
    # every field's name; the room left goes to the others in order.
    whole = [line for line in lines if line.endswith("explained at length")]
    assert "  field id (Id; String, key): The key" in lines and "omitted" not in text
    assert whole[0].startswith("  field measure_000 ") and any(line.startswith("  field measure_250 ") for line in whole)
    assert 2 < len(whole) < 100 and "  field measure_399 (Measure 399; String)" in lines
    assert sum(line.startswith("  field ") for line in lines) == 401 and lines[-1].startswith("OTHER DATASETS: other ")
    # With less room the others are listed by name, and those that do not fit are counted.
    small, _ = cards.planner_context(model, "d", ["facts", "other"], "2026-01-01", max_tokens=1000,
                                     question="sum of measure 250")
    lines = small.split("\n")
    assert len(small) <= 4000 and "  field id (Id; String, key): The key" in lines
    assert any(line.startswith("  field measure_250 ") and line.endswith("explained at length") for line in lines)
    others = next(line for line in lines if line.startswith("  other fields: "))
    named, _, note = others.removeprefix("  other fields: ").partition(" (and ")
    told = sum(line.startswith("  field ") for line in lines)
    assert note.endswith(" more fields omitted)") and told + len(named.split(", ")) + int(note.split()[0]) == 401
    assert all(line.startswith(("Today", "DATASET ", "  ", "OTHER DATASETS: ", "(")) for line in lines)  # none is cut


def test_long_lists_end_with_how_many_they_left_out():
    hub = dataset("hub", {"id": ""})
    spokes = [dataset(f"spoke_{i:03d}", {"id": ""}) for i in range(700)]
    relationships = [relationship(d["name"], "hub") for d in spokes] + [relationship("spoke_000", "spoke_001")]
    metrics = [{"name": f"metric_{i:03d}", "label": f"Metric {i}", "domain": "d", "expression": {"sql": "COUNT(*)"}}
               for i in range(300)]
    model = catalog([hub] + spokes, relationships, metrics)
    text, full = cards.planner_context(model, "d", ["spoke_001", "hub", "spoke_000"], "2026-01-01")
    lines = text.split("\n")
    assert len(text) <= cards.PLANNER_CONTEXT_TOKENS * 4 and full == ["spoke_001", "hub", "spoke_000", "spoke_002"]
    other = next(line for line in lines if line.startswith("OTHER DATASETS: "))
    listed = other.removeprefix("OTHER DATASETS: ").split("; ")
    assert listed[-1].endswith(" more datasets omitted") and len(listed) - 1 + int(listed[-1].split()[1]) == 697
    shown = [line for line in lines if line.startswith("RELATIONSHIP ")]
    left = next(line for line in lines if line.endswith("more relationships of these datasets omitted)"))
    assert len(shown) + int(left[1:].split()[0]) == 701
    # Relationships between the described datasets come before those that reach outside them.
    assert {line.split()[1] for line in shown[:4]} == {"spoke_000_to_hub", "spoke_001_to_hub", "spoke_002_to_hub",
                                                 "spoke_000_to_spoke_001"}
    kept = [line for line in lines if line.startswith("METRIC ")]
    assert kept and len(kept) + int(lines[-1][1:].split()[0]) == 300 and lines[-1].endswith("more metrics omitted)")


# ---------------------------------------------------------------- a value mapping's card

from ihub_semantic import retrieval  # noqa: E402


def mapping(rows, description="What a license's status code means."):
    return {"name": "status", "domain": "d", "label": "Status", "description": description,
            "values": [{"value": code, "label": label, "description": meaning, "synonyms": list(synonyms)}
                       for code, label, meaning, *synonyms in rows]}


def mapped(rows, fields=("status",)):
    orders = dataset("orders", {"id": "", **{f: "" for f in fields}})
    for f in orders["fields"][1:]:
        f["value_mapping"] = "status"
    model = catalog([orders])
    model.put("value_mapping", "status", mapping(rows))
    return model


def test_a_value_mapping_card_tells_each_label_with_its_codes_synonyms_and_meaning_and_who_uses_it():
    model = mapped([("A", "Active", ""), ("T", "Terminated", "Ended by the carrier", "termed", "cancelled"),
                    ("TX", "Terminated", "Ended by the carrier"), ("X", "Expired", "Ran out", "lapsed")])
    assert cards.mapping_cards(model, model.value_mapping("status")) == [
        "Value mapping Status (status)\nWhat a license's status code means.\n"
        "Values: Active (A); Terminated (T, TX; also: cancelled, termed): Ended by the carrier; "
        "Expired (X; also: lapsed): Ran out\nUsed by: Orders › Status (orders.status)"]
    assert cards.card(model, "value_mapping", model.value_mapping("status")).endswith("(orders.status)")
    # A mapping no field uses says nothing about use; many fields are counted after the first ten.
    alone = cards.mapping_cards(model, model.value_mapping("status"), used_by=[])
    assert "Used by" not in alone[0]
    wide = mapped([("A", "Active", "")], fields=[f"status_{i:02d}" for i in range(14)])
    assert cards.mapping_cards(wide, wide.value_mapping("status"))[0].endswith(
        "Orders › Status 09 (orders.status_09); and 4 more fields")


def test_a_long_value_mapping_is_told_in_parts_and_found_once_by_any_of_them():
    rows = [(f"C{i:04d}", f"Product line {i:04d}", f"Sold through channel {i % 7}", f"plan{i:04d}") for i in range(2000)]
    model = mapped(rows)
    parts = cards.mapping_cards(model, model.value_mapping("status"))
    assert len(parts) > 5 and all(len(part) <= MAX_EMBED_CHARS for part in parts)
    for number, part in enumerate(parts, 1):
        head, about, body, users = part.split("\n")
        assert head == f"Value mapping Status (status) (part {number} of {len(parts)})"
        assert about == "What a license's status code means." and users == "Used by: Orders › Status (orders.status)"
        assert body.startswith("Values: Product line ") and not body.endswith((";", " "))
    told = "\n".join(parts)
    assert told.count("; also: plan") == 2000 and told.count("Product line 1999 (C1999; also: plan1999)") == 1
    documents = [d for d in retrieval.documents(model, []) if d["kind"] == "value_mapping"]
    assert len(documents) == len(parts) and len({d["ref"] for d in documents}) == 1
    assert len({d.get("id", d["ref"]) for d in documents}) == len(parts)
    # A synonym told in a late part finds the mapping, once.
    hits = retrieval.search(model, "plan1987", tables=[], dense=False, kinds=["value_mapping"])["hits"]
    part = next(n for n, text in enumerate(parts, 1) if "plan1987" in text)
    assert [hit["ref"] for hit in hits] == ["value_mapping:status"] and part > 10
    assert hits[0]["summary"].startswith(f"Value mapping Status (status) (part {part} of {len(parts)})")


def test_a_verified_query_card_tells_its_inputs_and_groupings():
    query = {"name": "q", "domain": "d", "question": "Licenses by state", "questions": [], "label": "", "description": "",
             "scope": "", "tags": [], "status": "verified", "sql": "SELECT 1", "source_assets": [],
             "parameters": [{"name": "state", "field": "orders.id", "description": "Two-letter state code"}],
             "dimensions": ["placed_on"], "semantic_query": None}
    text = cards.card(catalog([dataset("orders", {"id": ""})]), "verified_query", query)
    assert "Inputs: state (orders.id): Two-letter state code" in text and "Can be grouped by: placed_on" in text


# ---------------------------------------------------------------- what the planner is told beyond names and codes

def told(model, question="", matched=(), ranked=("orders",), **options):
    return cards.planner_context(model, "d", list(ranked), "2026-01-01", question=question, matched=matched, **options)[0]


def test_a_field_is_told_with_its_synonyms_examples_and_each_values_synonyms():
    model = mapped([("A", "Active", "", "in force"), ("T", "Terminated", "Ended by the carrier", "termed", "cancelled"),
                    ("TX", "Terminated", "")])
    status = model.dataset("orders")["fields"][1]
    status["ai_context"] = {"synonyms": ["state of play"], "instructions": "Never guess a code.", "examples": ["termed orders"]}
    lines = told(model).split("\n")
    assert lines[2] == "  field id (Id; String, key)"
    assert lines[3] == ("  field status (Status; String; also called: state of play) values: Active=['A'] (also: in force); "
                        "Terminated=['T', 'TX'] (also: cancelled, termed; means: Ended by the carrier) Instructions: Never guess a code. "
                        "Example questions: termed orders")


def test_the_values_the_question_names_are_told_first_with_the_codes_to_filter_on():
    model = mapped([(f"C{i:04d}", f"Product line {i:04d}", "", f"plan{i:04d}") for i in range(500)])
    products = dataset("products", {"id": "", "kind": ""})
    products["fields"][1]["value_mapping"] = "status"
    model.put("dataset", "products", products)
    model.put("relationship", "of", relationship("orders", "products"))
    text = told(model, "orders for plan0321 but not product line 0499")
    lines = text.split("\n")
    # What the words stand for, for the dataset's own field and for the one across the relationship.
    assert lines[1:6] == ["VALUES NAMED IN THE QUESTION, with the stored codes to filter on:",
                          '  "product line 0499" is Product line 0499: orders.status not in [\'C0499\']',
                          '  "plan0321" is Product line 0321: orders.status in [\'C0321\']',
                          '  "product line 0499" is Product line 0499: products.kind not in [\'C0499\']',
                          '  "plan0321" is Product line 0321: products.kind in [\'C0321\']']
    # A field with many values shows the named ones first and counts the rest.
    status = next(line for line in lines if line.startswith("  field status "))
    assert status.startswith("  field status (Status; String) values: Product line 0321=['C0321'] (also: plan0321); "
                             "Product line 0499=['C0499'] (also: plan0499); Product line 0000=['C0000']")
    assert status.endswith("; and 470 more values, which a filter may name by label") and status.count("=[") == cards.VALUES_SHOWN
    assert len(text) < 8000 and "VALUES NAMED" not in told(model, "all orders")


def test_what_the_question_matched_is_told_first_and_with_what_its_author_wrote(monkeypatch):
    orders, lines_, notes = dataset("orders", {"id": ""}), dataset("lines", {"id": ""}), dataset("notes", {"id": ""})
    metrics = [{"name": f"m{i}", "label": f"Metric {i}", "domain": "d", "expression": {"sql": "COUNT(*)"},
                "dataset": "notes" if i else "orders", "description": f"Counts {i}.",
                "ai_context": {"synonyms": [f"tally {i}"], "instructions": f"Use for {i}."}} for i in range(3)]
    relationships = [relationship("lines", "orders") | {"description": "A line belongs to an order.",
                                                        "ai_context": {"synonyms": ["order lines"]}},
                     relationship("orders", "notes") | {"description": "An order may carry notes."}]
    model = catalog([orders, lines_, notes], relationships, metrics)
    model.put("concept", "backlog", {"name": "backlog", "domain": "d", "label": "Backlog", "bindings": ["dataset:notes"],
                                     "description": "Orders not yet shipped.", "ai_context": {"synonyms": ["open orders"]}})
    model.put("concept", "churn", {"name": "churn", "domain": "d", "label": "Churn", "bindings": ["dataset:orders/fields/id"],
                                   "description": "Customers who left.", "ai_context": None})
    model.put("concept", "other", {"name": "other", "domain": "d", "label": "Other", "bindings": ["dataset:elsewhere"],
                                   "description": "Unrelated.", "ai_context": None})
    monkeypatch.setattr(cards, "FULL_DATASETS", 2)  # describe orders and lines, and leave notes as one line
    text = told(model, matched=["metric:m2", "concept:backlog", "relationship:orders_to_notes"], ranked=("orders", "lines"))
    lines = [line for line in text.split("\n") if line.startswith(("RELATIONSHIP", "METRIC", "CONCEPT"))]
    assert lines == [
        # The matched relationship, then the one between the described datasets: both with their detail.
        "RELATIONSHIP orders_to_notes (orders to notes): orders.id = notes.id (many_to_one) | An order may carry notes.",
        "RELATIONSHIP lines_to_orders (lines to orders): lines.id = orders.id (many_to_one) | A line belongs to an order. "
        "| Also called: order lines",
        # The matched metric, the metric of a described dataset, then the rest by one line.
        "METRIC m2 (Metric 2): COUNT(*) over notes | Counts 2. | Also called: tally 2 | Instructions: Use for 2.",
        "METRIC m0 (Metric 0): COUNT(*) over orders | Counts 0. | Also called: tally 0 | Instructions: Use for 0.",
        "METRIC m1 (Metric 1): COUNT(*) over notes",
        # The matched concept, then the one bound to a described dataset. The unrelated one is left out.
        "CONCEPT Backlog (backlog): implemented by dataset:notes | Orders not yet shipped. | Also called: open orders",
        "CONCEPT Churn (churn): implemented by dataset:orders/fields/id | Customers who left."]


def test_a_domain_description_leads_the_context_and_long_lists_of_concepts_are_counted():
    model = catalog([dataset("orders", {"id": ""})])
    model.elements["domain"]["d"]["description"] = "Orders taken by the shop."
    for i in range(9):
        model.put("concept", f"c{i}", {"name": f"c{i}", "domain": "d", "label": f"Concept {i}", "description": "",
                                       "bindings": ["dataset:orders"], "ai_context": None})
    lines = told(model).split("\n")
    assert lines[1] == "Catalog D: Orders taken by the shop."
    assert sum(line.startswith("CONCEPT ") for line in lines) == cards.CONCEPTS_SHOWN
