"""The typed semantic query: the agent names catalog objects, the compiler checks them and writes the SQL."""

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from ihub_semantic import ossie, store
from ihub_semantic.checks import data_issues
from ihub_semantic.compiler import PlanError, compile_metric, compile_query, compile_total
from ihub_semantic.db import run_source_query
from ihub_semantic.models import normalize
from ihub_semantic.validation import validate
from ihub_semantic.yaml_io import element_doc
from ihub_semantic.runtime import execute_query
from ihub_semantic.semantic_query import MetricQuery, RowsQuery
from ihub_semantic.sources import active_source
from ihub_semantic.technical import dataset_match_stats


def run(**query):
    return execute_query(RowsQuery(**query), store.published_model())


def keys(result, column="license_id"):
    i = [c["key"] for c in result["columns"]].index(column)
    return sorted(row[i] for row in result["rows"])


def test_filter_operators_bind_values_as_parameters():
    model = store.published_model()
    pa = run(dataset="licenses", filters=[{"field": "state", "op": "eq", "values": ["PA"]}])
    assert pa["row_count"] == 29 and pa["params"] == ["PA"] and "'PA'" not in pa["sql"]
    not_pa = run(dataset="licenses", filters=[{"field": "state", "op": "ne", "values": ["PA"]}], limit=5000)
    total = run(dataset="licenses", count={})["rows"][0][0]
    assert not_pa["row_count"] == total - 29
    between = run(dataset="licenses", filters=[{"field": "license_id", "op": "between", "values": ["L-100000", "L-100900"]}])
    assert keys(between) == ["L-100231", "L-100554", "L-100555", "L-100556", "L-100877", "L-100900"]
    like = run(dataset="licenses", filters=[{"field": "license_id", "op": "like", "values": ["L-2001%"]}])
    assert keys(like) == ["L-200101", "L-200102", "L-200103"]
    empty = run(dataset="licenses", filters=[{"field": "termination_date", "op": "not_null"}], count={})
    assert empty["rows"][0][0] > 0
    with pytest.raises(PlanError, match="between needs two values"):
        compile_query(RowsQuery(dataset="licenses", filters=[{"field": "state", "op": "between", "values": ["A"]}]), model)
    with pytest.raises(PlanError, match="does not exist"):
        compile_query(RowsQuery(dataset="licenses", filters=[{"field": "missing", "values": ["x"]}]), model)


def test_related_keeps_or_drops_rows_by_existence():
    has_ah = run(dataset="licenses", filters=[{"field": "holder_key", "values": ["A9906586"]},
                                              {"field": "state", "values": ["OH"]}],
                 related=[{"relationship": "covers_product_line", "where": [{"field": "product_line", "values": ["AH"]}]}])
    assert keys(has_ah) == ["L-100231", "L-100877"]
    assert "Keep only licenses that have matching license product lines" in has_ah["steps"][-2]["text"]
    lacks = run(dataset="licenses", filters=[{"field": "holder_key", "values": ["A9906586"]},
                                             {"field": "state", "values": ["OH"]}],
                related=[{"relationship": "covers_product_line", "exists": False,
                          "where": [{"field": "product_line", "values": ["AH"]}]}])
    assert keys(lacks) == ["L-100554", "L-100555", "L-100556"]
    # Parameters are bound in the order they appear in the SQL.
    assert has_ah["params"] == ["A9906586", "OH", "AH"]


def test_include_keeps_the_grain_from_the_many_side_and_states_when_it_changes():
    enriched = run(dataset="licenses", filters=[{"field": "holder_key", "values": ["A2345678"]}],
                   include=[{"relationship": "licenses_held_by", "columns": ["name"]}])
    assert enriched["row_count"] == 3 and enriched["columns"][-1] == {"key": "r1.name", "label": "Producers › Producer name"}
    assert {row[-1] for row in enriched["rows"]} == {"Keystone Agency LLC"}
    assert enriched["steps"][-2]["use"] == "enrich" and enriched["grain"] == "each row = one published license record"

    expanded = run(dataset="producers", filters=[{"field": "holder_key", "values": ["A2345678"]}],
                   include=[{"relationship": "licenses_held_by", "columns": ["license_id"]}])
    assert expanded["row_count"] == 3 and expanded["steps"][-2]["use"] == "expand"
    assert "× each matching licenses row" in expanded["grain"]


