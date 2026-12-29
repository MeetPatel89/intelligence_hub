"""Data checks read a bounded number of rows and never pass silently on the rows they skip (docs/scale.md, B-3).

They run on the generated `tiny` schema in SQLite and, with CATALOG_TEST_SCALE_DSN set, on SQL Server against a
database where `tools/scale_source.py build` has created the schema (every profile has the same row-bearing tables).
"""
import os
import re

import pytest
import sqlalchemy as sa

from ihub_semantic import checks, db, scale_fixture as sf, technical
from ihub_semantic.compiler import q
from ihub_semantic.extract import discovered_dataset
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.sources import AzureSqlSource, SQLiteSource

# The fixture's parents repeat one CODE in a hundred, and some children point at no parent.
REPEATED_CODES = sf.PARENT_ROWS // 100


@pytest.fixture(scope="module", params=["sqlite", "azure-sql"])
def prepared(request, tmp_path_factory):
    cache_dir = tmp_path_factory.mktemp(f"checks-{request.param}")
    if request.param == "sqlite":
        found = SQLiteSource(sf.cached_sqlite("tiny"), "local", cache_dir=cache_dir)
    else:
        dsn = os.environ.get("CATALOG_TEST_SCALE_DSN")
        if not dsn:
            pytest.skip("Set CATALOG_TEST_SCALE_DSN to run the data checks on SQL Server")
        os.environ.update(CATALOG_AZURE_AUTH="dsn", CATALOG_SOURCE_DSN=dsn)
        found = AzureSqlSource("blank", os.environ.get("CATALOG_TEST_SCALE_SCHEMA", "dbo"), cache_dir=cache_dir)
    found.refresh()
    return found


@pytest.fixture()
def source(prepared, monkeypatch):
    monkeypatch.setattr(db, "active_source", lambda: prepared)
    monkeypatch.setattr(technical, "active_source", lambda: prepared)
    return prepared


def statements(source):
    """The data reads sent to the source from now on: SELECTs of the row-bearing tables, not reflection."""
    seen = []
    sa.event.listen(source.reader, "before_cursor_execute", lambda *a: seen.append(a[2].lower()))
    return seen


def reads(sent):
    return [s for s in sent if s.lstrip().startswith("select") and "rows_" in s]


def bounded(statement: str, rows: int | None = None) -> bool:
    """The statement reads a limited prefix: LIMIT on SQLite, TOP on SQL Server."""
    found = re.findall(r"\b(?:limit|top) \(?(\d+)", statement)
    return bool(found) and (rows is None or str(rows) in found)


def dataset(table: str, **changes) -> dict:
    found = db.source_table(table)
    return normalize("dataset", {**discovered_dataset(found, sf.DOMAIN), **changes})


def model(*datasets, relationships=(), mappings=()) -> Model:
    return Model({"dataset": {d["name"]: d for d in datasets},
                  "relationship": {r["name"]: normalize("relationship", r) for r in relationships},
                  "value_mapping": {m["name"]: normalize("value_mapping", m) for m in mappings},
                  "domain": {sf.DOMAIN: normalize("domain", {"name": sf.DOMAIN, "label": "Scale"})}})


def relationship(name, left, right, column, cardinality):
    return {"name": name, "label": name, "domain": sf.DOMAIN, "from": left["name"], "to": right["name"],
            "from_columns": [column], "to_columns": [column], "cardinality": cardinality}


# The oracle counts the matches of every left row with a correlated subquery, the cost B-3 removed from the
# product. It is the test's own arithmetic, so it is given the longest time a source statement may have and not
# the time an answer has (5 s by default, which a slower machine passed).
ORACLE_TIMEOUT_S = 60


def correlated_match_stats(left_from, right_from, pairs):
    """The statements match_stats sent before B-3: a correlated count per left row. The oracle."""
    lcols = ", ".join(q(a) for a, _ in pairs)
    rcols = ", ".join(q(b) for _, b in pairs)
    on = " AND ".join(f"r.{q(b)} = l.{q(a)}" for a, b in pairs)
    left_max = db.run_source_query(
        f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) n FROM {left_from} AS s GROUP BY {lcols}) AS g",
        timeout_s=ORACLE_TIMEOUT_S)["rows"][0][0]
    right_max = db.run_source_query(
        f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) n FROM {right_from} AS s GROUP BY {rcols}) AS g",
        timeout_s=ORACLE_TIMEOUT_S)["rows"][0][0]
    total, unmatched, mn, mx, avg = db.run_source_query(
        f"""SELECT COUNT(*), SUM(CASE WHEN m = 0 THEN 1 ELSE 0 END), MIN(m), MAX(m), AVG(CAST(m AS FLOAT)) FROM (
              SELECT (SELECT COUNT(*) FROM {right_from} AS r WHERE {on}) AS m FROM {left_from} AS l) AS per_row""",
        timeout_s=ORACLE_TIMEOUT_S)["rows"][0]
    return {"left_rows": total, "unmatched_left": unmatched or 0, "matches_per_left": {"min": mn, "max": mx,
            "avg": round(avg or 0, 2)}, "left_key_unique": left_max <= 1, "right_key_unique": right_max <= 1}


