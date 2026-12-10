"""The supplied business questions against an isolated synthetic source."""
import json
import sqlite3

import pytest

from ihub_semantic import config
from ihub_semantic.compiler import PlanError, bind_parameters, compile_metric
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.sources import AzureSqlSource, QueryRejected, SQLiteSource
from ihub_semantic.studio.analysis import inspect_query
from ihub_semantic.studio.consumption import grouped_query
from ihub_semantic.studio.modeling import Candidates, lower
from ihub_semantic.studio.reconcile import parameterize
from ihub_semantic.studio.verification import verify

COUNT = """SELECT COUNT(*)
FROM (
    SELECT DISTINCT a.PRODUCER_USERID_C, a.LIC_JURIS_ID_C, a.LIC_STATUS_C,
        a.LIC_TERM_DATE_D, a.RENEWAL_DATE_D, a.TRAN_EFT_DATE_D
    FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_STATUS_C IN ('7010','7013')
) AS subquery
WHERE EXISTS (
    SELECT * FROM dbo.PRODUCER_KEY b WHERE b.PRODUCER_IND_ID = '1001'
      AND b.PRODUCER_USERID_C = subquery.PRODUCER_USERID_C
);"""
DETAIL = """SELECT a.PRODUCER_USERID_C, b.PROMPT_BUS_CODE, c.Classification
FROM dbo.PRODUCER_LICENSES a
JOIN dbo.PRODUCER_KEY d ON a.PRODUCER_USERID_C = d.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA b ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
LEFT JOIN dbo.RegEd_LOA_Codes_Licenses c ON b.PROMPT_BUS_CODE = c.RegEd_LOA_Codes
  AND a.LIC_JURIS_ID_C = c.[State]
  AND c.Producer_Type = CASE WHEN d.PRODUCER_IND_ID='1001' THEN 'Agent'
                             WHEN d.PRODUCER_IND_ID='1002' THEN 'Agency' END
WHERE c.ProductLine IN ('AH') AND a.LIC_JURIS_ID_C='GA' AND a.PRODUCER_USERID_C='A3225170'"""
LICENSE = ("A3225170", "GA", "7010", None, "2024", "2023", "L1", "audit")