def test_count_group_order_and_limit():
    by_state = run(dataset="licenses", count={"group_by": ["state"]}, order_by=[{"by": "state"}], limit=2)
    assert [c["key"] for c in by_state["columns"]] == ["state", "count"]
    assert by_state["row_count"] == 2
    with pytest.raises(PlanError, match="not an output column"):
        compile_query(RowsQuery(dataset="licenses", order_by=[{"by": "nope"}]), store.published_model())


def test_the_total_behind_a_limit_counts_the_same_rows_in_one_statement():
    model = store.published_model()

    def total(query):
        counted = compile_total(query, model)
        return run_source_query(counted["sql"], counted["params"], max_rows=1, dialect=counted["dialect"])["rows"][0][0]

    limited = RowsQuery(dataset="licenses", filters=[{"field": "state", "op": "ne", "values": ["PA"]}], limit=5,
                        related=[{"relationship": "covers_product_line", "where": [{"field": "product_line", "values": ["AH"]}]}],
                        order_by=[{"by": "license_id", "desc": True}])
    assert execute_query(limited, model)["row_count"] == 5
    assert total(limited) == execute_query(limited.model_copy(update={"limit": 50_000}), model)["row_count"] == 55
    # The same filters in the same order, so the same values are bound.
    assert compile_total(limited, model)["params"] == compile_query(limited, model)["params"] == ["PA", "AH"]
    # Groups, distinct rows and a metric's groups are counted as the answer would list them.
    assert total(RowsQuery(dataset="licenses", count={"group_by": ["state"]}, limit=2)) == 5
    assert total(RowsQuery(dataset="licenses", columns=["state"], distinct=True, limit=2)) == 5
    by_state = MetricQuery(metrics=["active_licenses"], dimensions=["state"], limit=3)
    assert execute_query(by_state, model)["row_count"] == 3 and total(by_state) == 5
    assert compile_metric(by_state, model)["sql"].endswith("LIMIT 3")


def test_the_total_is_written_for_sql_server_without_an_order_or_a_limit():
    model = store.published_model()
    query = RowsQuery(dataset="licenses", columns=["state"], distinct=True, limit=2, order_by=[{"by": "state", "desc": True}])
    answer, counted = compile_query(query, model, "tsql")["sql"], compile_total(query, model, "tsql")["sql"]
    assert "TOP 2" in answer and "ORDER BY" in answer
    # The datasets stay at the top, the count is 64-bit, and the derived table has neither TOP nor ORDER BY.
    assert counted.startswith("WITH [ds_licenses] AS (")
    assert counted.endswith("SELECT COUNT_BIG(*) AS [total] FROM (SELECT DISTINCT b.[state] AS [state] FROM [ds_licenses] AS b) AS answered")


def test_dataset_with_looked_up_field_and_filter():
    ah = run(dataset="license_product_lines", filters=[{"field": "product_line", "values": ["AH"]}],
             columns=["license_id"], limit=1000)
    assert "L-100231" in keys(ah) and "L-100554" not in keys(ah)
    assert ah["steps"][0]["element"] == "dataset:license_product_lines"


def test_license_product_lines_matches_the_codebook_join():
    """The dataset over PRODUCER_LOA yields the rows of the three-table join it replaced."""
    joined = active_source().query("""SELECT DISTINCT l.AGENT_AGENCY_LIC_ID_C, m.ProductLine
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE
   WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C
                AND pk.PRODUCER_IND_ID = '1001') THEN 'Agent'
   WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C
                AND pk.PRODUCER_IND_ID = '1002') THEN 'Agency' END""", max_rows=50_000)["rows"]
    rows = run(dataset="license_product_lines", limit=50_000)
    assert sorted(map(tuple, rows["rows"])) == sorted(map(tuple, joined))
    assert store.published_model().dataset_for_table("PRODUCER_LOA", raw=True) is None


