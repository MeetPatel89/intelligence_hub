"""The typed semantic query: the agent names catalog objects, the compiler checks them and writes the SQL."""

from collections import Counter

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from ihub_semantic import ossie, store
from ihub_semantic.checks import data_issues, plan
from ihub_semantic.compiler import PlanError, compile_metric, compile_query, compile_total
from ihub_semantic.db import run_source_query
from ihub_semantic.models import normalize
from ihub_semantic.validation import validate
from ihub_semantic.yaml_io import element_doc
from ihub_semantic.runtime import execute_query
from ihub_semantic.semantic_query import MetricQuery, RowsQuery
from ihub_semantic.sources import active_source
from ihub_semantic.technical import dataset_match_stats, key_check, profile, sample_values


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


def held_by_home_state(distinct_holders=False):
    """Licenses by their producer's home state, counted here from the two datasets read apart."""
    licenses = run(dataset="licenses", columns=["license_id", "holder_key"], limit=50_000)["rows"]
    home = dict(run(dataset="producers", columns=["holder_key", "home_state"], limit=50_000)["rows"])
    holders = {holder for _, holder in licenses} if distinct_holders else [holder for _, holder in licenses]
    return dict(Counter(home.get(holder) for holder in holders))


def test_a_count_is_grouped_by_a_field_across_a_relationship_that_keeps_one_row():
    model = store.published_model()
    expected = held_by_home_state()
    total = run(dataset="licenses", count={})["rows"][0][0]
    # What a model wrote for "licenses by the producer's home state": the relationship, then the field.
    by_home = run(dataset="licenses", count={"group_by": ["licenses_held_by.home_state"]}, limit=5000)
    assert by_home["columns"] == [{"key": "home_state", "label": "Producers › Home state"}, {"key": "count", "label": "Count"}]
    assert dict(by_home["rows"]) == expected and sum(expected.values()) == total and len(expected) > 1
    assert by_home["sql"].count("JOIN") == 1 and 'LEFT JOIN "ds_producers" AS r1' in by_home["sql"]
    assert [s["use"] for s in by_home["steps"] if s["kind"] == "relationship"] == ["enrich"]
    assert by_home["grain"] == "one row per Producers › Home state"
    # The dataset's name says the same when one relationship reaches it, and the largest groups still come first.
    by_dataset = run(dataset="licenses", count={"group_by": ["producers.home_state"]}, limit=5000)
    assert by_dataset["rows"] == by_home["rows"] and by_dataset["sql"] == by_home["sql"]
    assert [row[1] for row in by_home["rows"]] == sorted(expected.values(), reverse=True)
    # Its own fields and a related one together; a name both datasets have is told apart by the relationship.
    both = run(dataset="licenses", count={"group_by": ["licenses.state", "licenses_held_by.home_state"]}, limit=5000)
    assert [c["key"] for c in both["columns"]] == ["state", "home_state", "count"]
    assert sum(row[2] for row in both["rows"]) == total
    same = run(dataset="licenses", count={"group_by": ["holder_key", "licenses_held_by.holder_key"]}, limit=5000)
    assert [c["key"] for c in same["columns"]] == ["holder_key", "licenses_held_by.holder_key", "count"]
    # An include of the relationship and a group across it read its rows once.
    shared = run(dataset="licenses", include=[{"relationship": "licenses_held_by"}], limit=5000,
                 count={"group_by": ["licenses_held_by.home_state"]})
    assert shared["sql"].count("JOIN") == 1 and dict(shared["rows"]) == expected
    # Distinct rows are counted after the related field is read for each of them.
    holders = run(dataset="licenses", columns=["holder_key"], distinct=True, limit=5000,
                  count={"group_by": ["licenses_held_by.home_state"]})
    assert dict(holders["rows"]) == held_by_home_state(distinct_holders=True) != expected
    # The count of the groups, and the same statement for SQL Server.
    counted = compile_total(RowsQuery(dataset="licenses", count={"group_by": ["licenses_held_by.home_state"]}, limit=2), model)
    assert run_source_query(counted["sql"], counted["params"], max_rows=1, dialect=counted["dialect"])["rows"][0][0] == len(expected)
    tsql = compile_query(RowsQuery(dataset="licenses", count={"group_by": ["licenses_held_by.home_state"]}), model, "tsql")["sql"]
    assert "LEFT JOIN [ds_producers] AS r1 ON r1.[holder_key] = b.[holder_key]" in tsql and "GROUP BY r1.[home_state]" in tsql
    # A statement that names no related field is the statement it was.
    assert "JOIN" not in run(dataset="licenses", count={"group_by": ["state"]})["sql"]