@pytest.fixture()
def source(tmp_path):
    path = tmp_path / "source.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE PRODUCER_LICENSES(PRODUCER_USERID_C TEXT,LIC_JURIS_ID_C TEXT,LIC_STATUS_C TEXT,
          LIC_TERM_DATE_D TEXT,RENEWAL_DATE_D TEXT,TRAN_EFT_DATE_D TEXT,AGENT_AGENCY_LIC_ID_C TEXT,AUDIT TEXT);
        CREATE TABLE PRODUCER_KEY(PRODUCER_USERID_C TEXT,PRODUCER_IND_ID TEXT);
        CREATE TABLE PRODUCER_LOA(AGENT_AGENCY_LIC_ID_C TEXT,PROMPT_BUS_CODE TEXT);
        CREATE TABLE RegEd_LOA_Codes_Licenses(RegEd_LOA_Codes TEXT,State TEXT,Producer_Type TEXT,
          ProductLine TEXT,Classification TEXT);
        """)
    return SQLiteSource(path, "licensing")


def verified(sql, semantic=None, **extra):
    return normalize("verified_query", {"name": "q", "domain": "licensing", "question": "Report", "sql": sql,
                                        "dialect": "tsql", "connection": config.CONNECTION, "semantic_query": semantic,
                                        **extra})


def model_query(source, sql, candidates=None, expected_mode="fully_modeled"):
    meta = source.metadata({"producer_licenses", "producer_key", "producer_loa", "reged_loa_codes_licenses"})
    analysis = inspect_query(sql, "tsql", source, meta)
    assert not analysis.errors and not analysis.restrictions, analysis
    candidates = candidates or Candidates(Model(), "licensing")
    mode, semantic, sites, issues = lower(candidates, analysis, sql, "Licensing report", meta)
    assert mode == expected_mode, issues
    query = verified(sql, semantic)
    query["_sites"], query["_issues"] = sites, issues
    return candidates, query


@pytest.mark.parametrize(("change", "roles", "expected"), [
    ({}, ["1001"], 1), ({7: "new audit"}, ["1001"], 1), ({6: "L2"}, ["1001"], 1),
    ({2: "7013"}, ["1001"], 2), ({4: "2025"}, ["1001"], 2),
    (None, ["1001", "1001"], 1), (None, ["1001", "1002"], 1),
    (None, ["1001"], 1), (None, ["1002"], 0), (None, [], 0),
], ids=["duplicates", "audit", "license-id", "raw-status", "date", "multiple-agents", "mixed-kinds",
        "null-date", "missing-agent", "empty-population"])
def test_count(source, change, roles, expected):
    with sqlite3.connect(source.path) as db:
        if roles:
            db.execute("INSERT INTO PRODUCER_LICENSES VALUES(?,?,?,?,?,?,?,?)", LICENSE)
        if change is not None:
            db.execute("INSERT INTO PRODUCER_LICENSES VALUES(?,?,?,?,?,?,?,?)",
                       tuple(change.get(i, v) for i, v in enumerate(LICENSE)))
        db.executemany("INSERT INTO PRODUCER_KEY VALUES(?,?)", [(LICENSE[0], role) for role in roles])
    candidates, query = model_query(source, COUNT)
    report = verify(query, candidates.model, source)
    assert report["equivalence"] == "passed"
    assert report["reference_count"] == report["compiled_count"] == expected
    assert candidates.model.dataset("producer_licenses")["primary_key"] == []
    # A distinct-tuple count is a COUNT(*) metric over a distinct dataset that holds the counted rows;
    # the outer EXISTS keeps the rows that have a matching agent key.
    semantic = query["semantic_query"]
    metric = candidates.model.get("metric", semantic["metrics"][0]["metric"])
    rows = candidates.model.get("dataset", metric["dataset"])
    assert metric["expression"] == {"sql": "COUNT(*)", "dialects": []}
    assert rows["distinct"] and rows["source"].lower().endswith("producer_licenses")
    assert rows["primary_key"] == [f["name"] for f in rows["fields"]] and len(rows["fields"]) == 6
    assert "IN ('7010', '7013')" in rows["filter"]["sql"]
    rel = candidates.model.relationship(semantic["related"][0]["relationship"])
    assert (rel["from"], rel["from_columns"]) == (rows["name"], ["producer_userid_c"])
    assert semantic["related"][0]["exists"] and semantic["related"][0]["where"] == [
        {"field": "producer_ind_id", "op": "eq", "values": ["1001"]}]


@pytest.mark.parametrize("alias", ["", " AS terminated"])
def test_terminated_license_count(source, alias):
    sql = ("-- Fetch terminated license counts\n"
           f"select count(AGENT_AGENCY_LIC_ID_C){alias} from dbo.PRODUCER_LICENSES\n"
           "where LIC_STATUS_C in ('7011')")
    candidates, query = model_query(source, sql)
    model = candidates.model
    report = verify(query, model, source)
    assert report["equivalence"] == "passed" and report["reference_count"] == report["compiled_count"] == 0
    with sqlite3.connect(source.path) as db:
        db.executemany("INSERT INTO PRODUCER_LICENSES (AGENT_AGENCY_LIC_ID_C, LIC_STATUS_C) VALUES (?,?)",
                       [("same", "7011"), ("same", "7011"), (None, "7011"), ("other", "7010")])
    report = verify(query, model, source)
    assert report["equivalence"] == "passed" and report["reference_count"] == report["compiled_count"] == 2
    if alias:
        assert report["columns"] == ["terminated"]
    metric = model.get("metric", query["semantic_query"]["metrics"][0]["metric"])
    assert metric["expression"]["sql"] == ("COUNT(producer_licenses.agent_agency_lic_id_c) FILTER "
                                           "(WHERE producer_licenses.lic_status_c IN ('7011'))")
    # Named for what it counts; the question it came from is kept as its description.
    assert metric["dataset"] == "producer_licenses"
    assert metric["label"] == "Count of agent agency lic id where lic status in 7011"
    assert metric["name"] == "count_of_agent_agency_lic_id_where_lic_status_in"
    assert not model.dataset("producer_licenses")["filter"]


def test_contextual_lookup_stays_reviewed_sql_with_parameters(source):
    candidates, _ = model_query(source, COUNT)
    candidates, query = model_query(source, DETAIL, candidates, expected_mode="verified_sql_backed")
    assert query["_issues"] and query["semantic_query"] is None  # the CASE lookup stays in the reviewed SQL
    assert len(candidates.model.datasets()) == 5  # four tables and the counted rows of COUNT
    with sqlite3.connect(source.path) as db:
        db.executemany("INSERT INTO PRODUCER_LICENSES VALUES(?,?,?,?,?,?,?,?)",
                       [LICENSE, (LICENSE[0], "FL", *LICENSE[2:])])
        db.executemany("INSERT INTO PRODUCER_KEY VALUES(?,?)", [(LICENSE[0], k) for k in ("1001", "1002", "other")])
        db.executemany("INSERT INTO PRODUCER_LOA VALUES('L1',?)", [("42",), ("missing",)])
        db.executemany("INSERT INTO RegEd_LOA_Codes_Licenses VALUES('42',?,?,?,?)",
                       [("GA", "Agent", "AH", "ga-one"), ("GA", "Agent", "AH", "ga-one"),
                        ("GA", "Agency", "AH", "ga-two"), ("GA", "Agent", "other", "filtered"),
                        ("FL", "Agent", "AH", "fl-one"), ("GA", None, "AH", "unmapped")])
    jurisdiction = next(site for site in query["_sites"] if site.field == "lic_juris_id_c")
    sql = parameterize(DETAIL, [(jurisdiction, "jurisdiction")])
    params = [{"name": "jurisdiction", "default": "GA", "field": "producer_licenses.lic_juris_id_c"}]
    parameterized = verified(sql, parameters=params)
    report = verify(parameterized, candidates.model, source, reference=DETAIL)
    assert report["mode"] == "verified_sql_backed" and report["equivalence"] == "passed"
    for state, expected in [("GA", ["ga-one", "ga-one", "ga-two"]), ("FL", ["fl-one"])]:
        bound, args = bind_parameters(sql, "tsql", {"jurisdiction": state})
        rows = source.query(bound, tuple(args), dialect="tsql")["rows"]
        assert sorted(r[-1] for r in rows) == expected
    broken = verified(sql.replace(":jurisdiction", "'FL'"), parameters=params)
    with pytest.raises(PlanError):
        bind_parameters(broken["sql"] + " AND x = :missing", "tsql", {"jurisdiction": "GA"})
    assert verify(broken, candidates.model, source, reference=DETAIL)["equivalence"] == "failed"


@pytest.mark.parametrize("sql", ["SELECT a.unknown FROM PRODUCER_LICENSES a", "DELETE FROM PRODUCER_KEY",
                                "SELECT * FROM other.PRODUCER_KEY"])
def test_unbound_input_is_evidence(source, sql):
    analysis = inspect_query(sql, "tsql", source, source.metadata({"producer_licenses", "producer_key"}))
    assert analysis.errors
    assert lower(Candidates(Model(), "example"), analysis, sql, "Question", [])[0] == "evidence_only"


def test_grouping_by_an_approved_grain_field_passes_the_reference_test(source):
    with sqlite3.connect(source.path) as db:
        db.executemany("INSERT INTO PRODUCER_LICENSES VALUES(?,?,?,?,?,?,?,?)",
                       [LICENSE, LICENSE, (LICENSE[0], "FL", *LICENSE[2:]), (LICENSE[0], None, *LICENSE[2:])])
        db.executemany("INSERT INTO PRODUCER_KEY VALUES(?,?)", [(LICENSE[0], "1001")] * 2)
    candidates, query = model_query(source, COUNT)
    model = candidates.model
    query["dimensions"] = ["lic_juris_id_c"]
    report = verify(query, model, source)
    assert report["group_tests"] == {"lic_juris_id_c": "passed"} and report["reference_count"] == 3
    compiled = compile_metric(grouped_query(query, "lic_juris_id_c"), model, "sqlite")
    assert dict(source.query(compiled["sql"], compiled["params"])["rows"]) == {"GA": 1, "FL": 1, None: 1}
    with pytest.raises(PlanError, match="does not exist"):
        compile_metric(grouped_query(query, "license_type"), model, "sqlite")


def test_analysis_keeps_scopes_and_checks_complete_results(source):
    sql = """WITH locations AS (SELECT LIC_JURIS_ID_C FROM PRODUCER_LICENSES)
             SELECT LIC_JURIS_ID_C, ROW_NUMBER() OVER (ORDER BY LIC_JURIS_ID_C) AS n FROM locations
             UNION ALL SELECT LIC_JURIS_ID_C, 0 FROM locations"""
    analysis = inspect_query(sql, "tsql", source, source.metadata({"producer_licenses"}))
    assert not analysis.errors and analysis.statement == "union" and analysis.tables == ["PRODUCER_LICENSES"]
    assert len(analysis.scopes) == 4 and any(s.parent is not None for s in analysis.scopes)
    with sqlite3.connect(source.path) as db:
        db.executemany("INSERT INTO PRODUCER_LICENSES VALUES(?,?,?,?,?,?,?,?)", [LICENSE]*3)
    c, q = model_query(source, "SELECT LIC_JURIS_ID_C FROM PRODUCER_LICENSES")
    assert verify(q, c.model, source, limit=2)["equivalence"] == "inconclusive"


def test_from_fragment_is_preserved_until_projection_is_specified(source):
    fragment = DETAIL[DETAIL.index("FROM dbo."):]
    analysis = inspect_query(fragment, "tsql", source, source.metadata(
        {"producer_licenses", "producer_key", "producer_loa", "reged_loa_codes_licenses"}))
    assert analysis.scopes and analysis.ast and any("projection" in reason for reason in analysis.restrictions)


def test_native_tsql_preserves_reviewed_text_and_binds_only_physical_table_names():
    source = AzureSqlSource("blank", "dbo")
    assert source.render_reviewed(COUNT, dialect="tsql") == (COUNT, ())
    assert source.render_reviewed(DETAIL, dialect="tsql") == (DETAIL, ())
    sql = """WITH named AS (SELECT * FROM [Raw Entries] WHERE code = ?)