def _loas(model):
    """PRODUCER_LOA and the RegEd codebook as datasets of their own. The codebook is matched on the LOA's code
    and its license's state, so the LOA carries that state as a looked-up field and both relationships stay
    between two datasets."""
    dom = model.dataset("licenses")["domain"]
    state = ('(SELECT x."LIC_JURIS_ID_C" FROM PRODUCER_LICENSES AS x '
             'WHERE x."AGENT_AGENCY_LIC_ID_C" = t."AGENT_AGENCY_LIC_ID_C")')
    for kind, body in [
        ("dataset", {"name": "loas", "label": "Lines of authority", "domain": dom, "source": "PRODUCER_LOA",
                     "row_meaning": "One line of authority of a license", "primary_key": ["loa_id"],
                     "fields": [{"name": "loa_id", "label": "LOA ID", "expression": {"sql": "LOA_ID"}},
                                {"name": "license_id", "label": "License ID", "expression": {"sql": "AGENT_AGENCY_LIC_ID_C"}},
                                {"name": "loa_code", "label": "LOA code", "expression": {"sql": "PROMPT_BUS_CODE"}},
                                {"name": "license_state", "label": "License state", "datatype": "String",
                                 "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": state}]}}]}),
        ("dataset", {"name": "loa_codes", "label": "LOA codebook", "domain": dom, "source": "RegEd_LOA_Codes_Licenses",
                     "row_meaning": "One product line of a code in a state for a producer type",
                     "fields": [{"name": "code", "label": "Code", "expression": {"sql": "RegEd_LOA_Codes"}},
                                {"name": "state", "label": "State", "expression": {"sql": "State"}},
                                {"name": "producer_type", "label": "Producer type", "expression": {"sql": "Producer_Type"}},
                                {"name": "product_line", "label": "Product line", "expression": {"sql": "ProductLine"}}]}),
        ("relationship", {"name": "loa_of_license", "label": "LOA of license", "domain": dom, "from": "loas",
                          "to": "licenses", "from_columns": ["license_id"], "to_columns": ["license_id"],
                          "cardinality": "many_to_one", "join_type": "inner"}),
        ("relationship", {"name": "loa_in_codebook", "label": "LOA in the codebook", "domain": dom, "from": "loas",
                          "to": "loa_codes", "from_columns": ["loa_code", "license_state"],
                          "to_columns": ["code", "state"], "cardinality": "many_to_many", "join_type": "inner"}),
    ]:
        model.put(kind, body["name"], normalize(kind, body))
    return model


LOA_JOIN = RowsQuery(dataset="loas", columns=["loa_id", "loa_code"], limit=50_000, include=[
    {"relationship": "loa_of_license", "columns": ["license_number"]},
    {"relationship": "loa_in_codebook", "columns": ["producer_type", "product_line"]}])


def test_a_join_keyed_by_two_datasets_is_two_relationships_from_the_one_between_them():
    """licenses JOIN loa JOIN codebook ON loa.code = codebook.code AND licenses.state = codebook.state."""
    model = _loas(store.published_model().copy())
    joined = active_source().query("""SELECT b.LOA_ID, b.PROMPT_BUS_CODE, a.LICENSE_NUMBER, c.Producer_Type, c.ProductLine
FROM PRODUCER_LICENSES a
JOIN PRODUCER_LOA b ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses c ON b.PROMPT_BUS_CODE = c.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = c.State""",
                                   max_rows=50_000)["rows"]
    rows = execute_query(LOA_JOIN, model)
    assert joined and sorted(map(tuple, rows["rows"])) == sorted(map(tuple, joined))
    assert [s["use"] for s in rows["steps"] if s["kind"] == "relationship"] == ["enrich", "expand"]
    # A filter on the looked-up state is a filter on the LOA.
    ohio = execute_query(RowsQuery(dataset="loas", filters=[{"field": "license_state", "values": ["OH"]}], count={}), model)
    direct = run_source_query("SELECT COUNT(*) FROM PRODUCER_LOA b JOIN PRODUCER_LICENSES a "
                              "ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C WHERE a.LIC_JURIS_ID_C = 'OH'")
    assert ohio["rows"][0][0] == direct["rows"][0][0] > 0