def test_a_group_across_a_relationship_that_repeats_rows_or_could_be_two_is_refused():
    model = store.published_model()

    def refused(group, catalog=model):
        with pytest.raises(PlanError) as refusal:
            compile_query(RowsQuery(dataset="licenses", count={"group_by": [group]}), catalog)
        return str(refusal.value)

    # A license has several product lines: joining them would count it once for each.
    assert "can match several rows of License product lines for one row of Licenses" in refused("covers_product_line.product_line")
    assert "Use `related` to keep rows by a match" in refused("covers_product_line.product_line")
    assert "license_product_lines is not reached from Licenses along a many-to-one relationship. Use `related`" in refused(
        "license_product_lines.product_line")
    assert refused("contracts_held_by.status") == "Group by contracts_held_by.status: relationship 'Contract held by producer' does not connect Licenses"
    assert refused("licenses_held_by.nope") == "Group by: field 'nope' does not exist in Producers"
    assert refused("nowhere.state") == "Group by: field 'nowhere.state' does not exist in Licenses"
    # Two relationships to one dataset: the dataset's name does not say which, so the plan must.
    two = model.copy()
    two.put("relationship", "licenses_written_by", {**model.relationship("licenses_held_by"), "name": "licenses_written_by",
                                                    "label": "License written by producer"})
    assert refused("producers.home_state", two) == (
        "Group by producers.home_state: 2 relationships reach producers from Licenses. Name the one meant: "
        "licenses_held_by.home_state or licenses_written_by.home_state")
    named = execute_query(RowsQuery(dataset="licenses", count={"group_by": ["licenses_written_by.home_state"]}), two)
    assert dict(named["rows"]) == held_by_home_state()
    with pytest.raises(PlanError, match="2 relationships reach producers"):
        compile_metric(MetricQuery(metrics=["active_licenses"], dimensions=["producers.home_state"]), two)