SELECT a.code, 'FROM [Raw Entries]' AS original FROM named a
JOIN DBO.[Lookup] b ON a.code = b.code -- include all matches"""
    expected = sql.replace("FROM [Raw Entries] WHERE", "FROM [dbo].[Raw Entries] WHERE").replace("JOIN DBO.", "JOIN [dbo].")
    assert source.render_reviewed(sql, ("X",), "tsql") == (expected, ("X",))
    with pytest.raises(QueryRejected, match="configured source schema"):
        source.render_reviewed("SELECT * FROM unrelated.[Lookup]", dialect="tsql")


def test_a_slow_comparison_is_inconclusive_not_failed(source, monkeypatch):
    from ihub_semantic.studio import verification
    sql = "select count(AGENT_AGENCY_LIC_ID_C) from dbo.PRODUCER_LICENSES where LIC_STATUS_C in ('7011')"
    candidates, query = model_query(source, sql)
    monkeypatch.setattr(verification.config, "CHECK_BUDGET_S", -1)
    report = verify(query, candidates.model, source)
    assert (report["reference"], report["equivalence"]) == ("inconclusive", "inconclusive")
    assert report["structural"] == "passed" and "inconclusive, not failed" in report["limitation"]


def test_interpretation_sends_the_columns_a_query_uses_and_the_keys():
    from types import SimpleNamespace
    from ihub_semantic.studio.inference import METADATA_BYTES, prompt_metadata
    wide = {"name": "WIDE", "asset_type": "table",
            "columns": [{"name": "ID", "type": "INTEGER", "nullable": False, "pk": True}]
            + [{"name": f"COLUMN_WITH_A_LONG_NAME_{i:04}", "type": "VARCHAR(40)", "nullable": True, "pk": False}
               for i in range(2_000)],
            "foreign_keys": [{"column": "COLUMN_WITH_A_LONG_NAME_0007", "ref_table": "OTHER", "ref_column": "ID"}]}
    analysis = SimpleNamespace(scopes=[SimpleNamespace(columns=["w.COLUMN_WITH_A_LONG_NAME_1999"])])
    [sent] = prompt_metadata([wide], analysis)
    assert [c["name"] for c in sent["columns"]] == [
        "ID", "COLUMN_WITH_A_LONG_NAME_0007", "COLUMN_WITH_A_LONG_NAME_1999"]
    assert sent["column_count"] == 2_001 and sent["other_columns_omitted"] == 1_998
    assert len(json.dumps(sent)) <= METADATA_BYTES and sent["foreign_keys"] == wide["foreign_keys"]
    narrow = {**wide, "columns": wide["columns"][:20]}
    assert len(prompt_metadata([narrow], analysis)[0]["other_columns"]) == 18


def test_interpretation_sends_each_contract_by_what_the_query_uses_of_it():
    """D-14: a wide dataset among the candidate contracts costs its key and the fields the query reads."""
    from types import SimpleNamespace
    from ihub_semantic.studio.inference import CONTRACT_BYTES, prompt_contracts

    def field(i):
        return {"name": f"measure_{i:04}", "label": f"Measure {i}", "datatype": "Decimal",
                "expression": {"sql": f"MEASURE_{i:04}"}, "description": "What it measures, at some length. " * 4}
    wide = {"name": "facts", "label": "Facts", "source": "FACTS", "row_meaning": "One row per fact",
            "primary_key": ["id"], "fields": [{"name": "id", "label": "Id", "expression": {"sql": "ID"}}]
            + [field(i) for i in range(2_000)]}
    relationship = {"name": "facts_to_days", "label": "Facts to days", "from": "facts", "to": "days",
                    "from_columns": ["day"], "to_columns": ["day"], "cardinality": "many_to_one"}
    targets = {"dataset:facts": wide, "dataset:facts/fields/measure_0003": wide["fields"][4],
               "relationship:facts_to_days": relationship}
    analysis = SimpleNamespace(scopes=[SimpleNamespace(columns=['f."MEASURE_1999"'])])
    sent = prompt_contracts(targets, analysis)
    facts = sent["dataset:facts"]
    assert list(sent) == list(targets) and len(json.dumps(sent)) <= CONTRACT_BYTES < len(json.dumps(targets))
    # The key, the field that is a contract itself and the field over the column the query reads are whole.
    assert facts["fields"] == [wide["fields"][0], wide["fields"][4], wide["fields"][2_000]]
    assert facts["field_count"] == 2_001 and facts["other_fields_omitted"] == 1_998 and "other_fields" not in facts
    assert {k: facts[k] for k in ("name", "label", "source", "row_meaning", "primary_key")} == {
        k: wide[k] for k in ("name", "label", "source", "row_meaning", "primary_key")}
    assert sent["relationship:facts_to_days"] == relationship and wide["fields"][5]["name"] == "measure_0004"
    assert len(wide["fields"]) == 2_001  # what was passed in is not changed
    # A dataset whose contracts fit lists its other fields by name.
    narrow = {**wide, "fields": wide["fields"][:20]}
    listed = prompt_contracts({"dataset:facts": narrow}, analysis)["dataset:facts"]
    assert [f["name"] for f in listed["fields"]] == ["id"] and len(listed["other_fields"]) == 19
    # Contracts that still pass the limit are shortened, largest first; every key stays a valid target.
    many = {f"metric:m_{i:03}": {"name": f"m_{i:03}", "label": f"Metric {i}", "dataset": "facts",
                                 "expression": {"sql": "SUM(x) " * (400 if i < 40 else 1)}} for i in range(60)}
    short = prompt_contracts(many, analysis)
    assert list(short) == list(many) and len(json.dumps(short)) <= CONTRACT_BYTES
    assert short["metric:m_000"] == {"name": "m_000", "label": "Metric 0", "dataset": "facts", "shortened": True}
    assert short["metric:m_059"] == many["metric:m_059"]