@pytest.mark.parametrize("left, right, pairs", [
    (sf.CHILD, sf.PARENT, [("PARENT_ID", "PARENT_ID")]),
    (sf.PARENT, sf.CHILD, [("PARENT_ID", "PARENT_ID")]),
    (sf.CHILD, sf.PARENT, [("PARENT_ID", "PARENT_ID"), ("STATUS", "STATUS")]),
    (sf.PARENT, sf.PARENT, [("CODE", "CODE")]),
])
def test_match_stats_agree_with_the_correlated_oracle(source, left, right, pairs):
    found = technical.match_stats(q(left), q(right), pairs)
    expected = correlated_match_stats(q(left), q(right), pairs)
    assert {k: found[k] for k in expected} == expected
    assert not found["left_truncated"] and not found["right_truncated"]


def test_match_stats_read_each_side_up_to_the_limit_without_a_correlated_count(source):
    sent = statements(source)
    found = technical.table_match_stats(sf.CHILD, sf.PARENT, [("PARENT_ID", "PARENT_ID")], max_rows=500)
    assert (found["left_rows"], found["left_truncated"], found["right_truncated"]) == (500, True, True)
    assert found["rows_limit"] == 500 and found["right_rows"] == 500
    assert len(reads(sent)) == 3 and all(bounded(s, 500) for s in reads(sent))
    assert not any("(select count(*) from" in s for s in sent)


def test_a_measurement_is_kept_for_a_reading_and_asked_again_on_request(source, monkeypatch):
    sides, pairs = (q(sf.CHILD), q(sf.PARENT)), [("PARENT_ID", "PARENT_ID")]
    source.saved().clear_results()
    sent = statements(source)
    first = technical.match_stats(*sides, pairs, 700, reuse=True)
    assert len(reads(sent)) == 3 and "measured_at" not in first
    # A reading takes what the source answered, and says when that was.
    again = technical.match_stats(*sides, pairs, 700, reuse=True)
    assert len(reads(sent)) == 3 and again.pop("measured_at") and again == first
    # Another row limit, and another key, are other statements.
    technical.match_stats(*sides, pairs, 800, reuse=True)
    technical.match_stats(*sides, [("PARENT_ID", "PARENT_ID"), ("STATUS", "STATUS")], 700, reuse=True)
    assert len(reads(sent)) == 9
    # Measuring on request asks the source, and a reading after it takes that answer.
    asked = technical.match_stats(*sides, pairs, 700)
    assert len(reads(sent)) == 12 and asked == first
    # An answer older than the limit is not taken, and with a limit of 0 nothing is kept or taken.
    now = technical.time.time()
    monkeypatch.setattr(technical.time, "time", lambda: now + technical.config.MEASURE_MAX_AGE_S + 1)
    assert "measured_at" not in technical.match_stats(*sides, pairs, 700, reuse=True) and len(reads(sent)) == 15
    monkeypatch.setattr(technical.config, "MEASURE_MAX_AGE_S", 0)
    assert "measured_at" not in technical.match_stats(*sides, pairs, 700, reuse=True) and len(reads(sent)) == 18


def test_a_refusal_of_the_source_is_kept_like_its_figures(source, monkeypatch):
    sides, pairs = (q(sf.CHILD), q(sf.PARENT)), [("STATUS", "STATUS")]
    source.saved().clear_results()
    measure, asked = technical._match_stats, []

    def refusing(*args):
        asked.append(args)
        raise db.QueryRejected("Query exceeded the 5s time budget")

    monkeypatch.setattr(technical, "_match_stats", refusing)
    for _ in range(2):  # a reading does not ask a source that has just refused
        with pytest.raises(db.QueryRejected, match="exceeded the 5s time budget"):
            technical.match_stats(*sides, pairs, 700, reuse=True)
    assert len(asked) == 1
    with pytest.raises(db.QueryRejected):  # on request it is asked again
        technical.match_stats(*sides, pairs, 700)
    assert len(asked) == 2
    monkeypatch.setattr(technical, "_match_stats", measure)
    answered = technical.match_stats(*sides, pairs, 700)
    assert technical.match_stats(*sides, pairs, 700, reuse=True)["measured_at"] and answered["rows_limit"] == 700