def test_an_order_is_the_first_order_and_names_a_column_as_the_plan_wrote_it():
    model = store.published_model()
    counts = dict(run(dataset="licenses", count={"group_by": ["state"]})["rows"])
    # An order the query says comes before the count: it was only a tie-breaker behind it.
    by_state = run(dataset="licenses", count={"group_by": ["state"]}, order_by=[{"by": "state"}])
    assert [row[0] for row in by_state["rows"]] == sorted(counts) != sorted(counts, key=counts.get, reverse=True)
    assert 'ORDER BY "state"' in by_state["sql"] and "DESC" not in by_state["sql"]
    fewest = run(dataset="licenses", count={"group_by": ["state"]}, order_by=[{"by": "count"}, {"by": "licenses.state", "desc": True}])
    assert [row[1] for row in fewest["rows"]] == sorted(counts.values())
    # A related group by any of the names a plan has for it.
    for by in ("home_state", "licenses_held_by.home_state", "producers.home_state"):
        ordered = run(dataset="licenses", count={"group_by": ["licenses_held_by.home_state"]}, order_by=[{"by": by, "desc": True}])
        states = [row[0] for row in ordered["rows"] if row[0] is not None]
        assert states == sorted(states, reverse=True) and len(states) > 1
    # An included column: its key is the join's alias, which a plan cannot know.
    for by in ("r1.name", "licenses_held_by.name", "producers.name", "name"):
        listed = run(dataset="licenses", include=[{"relationship": "licenses_held_by", "columns": ["name"]}],
                     order_by=[{"by": by}, {"by": "licenses.license_id"}], limit=5000)
        shown = [row[-1] for row in listed["rows"] if row[-1] is not None]
        assert shown == sorted(shown) and len(set(shown)) > 1
    # A name two columns answer to is refused, and so is one none does, with the columns there are.
    with pytest.raises(PlanError, match="Order by 'holder_key' could be r1.holder_key or r2.holder_key"):
        compile_query(RowsQuery(dataset="licenses", columns=["license_id"], order_by=[{"by": "holder_key"}], include=[
            {"relationship": "licenses_held_by", "columns": ["holder_key"]},
            {"relationship": "licenses_held_by", "columns": ["holder_key"]}]), model)
    with pytest.raises(PlanError, match=r"Order by 'nope' is not an output column \(state, count\)"):
        compile_query(RowsQuery(dataset="licenses", count={"group_by": ["state"]}, order_by=[{"by": "nope"}]), model)
    wide = model.copy()
    wide.dataset("licenses")["settings"]["default_columns"] = []
    wide.dataset("licenses")["fields"] += [{"name": f"extra_{n}", "label": f"Extra {n}", "expression": {"sql": "STATE"}}
                                           for n in range(20)]
    with pytest.raises(PlanError, match=r"\(license_id, .*, extra_4 and 15 more\)$"):
        compile_query(RowsQuery(dataset="licenses", order_by=[{"by": "nope"}]), wide)


def test_metric_dimensions_and_orders_read_the_same_names():
    model = store.published_model()

    def measured(**query):
        return execute_query(MetricQuery(metrics=["active_licenses"], limit=5000, **query), model)

    by_dataset = measured(dimensions=["producers.home_state"])
    by_relationship = measured(dimensions=["licenses_held_by.home_state"])
    assert by_relationship["rows"] == by_dataset["rows"] and by_relationship["sql"] == by_dataset["sql"]
    assert [c["key"] for c in by_relationship["columns"]] == ["home_state", "active_licenses"]
    assert measured(dimensions=["licenses.state"])["rows"] == measured(dimensions=["state"])["rows"]
    # Two dimensions of one name are told apart, as groups are.
    keys = [c["key"] for c in measured(dimensions=["holder_key", "producers.holder_key"])["columns"]]
    assert keys == ["holder_key", "licenses_held_by.holder_key", "active_licenses"]
    # An order names a dimension as it was written, a dated one without its grain, a metric by its own name.
    for by in ("producers.home_state", "licenses_held_by.home_state", "home_state"):
        ordered = measured(dimensions=["producers.home_state"], order_by=[{"by": by, "desc": True}])
        states = [row[0] for row in ordered["rows"] if row[0] is not None]
        assert states == sorted(states, reverse=True) and len(states) > 1
    by_month = compile_metric(MetricQuery(metrics=["active_licenses"], dimensions=[{"field": "termination_date", "grain": "month"}],
                                          order_by=[{"by": "termination_date"}]), model, "tsql")
    assert [c["key"] for c in by_month["columns"]] == ["termination_date_month", "active_licenses"]
    assert by_month["sql"].endswith("DATETRUNC(MONTH, b.[termination_date]) ASC")  # SQL Server orders by the expression
    renamed = execute_query(MetricQuery(metrics=[{"metric": "active_licenses", "alias": "active"}], dimensions=["state"],
                                        order_by=[{"by": "active_licenses", "desc": True}]), model)
    assert [row[1] for row in renamed["rows"]] == sorted((row[1] for row in renamed["rows"]), reverse=True)
    with pytest.raises(PlanError, match=r"Order by 'nope' is not an output column \(state, active\)"):
        compile_metric(MetricQuery(metrics=[{"metric": "active_licenses", "alias": "active"}], dimensions=["state"],
                                   order_by=[{"by": "nope"}]), model)


