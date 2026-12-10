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
        "DATASET orders (Orders): One row per orders", "  field id (Id; String)",
        "  field placed_on (Placed On; String): When it was placed",
        "DATASET lines (Lines): One row per lines", "  field id (Id; String)",
        "DATASET notes (Notes): One row per notes", "  field id (Id; String)",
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
    assert "  field id (Id; String): The key" in lines and "omitted" not in text
    assert whole[0].startswith("  field measure_000 ") and any(line.startswith("  field measure_250 ") for line in whole)
    assert 2 < len(whole) < 100 and "  field measure_399 (Measure 399; String)" in lines
    assert sum(line.startswith("  field ") for line in lines) == 401 and lines[-1].startswith("OTHER DATASETS: other ")
    # With less room the others are listed by name, and those that do not fit are counted.
    small, _ = cards.planner_context(model, "d", ["facts", "other"], "2026-01-01", max_tokens=1000,
                                     question="sum of measure 250")
    lines = small.split("\n")
    assert len(small) <= 4000 and "  field id (Id; String): The key" in lines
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
