"""An answer's rows as a frame: typed as their values are, profiled within a budget and asked typed questions
whose output is bounded whatever the rows and columns."""
import datetime as dt
from decimal import Decimal
import json

import pytest

from ihub_semantic import frames

COLUMNS = [{"key": "id", "label": "License"}, {"key": "state", "label": "State"}, {"key": "amount", "label": "Amount"},
           {"key": "issued", "label": "Issued"}, {"key": "active", "label": "Active"}, {"key": "seen", "label": "Seen"},
           {"key": "state", "label": "Home state"}]


def licenses(n=200):
    return frames.frame_of(COLUMNS, [
        [i, ["CA", "TX", "NY"][i % 3], Decimal(str(i * 1.5)), f"2024-{i % 12 + 1:02d}-15", i % 2 == 0,
         f"2024-01-{i % 28 + 1:02d} 10:{i % 60:02d}:00", None if i % 5 == 0 else "OH"] for i in range(1, n + 1)])


def test_columns_keep_the_type_of_their_values():
    import polars as pl
    frame = licenses()
    assert dict(frame.data.schema) == {"id": pl.Int64, "state": pl.String, "amount": pl.Float64, "issued": pl.Date,
                                       "active": pl.Boolean, "seen": pl.Datetime("us"), "state_2": pl.String}
    assert frame.labels["state_2"] == "Home state" and frame.rows == 200


def test_values_polars_cannot_type_are_told_as_text():
    frame = frames.frame_of(["mixed", "raw", "when", "partly"], [
        [1, b"abc", dt.date(2024, 1, 2), "2024-01-02"], ["two", b"d", dt.date(2024, 1, 3), "soon"], [None, None, None, None]])
    assert frame.data["mixed"].to_list() == ["1", "two", None]
    assert frame.data["raw"].to_list() == ["(binary, 3 bytes)", "(binary, 1 bytes)", None]
    # Text is a date only when every value is one.
    assert frame.data["partly"].to_list() == ["2024-01-02", "soon", None]
    assert frame.data["when"].to_list() == [dt.date(2024, 1, 2), dt.date(2024, 1, 3), None]


def test_a_frame_holds_a_bounded_number_of_cells_and_says_how_many_rows_it_left():
    rows = [[n, n * 2, n * 3] for n in range(1000)]
    whole = frames.frame_of(["a", "b", "c"], rows)
    assert (whole.rows, whole.of) == (1000, 1000) and frames.MAX_CELLS == 2_000_000
    first = frames.frame_of(["a", "b", "c"], rows, max_cells=300)
    assert (first.rows, first.of) == (100, 1000) and first.data["a"].to_list() == list(range(100))
    # Never no rows: a row wider than the bound is still one row.
    assert frames.frame_of(["a", "b", "c"], rows, max_cells=2).rows == 1


def test_an_answer_with_no_rows_is_a_frame_with_its_columns():
    frame = frames.frame_of(COLUMNS, [])
    assert frame.rows == 0 and len(frame.columns) == 7
    told = frames.profile(frame)
    assert told["rows"] == 0 and {c["type"] for c in told["columns"]} == {"empty"}
    assert frames.run(frame, {"measures": ["count"]})["rows"] == [[0]]


def test_the_profile_tells_each_column_by_its_kind():
    told = {c["name"]: c for c in frames.profile(licenses())["columns"]}
    assert told["amount"] | {"label": "Amount"} == {
        "name": "amount", "label": "Amount", "type": "number", "empty": 0, "distinct": 200, "min": 1.5, "max": 300.0,
        "mean": 150.75, "median": 150.75, "sum": 30150.0}
    # The most frequent values, the larger count first and equal counts by value, so the order never changes.
    assert told["state"]["top"] == [{"value": "NY", "count": 67}, {"value": "TX", "count": 67}, {"value": "CA", "count": 66}]
    assert told["issued"]["min"] == "2024-01-15" and told["issued"]["max"] == "2024-12-15"
    assert told["state_2"]["empty"] == 40 and told["state_2"]["top"] == [{"value": "OH", "count": 160}]
    # Values that are all different are an identifier: none is more frequent than another.
    assert "top" not in told["id"] and "top" not in told["seen"]