def test_a_field_written_with_its_dataset_or_relationship_is_read_as_the_field():
    model = store.published_model()
    bare = run(dataset="licenses", columns=["license_id", "state"], filters=[{"field": "state", "values": ["OH"]}],
               related=[{"relationship": "covers_product_line", "where": [{"field": "product_line", "values": ["AH"]}]}],
               include=[{"relationship": "licenses_held_by", "columns": ["name"], "where": [{"field": "home_state", "values": ["OH"]}]}])
    assert bare["row_count"] > 0
    # The catalog writes a field as dataset.field, and a model that was shown it writes it back.
    for step in ("license_product_lines", "covers_product_line"):
        for held in ("producers", "licenses_held_by"):
            query = RowsQuery(dataset="licenses", columns=["license_id", "licenses.state"],
                              filters=[{"field": "licenses.state", "values": ["OH"]}],
                              related=[{"relationship": "covers_product_line",
                                        "where": [{"field": f"{step}.product_line", "values": ["AH"]}]}],
                              include=[{"relationship": "licenses_held_by", "columns": [f"{held}.name"],
                                        "where": [{"field": f"{held}.home_state", "values": ["OH"]}]}])
            written = execute_query(query, model)
            assert (written["sql"], written["rows"], written["steps"]) == (bare["sql"], bare["rows"], bare["steps"])
            # The query itself now holds the bare names, for everything that reads it after.
            assert (query.filters[0].field, query.columns, query.related[0].where[0].field, query.include[0].columns,
                    query.include[0].where[0].field) == ("state", ["license_id", "state"], "product_line", ["name"], "home_state")
    measured = MetricQuery(metrics=["active_licenses"], filters=[{"field": "licenses.state", "values": ["OH"]}],
                           related=[{"relationship": "covers_product_line",
                                     "where": [{"field": "license_product_lines.product_line", "values": ["AH"]}]}])
    assert execute_query(measured, model)["rows"][0][0] > 0 and measured.filters[0].field == "state"
    # A qualifier that is not the dataset the filter is on is still refused, and names the field as written.
    with pytest.raises(PlanError, match="Filter: field 'producers.home_state' does not exist in Licenses"):
        compile_query(RowsQuery(dataset="licenses", filters=[{"field": "producers.home_state", "values": ["OH"]}]), model)
    with pytest.raises(PlanError, match="Related filter: field 'licenses.state' does not exist in License product lines"):
        compile_query(RowsQuery(dataset="licenses", related=[{"relationship": "covers_product_line", "where": [
            {"field": "licenses.state", "values": ["OH"]}]}]), model)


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
    and its license's state, so the LOA carries that state as a lookup field and both relationships stay between
    two datasets."""
    dom = model.dataset("licenses")["domain"]
    for kind, body in [
        ("dataset", {"name": "loas", "label": "Lines of authority", "domain": dom, "source": "PRODUCER_LOA",
                     "row_meaning": "One line of authority of a license", "primary_key": ["loa_id"],
                     "fields": [{"name": "loa_id", "label": "LOA ID", "expression": {"sql": "LOA_ID"}},
                                {"name": "license_id", "label": "License ID", "expression": {"sql": "AGENT_AGENCY_LIC_ID_C"}},
                                {"name": "loa_code", "label": "LOA code", "expression": {"sql": "PROMPT_BUS_CODE"}},
                                {"name": "license_state", "label": "License state", "datatype": "String",
                                 "lookup": {"via": ["loa_of_license"], "field": "state"}},
                                {"name": "holder_name", "label": "Holder name", "datatype": "String",
                                 "lookup": {"via": ["loa_of_license", "licenses_held_by"], "field": "name"}}]}),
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


def _changed(model, dataset, **fields):
    """The model with fields of a dataset replaced or added."""
    body = model.dataset(dataset)
    kept = [f for f in body["fields"] if f["name"] not in fields]
    model.put("dataset", dataset, normalize("dataset", {**body, "fields": [*kept, *({"name": n, **f} for n, f in fields.items())]}))
    return model


def _rows(sql):
    return sorted(map(tuple, active_source().query(sql, max_rows=50_000)["rows"]), key=repr)


def _answer(model, **query):
    return sorted(map(tuple, execute_query(RowsQuery(limit=50_000, **query), model)["rows"]), key=repr)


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
    # A filter on the lookup field is a filter on the LOA, and so is a group by it.
    ohio = execute_query(RowsQuery(dataset="loas", filters=[{"field": "license_state", "values": ["OH"]}], count={}), model)
    direct = run_source_query("SELECT COUNT(*) FROM PRODUCER_LOA b JOIN PRODUCER_LICENSES a "
                              "ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C WHERE a.LIC_JURIS_ID_C = 'OH'")
    assert ohio["rows"][0][0] == direct["rows"][0][0] > 0
    by_state = execute_query(RowsQuery(dataset="loas", count={"group_by": ["license_state"]}, limit=5000), model)
    assert sorted(map(tuple, by_state["rows"]), key=repr) == _rows(
        "SELECT a.LIC_JURIS_ID_C, COUNT(*) FROM PRODUCER_LOA b LEFT JOIN PRODUCER_LICENSES a "
        "ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C GROUP BY a.LIC_JURIS_ID_C")


def test_a_lookup_reads_through_a_chain_and_keeps_one_row_per_row():
    model = _loas(store.published_model().copy())
    assert _answer(model, dataset="loas", columns=["loa_id", "license_state", "holder_name"]) == _rows(
        """SELECT b.LOA_ID, a.LIC_JURIS_ID_C, p.PRODUCER_NAME FROM PRODUCER_LOA b
