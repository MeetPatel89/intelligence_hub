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