def test_the_profile_of_a_wide_answer_fits_its_budget_in_whole_lines():
    names = [f"measure_{n:03d}" for n in range(400)]
    frame = frames.frame_of(names, [[row * n for n in range(400)] for row in range(50)])
    told = frames.profile(frame)
    assert len(told["columns"]) == frames.PROFILED and len(told["unprofiled"]) == 400 - frames.PROFILED
    text = frames.profile_text(told, max_chars=3000)
    lines = text.splitlines()
    assert len(text) <= 3000
    assert lines[0].startswith("50 rows, 400 columns.")
    assert all(line.startswith("- measure_") and "sum" in line for line in lines[1:-2])
    assert lines[-2].startswith("Other columns: ") and lines[-1].endswith("more columns not named")
    # Every column is told in full, by name or in the count.
    full, named = len(lines) - 3, lines[-2].count(",") + 1
    assert full + named + int(lines[-1].split()[1].replace(",", "")) == 400
    assert frames.profile_text(frames.profile(licenses())).count("\n") == 7


def test_groups_come_largest_first_and_shares_are_of_the_total():
    result = frames.run(licenses(), {"group_by": ["state"], "measures": [{"fn": "sum", "column": "amount"}, "count"],
                                     "share": True})
    assert result == {"columns": ["state", "sum_amount", "count", "sum_amount_share", "count_share"],
                      "rows": [["NY", 10150.5, 67, 0.3367, 0.335], ["TX", 10050.0, 67, 0.3333, 0.335],
                               ["CA", 9949.5, 66, 0.33, 0.33]],
                      "returned": 3, "of": 3, "matched_rows": 200}
    assert frames.run(licenses(), {"group_by": ["active"]})["rows"] == [[False, 100], [True, 100]]


def test_a_date_is_grouped_by_its_period_in_order():
    result = frames.run(licenses(), {"group_by": [{"column": "issued", "grain": "quarter"}],
                                     "measures": [{"fn": "count"}, {"fn": "max", "column": "amount", "alias": "largest"}]})
    assert result["columns"] == ["issued", "count", "largest"]
    assert [row[0] for row in result["rows"]] == ["2024-01-01", "2024-04-01", "2024-07-01", "2024-10-01"]
    by_day = frames.run(licenses(), {"group_by": [{"column": "seen", "grain": "day"}], "limit": 2})
    assert [row[0] for row in by_day["rows"]] == ["2024-01-01", "2024-01-02"] and by_day["of"] == 28
    with pytest.raises(ValueError, match="Only a date is grouped by month: state is of type text"):
        frames.run(licenses(), {"group_by": [{"column": "state", "grain": "month"}]})


@pytest.mark.parametrize("filters, matched", [
    ([{"column": "state", "values": ["CA", "TX"]}], 133),
    ([{"column": "state", "op": "not_in", "values": ["CA"]}], 134),
    ([{"column": "state", "op": "like", "values": ["c%"]}], 66),
    ([{"column": "amount", "op": "gt", "values": [297]}], 2),
    ([{"column": "amount", "op": "between", "values": ["1.5", 3]}], 2),
    ([{"column": "id", "op": "eq", "values": ["7"]}], 1),
    ([{"column": "active", "op": "eq", "values": ["true"]}], 100),
    ([{"column": "issued", "op": "gte", "values": ["2024-12-01"]}], 16),
    # A date asked of a date and time means that whole day.
    ([{"column": "seen", "op": "eq", "values": ["2024-01-02"]}], 8),
    ([{"column": "seen", "op": "lt", "values": ["2024-01-01 10:30:00"]}], 4),
    ([{"column": "state_2", "op": "is_null"}], 40),
    ([{"column": "state_2", "op": "not_null"}, {"column": "state", "op": "ne", "values": ["NY"]}], 107),
])
def test_filters_read_values_as_the_column_types_them(filters, matched):
    assert frames.run(licenses(), {"filters": filters, "measures": ["count"]})["rows"] == [[matched]]