LEFT JOIN PRODUCER_LICENSES a ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
LEFT JOIN PRODUCERS p ON p.PRODUCER_USERID_C = a.PRODUCER_USERID_C""")
    total = run_source_query("SELECT COUNT(*) FROM PRODUCER_LOA")["rows"][0][0]
    assert execute_query(RowsQuery(dataset="loas", count={}), model)["rows"][0][0] == total
    # The two lookups start along the same relationship and share its join.
    sql = compile_query(RowsQuery(dataset="loas", columns=["license_state", "holder_name"]), model)["sql"]
    assert sql.count("LEFT JOIN") == 2 and sql.count("FROM PRODUCER_LICENSES AS t") == 1
    # Each joined dataset is read for the fields the lookups need: its key, the next key, the field read.
    assert ('LEFT JOIN (SELECT t."AGENT_AGENCY_LIC_ID_C" AS "license_id", t."LIC_JURIS_ID_C" AS "state", '
            't."PRODUCER_USERID_C" AS "holder_key" FROM PRODUCER_LICENSES AS t) AS l1 '
            'ON l1."license_id" = t."AGENT_AGENCY_LIC_ID_C"') in sql
    assert ('LEFT JOIN (SELECT t."PRODUCER_USERID_C" AS "holder_key", t."PRODUCER_NAME" AS "name" FROM PRODUCERS AS t) '
            'AS l2 ON l2."holder_key" = l1."holder_key"') in sql


def test_only_the_lookups_a_query_uses_are_joined():
    model = _loas(store.published_model().copy())
    plain = compile_query(RowsQuery(dataset="loas", columns=["loa_id", "loa_code"]), model)["sql"]
    assert "JOIN" not in plain and "license_state" not in plain
    assert '"ds_loas" AS (SELECT t."LOA_ID" AS "loa_id", t."AGENT_AGENCY_LIC_ID_C" AS "license_id", ' \
           't."PROMPT_BUS_CODE" AS "loa_code" FROM PRODUCER_LOA AS t)' in plain
    one = compile_query(RowsQuery(dataset="loas", columns=["loa_id"],
                                  filters=[{"field": "license_state", "values": ["OH"]}]), model)["sql"]
    assert one.count("LEFT JOIN") == 1 and "PRODUCERS" not in one
    # Reached from another dataset, loas is read for the fields that query names: no lookup, no join.
    other = compile_query(RowsQuery(dataset="licenses", columns=["license_id"], include=[
        {"relationship": "loa_of_license", "columns": ["loa_code"]}]), model)["sql"]
    assert "LEFT JOIN (" not in other
    # A dataset without lookups is written as it always was.
    model_before = store.published_model()
    query = RowsQuery(dataset="licenses", columns=["state"], include=[{"relationship": "licenses_held_by", "columns": ["name"]}])
    assert compile_query(query, model)["sql"] == compile_query(query, model_before)["sql"]


def test_a_lookup_reads_a_calculated_field_and_another_lookup():
    model = _loas(store.published_model().copy())
    _changed(model, "producers", home_region={
        "label": "Home region", "datatype": "String",
        "expression": {"sql": "CASE WHEN HOME_STATE IN ('PA', 'OH') THEN 'East' ELSE 'Other' END"}})
    _changed(model, "licenses", holder_region={"label": "Holder region", "datatype": "String",
                                              "lookup": {"via": ["licenses_held_by"], "field": "home_region"}})
    _changed(model, "loas", holder_region={"label": "Holder region", "datatype": "String",
                                          "lookup": {"via": ["loa_of_license"], "field": "holder_region"}})
    assert not [i for i in validate(model) if i["level"] == "error" and "loas" in i["element"]]
    assert _answer(model, dataset="loas", columns=["loa_id", "holder_region"]) == _rows(
        """SELECT b.LOA_ID, CASE WHEN p.PRODUCER_USERID_C IS NULL THEN NULL WHEN p.HOME_STATE IN ('PA', 'OH') THEN 'East'