@pytest.mark.parametrize(("dialect", "lookup", "match"), [
    ("tsql", "(SELECT x.[LIC_JURIS_ID_C] FROM PRODUCER_LICENSES AS x WHERE x.[AGENT_AGENCY_LIC_ID_C] = "
             "t.[AGENT_AGENCY_LIC_ID_C]) AS [license_state]",
     "r2.[code] = b.[loa_code] AND r2.[state] = b.[license_state]"),
    ("postgres", '(SELECT x."LIC_JURIS_ID_C" FROM PRODUCER_LICENSES AS x WHERE x."AGENT_AGENCY_LIC_ID_C" = '
                 't."AGENT_AGENCY_LIC_ID_C") AS "license_state"',
     'r2."code" = b."loa_code" AND r2."state" = b."license_state"')])
def test_a_looked_up_join_key_is_written_for_each_database(dialect, lookup, match):
    sql = compile_query(LOA_JOIN, _loas(store.published_model().copy()), dialect)["sql"]
    assert lookup in sql and match in sql, sql


def test_checks_read_a_relationship_on_a_looked_up_field():
    model = _loas(store.published_model().copy())
    assert not [i for i in data_issues(model, only={"loas"}) if i["level"] == "error"]
    stats = dataset_match_stats(model, "loas", "loa_codes", [("loa_code", "code"), ("license_state", "state")])
    assert stats["observed_cardinality"] == "many_to_many" and stats["matches_per_left"]["max"] == 2
    # Declared many-to-one, the codebook's two producer types per code and state contradict it.
    wrong = normalize("relationship", {**model.relationship("loa_in_codebook"), "cardinality": "many_to_one"})
    model.put("relationship", "loa_in_codebook", wrong)
    found = [i for i in data_issues(model, only={"loa_codes"}) if i["element"] == "relationship:loa_in_codebook"]
    assert found and "several rows per key" in found[0]["message"]


def test_tsql_rendering_translates_portable_expressions_and_boolean_fields():
    model = store.published_model()
    licenses = model.dataset("licenses")
    licenses["filter"] = {"sql": "LIC_STATUS <> 'X'"}
    licenses["fields"].append({"name": "is_active", "label": "Active", "datatype": "Boolean",
                               "expression": {"sql": "IFF(LIC_STATUS IN ('A'), TRUE, FALSE)"}})
    licenses["fields"].append({"name": "active_flag", "label": "Active flag", "datatype": "Boolean",
                               "expression": {"sql": "LIC_STATUS IN ('A')"}})
    query = RowsQuery(dataset="licenses", columns=["license_id", "is_active", "active_flag"], limit=10)
    tsql = compile_query(query, model, "tsql")["sql"]
    assert tsql.startswith("WITH [ds_licenses] AS") and "SELECT TOP 10" in tsql
    assert "IIF(t.[LIC_STATUS] IN ('A'), 1, 0) AS [is_active]" in tsql
    assert "CASE WHEN t.[LIC_STATUS] IN ('A') THEN 1 WHEN NOT t.[LIC_STATUS] IN ('A') THEN 0 END AS [active_flag]" in tsql
    assert "WHERE t.[LIC_STATUS] <> 'X'" in tsql
    rows = execute_query(query, model)["rows"]
    assert all(row[1] in (0, 1) and row[2] in (0, 1) for row in rows)


def test_ask_accepts_a_typed_query_and_rejects_unknown_names():
    with TestClient(app) as client:
        ok = client.post("/api/ask", json={"query": {"dataset": "contracts",
                                                     "filters": [{"field": "holder_key", "values": ["A2345678"]}]}})
        assert ok.status_code == 200 and ok.json()["planner"] == "typed" and ok.json()["row_count"] == 2
        bad = client.post("/api/ask", json={"query": {"dataset": "contracts", "include": [
            {"relationship": "covers_product_line"}]}}).json()
        assert "does not connect Contracts" in bad["error"] and bad["element"] == "relationship:covers_product_line"
        invalid = client.post("/api/ask", json={"query": {"dataset": "contracts", "sql": "SELECT 1"}}).json()
        assert invalid["error"].startswith("Invalid semantic query")