def test_rows_are_returned_by_name_in_order_and_within_the_limit():
    result = frames.run(licenses(), {"columns": ["id", "state"], "order_by": [{"by": "id", "desc": True}], "limit": 2})
    assert result["rows"] == [[200, "NY"], [199, "TX"]] and result["of"] == 200
    assert result["note"].startswith("The first 2 of 200 rows, by the limit.")
    assert frames.run(licenses(), {"columns": ["state"], "distinct": True})["rows"] == [["TX"], ["NY"], ["CA"]]
    measured = frames.run(licenses(), {"measures": [{"fn": "quantile", "column": "amount", "q": 0.9},
                                                    {"fn": "count_distinct", "column": "state_2"},
                                                    {"fn": "mean", "column": "active"}]})
    assert measured["rows"] == [[270.15, 1, 0.5]]


@pytest.mark.parametrize("query, reason", [
    ({"group_by": ["nope"]}, "There is no column 'nope'. The columns are: id, state, amount"),
    ({"measures": [{"fn": "sum", "column": "state"}]}, "sum reads numbers: state is of type text"),
    ({"measures": [{"fn": "sum"}]}, "sum needs a column"),
    ({"measures": [{"fn": "quantile", "column": "amount"}]}, "quantile needs q"),
    ({"limit": 51}, "limit: Input should be less than or equal to 50"),
    ({"filters": [{"column": "amount", "op": "gt", "values": ["many"]}]}, "amount is a number: 'many' is not one"),
    ({"filters": [{"column": "issued", "op": "gt", "values": ["last year"]}]}, "issued is a date"),
    ({"filters": [{"column": "amount", "op": "between", "values": [1]}]}, "between on amount takes \\[low, high\\]"),
    ({"group_by": ["state"], "columns": ["id"]}, "columns and distinct belong to a query without measures"),
    ({"columns": ["id"], "order_by": [{"by": "amount"}]}, "order_by 'amount' is not an output column"),
    # A query is a shape of named parts. Nothing else is read, so no SQL and no code reaches the frame.
    ({"sql": "SELECT * FROM read_csv('/etc/passwd')"}, "sql: Extra inputs are not permitted"),
    ({"measures": [{"fn": "eval", "column": "id"}]}, "fn"),
])
def test_a_query_that_cannot_be_answered_says_what_to_change(query, reason):
    with pytest.raises(ValueError, match=reason):
        frames.run(licenses(), query)


def test_a_result_is_bounded_in_rows_bytes_and_the_length_of_a_value():
    wide = frames.frame_of(["id", "note"], [[n, "word " * 400] for n in range(5000)])
    result = frames.run(wide, {"limit": 50}, byte_limit=2000)
    assert len(json.dumps(result).encode()) <= 2000
    assert 0 < result["returned"] < 50 and result["of"] == 5000
    assert "by the size of a result" in result["note"]
    assert all(len(row[1]) == frames.CELL_CHARS and row[1].endswith("…") for row in result["rows"])
    # Fifty rows at most, however many groups there are.
    groups = frames.run(wide, {"group_by": ["id"], "limit": 50})
    assert groups["returned"] == 50 and groups["of"] == 5000 and "groups, by the limit" in groups["note"]
    columns = [f"c{n}" for n in range(400)]
    with pytest.raises(ValueError, match="Name fewer columns"):
        frames.run(frames.frame_of(columns, [["value " * 10] * 400]), {}, byte_limit=2000)


def test_a_small_answer_is_told_whole_and_a_large_one_is_not():
    assert frames.whole(frames.frame_of([{"key": "count", "label": "Count"}], [[5]]), 500) == {"columns": ["count"], "rows": [[5]]}
    assert frames.whole(licenses(31), 100_000) is None
    assert frames.whole(licenses(30), 100) is None


def test_numbers_are_rounded_and_never_not_a_number():
    frame = frames.frame_of(["x"], [[1 / 3], [float("nan")], [0.000012345], [1234567.891234]])
    assert [row[0] for row in frames.run(frame, {})["rows"]] == [0.3333, None, 0.00001234, 1234567.8912]