ELSE 'Other' END FROM PRODUCER_LOA b
LEFT JOIN PRODUCER_LICENSES a ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
LEFT JOIN PRODUCERS p ON p.PRODUCER_USERID_C = a.PRODUCER_USERID_C""")
    # A measure of the dataset grouped by its lookup.
    model.put("metric", "loa_count", normalize("metric", {
        "name": "loa_count", "label": "LOAs", "domain": model.dataset("loas")["domain"], "dataset": "loas",
        "expression": {"sql": "COUNT(loas.loa_id)"}, "datatype": "Integer"}))
    compiled = compile_metric(MetricQuery(metrics=["loa_count"], dimensions=["holder_region"], limit=5000), model)
    counted = run_source_query(compiled["sql"], compiled["params"], dialect=compiled["dialect"])["rows"]
    assert sorted(map(tuple, counted), key=repr) == _rows(
        """SELECT CASE WHEN p.PRODUCER_USERID_C IS NULL THEN NULL WHEN p.HOME_STATE IN ('PA', 'OH') THEN 'East' ELSE 'Other' END,
COUNT(b.LOA_ID) FROM PRODUCER_LOA b LEFT JOIN PRODUCER_LICENSES a ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
LEFT JOIN PRODUCERS p ON p.PRODUCER_USERID_C = a.PRODUCER_USERID_C GROUP BY 1""")


def test_a_distinct_dataset_reads_all_its_lookups():
    model = _loas(store.published_model().copy())
    loas = model.dataset("loas")
    model.put("dataset", "code_states", normalize("dataset", {
        **loas, "name": "code_states", "label": "Codes by state", "distinct": True, "primary_key": [],
        "fields": [f for f in loas["fields"] if f["name"] in ("loa_code", "license_id")] + [
            {"name": "license_status", "label": "License status",
             "lookup": {"via": ["code_state_license"], "field": "status"}}]}))
    model.put("relationship", "code_state_license", normalize("relationship", {
        **model.relationship("loa_of_license"), "name": "code_state_license", "from": "code_states"}))
    # Its rows are the distinct combinations of all its fields, so the lookup is joined though the query names one.
    query = RowsQuery(dataset="code_states", columns=["loa_code"], count={})
    assert compile_query(query, model)["sql"].count("LEFT JOIN") == 1
    assert execute_query(query, model)["rows"][0][0] == run_source_query(
        "SELECT COUNT(*) FROM (SELECT DISTINCT b.PROMPT_BUS_CODE, b.AGENT_AGENCY_LIC_ID_C, a.LIC_STATUS FROM PRODUCER_LOA b "
        "LEFT JOIN PRODUCER_LICENSES a ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C) AS d")["rows"][0][0]


@pytest.mark.parametrize(("dialect", "lookup", "match"), [
    ("tsql", "LEFT JOIN (SELECT t.[AGENT_AGENCY_LIC_ID_C] AS [license_id], t.[LIC_JURIS_ID_C] AS [state] "
             "FROM PRODUCER_LICENSES AS t) AS l1 ON l1.[license_id] = t.[AGENT_AGENCY_LIC_ID_C]",
     "r2.[code] = b.[loa_code] AND r2.[state] = b.[license_state]"),
    ("postgres", 'LEFT JOIN (SELECT t."AGENT_AGENCY_LIC_ID_C" AS "license_id", t."LIC_JURIS_ID_C" AS "state" '
                 'FROM PRODUCER_LICENSES AS t) AS l1 ON l1."license_id" = t."AGENT_AGENCY_LIC_ID_C"',
     'r2."code" = b."loa_code" AND r2."state" = b."license_state"')])
def test_a_lookup_used_as_a_join_key_is_written_for_each_database(dialect, lookup, match):
    sql = compile_query(LOA_JOIN, _loas(store.published_model().copy()), dialect)["sql"]
    assert lookup in sql and match in sql, sql


def test_a_lookup_that_cannot_be_followed_does_not_compile():
    model = _loas(store.published_model().copy())
    query = RowsQuery(dataset="loas", columns=["license_state"])
    loose = model.copy()
    loose.put("relationship", "loa_of_license", normalize("relationship", {
        **model.relationship("loa_of_license"), "cardinality": "many_to_many"}))
    with pytest.raises(PlanError, match="Lines of authority › License state: .*can match several Licenses rows") as e:
        compile_query(query, loose)
    assert e.value.element == "dataset:loas/fields/license_state"
    # A relationship that matches on a lookup which follows that same relationship.
    looped = _changed(model.copy(), "loas", license_state={"label": "License state",
                                                          "lookup": {"via": ["loa_in_codebook"], "field": "state"}})
    looped.put("relationship", "loa_in_codebook", normalize("relationship", {
        **model.relationship("loa_in_codebook"), "cardinality": "many_to_one"}))
    with pytest.raises(PlanError, match="depends on itself"):
        compile_query(query, looped)
    # A query that does not read the broken lookup is still answered.
    assert execute_query(RowsQuery(dataset="loas", columns=["loa_id"], limit=3), loose)["row_count"] == 3


def test_a_dialect_expression_beside_a_lookup_reads_its_own_row():
    """The licence's state column and the looked-up "state" would be one name to SQLite and SQL Server."""
    model = _loas(store.published_model().copy())
    _changed(model, "loas", code_text={"label": "Code text", "expression": {"dialects": [
        {"dialect": "ANSI_SQL", "expression": "PROMPT_BUS_CODE || '/' || AGENT_AGENCY_LIC_ID_C"}]}})
    _changed(model, "licenses", loa_note={"label": "Note", "expression": {"sql": "LICENSE_NUMBER"}})
    sql = compile_query(RowsQuery(dataset="loas", columns=["code_text", "license_state"]), model)["sql"]
    assert "t.PROMPT_BUS_CODE || '/' || t.AGENT_AGENCY_LIC_ID_C" in sql
    assert execute_query(RowsQuery(dataset="loas", columns=["code_text", "license_state"], limit=5), model)["row_count"] == 5