def _status_periods(model):
    """A dataset whose rows are the distinct (state, status) pairs of the license table."""
    licenses = model.dataset("licenses")
    body = {**{k: licenses[k] for k in ("domain", "connection", "source")}, "name": "state_statuses",
            "label": "State statuses", "row_meaning": "One status seen in a state", "distinct": True,
            "primary_key": ["state", "status"], "unique_keys": [], "description": "", "ai_context": None,
            "settings": {"default_columns": []}, "filter": None,
            "fields": [f for f in licenses["fields"] if f["name"] in ("state", "status")]}
    model.put("dataset", "state_statuses", normalize("dataset", body))
    return model


def test_a_distinct_dataset_has_one_row_per_combination_of_its_fields():
    model = _status_periods(store.published_model().copy())
    direct = run_source_query("SELECT COUNT(*) FROM (SELECT DISTINCT LIC_JURIS_ID_C, LIC_STATUS FROM PRODUCER_LICENSES) AS d")
    total = run_source_query("SELECT COUNT(*) FROM PRODUCER_LICENSES")["rows"][0][0]
    count = execute_query(RowsQuery(dataset="state_statuses", count={}), model)
    assert count["rows"][0][0] == direct["rows"][0][0] < total
    assert "duplicate source rows counted once" in count["steps"][0]["text"]
    listed = execute_query(RowsQuery(dataset="state_statuses", limit=5000), model)
    assert listed["row_count"] == direct["rows"][0][0] and len(set(map(tuple, listed["rows"]))) == listed["row_count"]
    by_state = execute_query(RowsQuery(dataset="state_statuses", count={"group_by": ["state"]}), model)
    assert sum(row[-1] for row in by_state["rows"]) == direct["rows"][0][0]
    tsql = compile_query(RowsQuery(dataset="state_statuses", count={}), model, "tsql")["sql"]
    assert "SELECT DISTINCT t.[LIC_JURIS_ID_C] AS [state], t.[LIC_STATUS] AS [status] FROM PRODUCER_LICENSES AS t)" in tsql
    # The primary key over both fields holds on the distinct dataset and not on the source rows.
    issues = validate(model)
    assert not [i for i in issues if i["element"] == "dataset:state_statuses" and i["check"] == "identity"]
    plain = model.copy()
    plain.put("dataset", "state_statuses", normalize("dataset", {**model.dataset("state_statuses"), "distinct": False}))
    assert [i for i in validate(plain) if i["element"] == "dataset:state_statuses" and i["check"] == "identity"]


def test_distinct_rows_query_lists_and_counts_combinations():
    model = store.published_model()
    pairs = run_source_query("SELECT COUNT(*) FROM (SELECT DISTINCT LIC_JURIS_ID_C, LIC_STATUS FROM PRODUCER_LICENSES) AS d")
    listed = execute_query(RowsQuery(dataset="licenses", columns=["state", "status"], distinct=True, limit=5000), model)
    assert listed["row_count"] == pairs["rows"][0][0]
    counted = execute_query(RowsQuery(dataset="licenses", columns=["state", "status"], distinct=True, count={}), model)
    assert counted["rows"][0][0] == pairs["rows"][0][0]
    assert counted["steps"][-1]["text"].startswith("Count distinct combinations of License state, Status")
    grouped = execute_query(RowsQuery(dataset="licenses", columns=["status"], distinct=True,
                                      count={"group_by": ["state"]}), model)
    assert sum(row[-1] for row in grouped["rows"]) == pairs["rows"][0][0]
    tsql = compile_query(RowsQuery(dataset="licenses", columns=["state", "status"], distinct=True), model, "tsql")["sql"]
    assert "SELECT DISTINCT TOP 200" in tsql and "ORDER BY 1" in tsql


def test_distinct_survives_files_and_strict_ossie():
    model = _status_periods(store.published_model().copy())
    body = model.dataset("state_statuses")
    assert element_doc("dataset", body)["distinct"] is True
    assert "distinct" not in element_doc("dataset", model.dataset("licenses"))
    assert "distinct" not in normalize("dataset", model.dataset("licenses"))
    doc, _ = ossie.export_domain(model, body["domain"])
    imported = {(d["kind"], d["id"]): d["body"] for d in ossie.import_document(ossie.read(ossie.dump(doc)))[0]}
    assert imported[("dataset", "state_statuses")]["distinct"] is True
    assert "distinct" not in imported[("dataset", "licenses")]