def test_a_duplicate_key_is_an_error_and_a_truncated_clean_read_says_what_it_checked(source):
    parents = dataset(sf.PARENT, primary_key=["code"])
    found = checks.data_issues(model(parents))
    assert [(i["level"], i["check"]) for i in found] == [("error", "identity")]
    assert f"{REPEATED_CODES} duplicated key(s)" in found[0]["message"] and "first" not in found[0]["message"]

    # The repeats start at row PARENT_ROWS - REPEATED_CODES + 1, past a read of the first 1,000 rows.
    found = checks.data_issues(model(parents), rows=1_000)
    assert [(i["level"], i["check"]) for i in found] == [("info", "data")]
    assert "first 1,000 rows" in found[0]["message"]


def test_unmapped_values_name_the_rows_they_were_found_in(source):
    mapping = {"name": "status", "label": "Status", "domain": sf.DOMAIN,
               "values": [{"value": "A", "label": "Active"}, {"value": "I", "label": "Inactive"}]}
    parents = dataset(sf.PARENT)
    parents["fields"] = [{**f, "value_mapping": "status"} if f["name"] == "status" else f for f in parents["fields"]]
    whole = checks.data_issues(model(parents, mappings=[mapping]))
    assert [(i["level"], i["check"]) for i in whole] == [("warning", "values")] and "X (" in whole[0]["message"]
    first = checks.data_issues(model(parents, mappings=[mapping]), rows=1_000)
    assert [(i["level"], i["check"]) for i in first] == [("warning", "values"), ("info", "data")]
    assert "in the first 1,000 rows" in first[0]["message"]


def test_declared_cardinality_is_checked_on_the_rows_read(source):
    parents, children = dataset(sf.PARENT), dataset(sf.CHILD)
    to_parent = relationship("child_parent", children, parents, "parent_id", "many_to_one")
    to_child = relationship("parent_child", parents, children, "parent_id", "many_to_one")
    whole = checks.data_issues(model(parents, children, relationships=[to_parent]))
    assert [i for i in whole if i["check"] == "cardinality"] == []
    capped = checks.data_issues(model(parents, children, relationships=[to_parent]), rows=1_000)
    assert [(i["element"], i["level"]) for i in capped if i["check"] == "cardinality"] == [
        ("relationship:child_parent", "info")]
    wrong = checks.data_issues(model(parents, children, relationships=[to_child]))
    assert [(i["level"], i["check"]) for i in wrong if i["element"] == "relationship:parent_child"] == [
        ("error", "cardinality")]
    loose = {**to_parent, "name": "loose", "cardinality": "many_to_many"}
    keyless = dataset(sf.PARENT, primary_key=[]), dataset(sf.CHILD, primary_key=[])
    sent = statements(source)
    assert checks.data_issues(model(*keyless, relationships=[loose])) == []
    assert not reads(sent)  # nothing the data could contradict, so nothing is read


def test_every_data_check_statement_reads_a_bounded_prefix(source):
    parents, children = dataset(sf.PARENT, primary_key=["code"]), dataset(sf.CHILD)
    sent = statements(source)
    checks.data_issues(model(parents, children,
                             relationships=[relationship("r", children, parents, "parent_id", "many_to_one")]))
    assert reads(sent) and all(bounded(s) for s in reads(sent))


def test_profile_and_key_check_read_a_bounded_prefix_and_say_so(source):
    """D-13: the Profile button and the key check cost what their row limit allows, whatever the table's size."""
    child = dataset(sf.CHILD)
    sent = statements(source)
    whole = technical.profile("PARENT_ID", table=sf.CHILD)
    assert whole["rows"] == sf.CHILD_ROWS and not whole["truncated"]
    cut = technical.profile("PARENT_ID", table=sf.CHILD, max_rows=1_000)
    assert (cut["rows"], cut["rows_limit"], cut["truncated"]) == (1_000, 1_000, True)
    assert cut["distinct"] <= 1_000 and sum(v["count"] for v in cut["top_values"]) <= 1_000
    key = technical.key_check(child, ["parent_id"], max_rows=1_000)
    assert (key["rows"], key["truncated"], key["rows_limit"]) == (1_000, True, 1_000)
    full = technical.key_check(dataset(sf.PARENT), ["parent_id"])
    assert full["unique"] and not full["truncated"] and full["rows"] == sf.PARENT_ROWS
    technical.sample_values("PARENT_ID", table=sf.CHILD)
    assert reads(sent) and all(bounded(s) for s in reads(sent))