def test_checks_read_a_relationship_on_a_lookup_field():
    model = _loas(store.published_model().copy())
    assert not [i for i in data_issues(model, only={"loas"}) if i["level"] == "error"]
    stats = dataset_match_stats(model, "loas", "loa_codes", [("loa_code", "code"), ("license_state", "state")])
    assert stats["observed_cardinality"] == "many_to_many" and stats["matches_per_left"]["max"] == 2
    # Declared many-to-one, the codebook's two producer types per code and state contradict it.
    wrong = normalize("relationship", {**model.relationship("loa_in_codebook"), "cardinality": "many_to_one"})
    model.put("relationship", "loa_in_codebook", wrong)
    found = [i for i in data_issues(model, only={"loa_codes"}) if i["element"] == "relationship:loa_in_codebook"]
    assert found and "several rows per key" in found[0]["message"]
    # A lookup through it then repeats rows, as the relationship itself would: the check above is what says so.
    _changed(model, "loas", product_line={"label": "Product line", "lookup": {"via": ["loa_in_codebook"], "field": "product_line"}})
    total = run_source_query("SELECT COUNT(*) FROM PRODUCER_LOA")["rows"][0][0]
    listed = execute_query(RowsQuery(dataset="loas", columns=["loa_id", "product_line"], limit=50_000), model)
    assert listed["row_count"] > total