def termination_dates(**filt):
    result = run(dataset="licenses", filters=[{"field": "termination_date", **filt}], columns=["termination_date"],
                 limit=5000)
    return [row[0] for row in result["rows"]], result


def test_date_filters_bind_iso_dates_and_compare_by_day():
    dates, _ = termination_dates(op="not_null")
    known = sorted(dates)
    distinct = sorted(set(known))
    low, high = distinct[len(distinct) // 4], distinct[3 * len(distinct) // 4]
    inside, result = termination_dates(op="between", values=[low, high])
    assert inside and all(low <= d <= high for d in inside) and result["params"] == [low, high]
    assert sorted(inside) == [d for d in known if low <= d <= high]
    # Reversed bounds are put in order and the interpretation says so.
    swapped, result = termination_dates(op="between", values=[high, low])
    assert sorted(swapped) == sorted(inside) and "reverse order" in result["steps"][1]["text"]
    for op, keep in (("gt", lambda d: d > low), ("gte", lambda d: d >= low), ("lt", lambda d: d < low),
                     ("lte", lambda d: d <= low)):
        assert sorted(termination_dates(op=op, values=[low])[0]) == [d for d in known if keep(d)], op
    with pytest.raises(PlanError, match=r"Termination date: expected a date as YYYY-MM-DD, got '1st September 2025'"):
        termination_dates(op="gte", values=["1st September 2025"])
    with pytest.raises(PlanError, match="expected a date"):
        termination_dates(op="eq", values=["2025-02-30"])


def date_time_model():
    model = store.published_model().copy()
    ds = model.dataset("licenses")
    for f in ds["fields"]:
        if f["name"] == "termination_date":
            f["datatype"] = "DateTime"
    ds["fields"].append({"name": "row_count", "label": "Row count", "expression": {"sql": "1"}, "datatype": "Integer"})
    return model


def test_a_date_on_a_date_time_field_covers_the_whole_day():
    model = date_time_model()
    sql = compile_query(RowsQuery(dataset="licenses", filters=[
        {"field": "termination_date", "op": "between", "values": ["2025-09-01", "2025-12-31"]}]), model, "sqlite")
    assert sql["params"] == ["2025-09-01", "2026-01-01"] and ">= ?" in sql["sql"] and "< ?" in sql["sql"]
    on = compile_query(RowsQuery(dataset="licenses", filters=[
        {"field": "termination_date", "op": "eq", "values": ["2025-09-01"]}]), model, "sqlite")
    assert on["params"] == ["2025-09-01", "2025-09-02"]
    upto = compile_query(RowsQuery(dataset="licenses", filters=[
        {"field": "termination_date", "op": "lte", "values": ["2025-09-01"]}]), model, "sqlite")
    assert upto["params"] == ["2025-09-02"] and "< ?" in upto["sql"]
    exact = compile_query(RowsQuery(dataset="licenses", filters=[
        {"field": "termination_date", "op": "gte", "values": ["2025-09-01T08:30:00"]}]), model, "sqlite")
    assert exact["params"] == ["2025-09-01 08:30:00"]
    # SQL Server compares typed parameters with the column.
    tsql = compile_query(RowsQuery(dataset="licenses", filters=[
        {"field": "termination_date", "op": "between", "values": ["2025-09-01", "2025-12-31"]}]), model, "tsql")
    assert "CAST(? AS DATETIME2)" in tsql["sql"]


def test_numbers_and_booleans_are_checked_against_the_field_type():
    model = date_time_model()
    sql = compile_query(RowsQuery(dataset="licenses", filters=[{"field": "row_count", "op": "gt", "values": ["3"]}]),
                        model, "tsql")
    assert sql["params"] == [3] and "CAST(? AS BIGINT)" in sql["sql"]
    with pytest.raises(PlanError, match="Row count: expected a whole number, got 2.5"):
        compile_query(RowsQuery(dataset="licenses", filters=[{"field": "row_count", "op": "eq", "values": [2.5]}]), model)
    with pytest.raises(PlanError, match="expected a number, got 'many'"):
        compile_query(RowsQuery(dataset="licenses", filters=[{"field": "row_count", "op": "lt", "values": ["many"]}]), model)