def test_profiles_and_key_checks_read_a_lookup_field_through_its_join():
    model = _loas(store.published_model().copy())
    loas = model.dataset("loas")
    states = profile("license_state", dataset=loas, model=model)
    direct = run_source_query("SELECT COUNT(DISTINCT a.LIC_JURIS_ID_C) FROM PRODUCER_LOA b JOIN PRODUCER_LICENSES a "
                              "ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C")["rows"][0][0]
    assert states["distinct"] == direct > 1
    assert "OH" in sample_values("license_state", dataset=loas, model=model, n=50)["values"]
    assert key_check(loas, ["loa_code", "license_state"], model=model)["unique"] is False
    with pytest.raises(PlanError, match="read with the catalog it belongs to"):
        profile("license_state", dataset=loas)
    # The editor profiles an unsaved body: its lookups follow the relationships of the catalog.
    licenses = store.published_model().dataset("licenses")
    body = {**licenses, "fields": [*licenses["fields"], {"name": "holder_name", "label": "Holder name",
                                                         "lookup": {"via": ["licenses_held_by"], "field": "name"}}]}
    with TestClient(app) as client:
        told = client.post("/api/technical/profile", json={"body": body, "column": "holder_name"})
        assert told.status_code == 200 and told.json()["distinct"] > 1
        body["fields"][-1]["lookup"]["via"] = ["covers_product_line"]
        refused = client.post("/api/technical/profile", json={"body": body, "column": "holder_name"})
        assert refused.status_code == 422 and "many-to-one from Licenses" in refused.json()["detail"]


def test_a_kept_check_is_refreshed_when_what_a_lookup_reads_changes():
    model = _loas(store.published_model().copy())

    def key(m, ref):
        return next(c.key for c in plan(m, about={ref}, kinds=("dataset", "relationship")) if c.ref == ref)

    before = {ref: key(model, ref) for ref in ("dataset:loas", "relationship:loa_of_license", "dataset:licenses")}
    redefined = _changed(model.copy(), "producers", name={"label": "Producer name", "expression": {"sql": "UPPER(PRODUCER_NAME)"}})
    assert key(redefined, "dataset:loas") != before["dataset:loas"]
    assert key(redefined, "relationship:loa_of_license") != before["relationship:loa_of_license"]
    assert key(redefined, "dataset:licenses") == before["dataset:licenses"]  # it has no lookup: its key is its own
    assert key(store.published_model(), "dataset:licenses") == before["dataset:licenses"]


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
