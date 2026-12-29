"""Ossie expression handling, checked against the Apache Ossie conformance fixtures.

tests/ossie/valid.txt and invalid.txt are copied unchanged from apache/ossie
(compliance/expressions, Apache License 2.0).
"""

from pathlib import Path
import sqlite3

import pytest
from sqlglot import exp

from ihub_semantic import expressions as ex

FIXTURES = Path(__file__).parent / "ossie"


def lines(name):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.strip() and not line.startswith("#")]


@pytest.mark.parametrize("text", lines("valid.txt"))
def test_ossie_valid_expressions_are_accepted(text):
    ex.validate(text)


@pytest.mark.parametrize("text", lines("invalid.txt"))
def test_ossie_invalid_expressions_are_rejected(text):
    with pytest.raises(ex.ExpressionError):
        ex.validate(text)


@pytest.mark.parametrize("text", [
    "EXISTS (SELECT 1 FROM t)",
    "(SELECT MAX(x) FROM t)",
    "x IN (SELECT y FROM t)",
    "a + :p",
])
def test_portable_subset_rejects_queries_and_placeholders(text):
    with pytest.raises(ex.ExpressionError, match="Portable|single expression"):
        ex.validate(text)


def test_dialect_variant_may_use_source_syntax_but_stays_an_expression():
    ex.validate("CASE WHEN EXISTS (SELECT 1 FROM k WHERE k.id = t.id) THEN 'y' END", ex.ANSI)
    with pytest.raises(ex.ExpressionError):
        ex.validate("SELECT 1", ex.ANSI)
    with pytest.raises(ex.ExpressionError):
        ex.validate("DELETE FROM t", "TSQL")


def test_validate_expression_reports_each_variant():
    assert ex.validate_expression({"sql": "SUM(x)"}) == []
    assert ex.validate_expression({}) == ["An expression needs `sql` or at least one dialect variant"]
    errors = ex.validate_expression({"sql": "a b", "dialects": [{"dialect": "TSQL", "expression": "SUM("}]})
    assert [e.split(":")[0] for e in errors] == ["sql", "TSQL"]


def test_choose_prefers_target_variant_then_portable_sql():
    e = {"sql": "DATE_TRUNC('month', d)", "dialects": [{"dialect": "TSQL", "expression": "DATETRUNC(month, d)"}]}
    assert ex.choose(e, "tsql") == ("DATETRUNC(month, d)", "TSQL")
    assert ex.choose(e, "sqlite") == ("DATE_TRUNC('month', d)", ex.OSSIE)
    assert ex.choose({"dialects": [{"dialect": "ANSI_SQL", "expression": "x"}]}, "tsql") == ("x", ex.ANSI)
    with pytest.raises(ex.ExpressionError, match="TSQL"):
        ex.choose({"dialects": [{"dialect": "SNOWFLAKE", "expression": "x"}]}, "tsql")


def test_names_resolve_and_render_per_dialect():
    node = ex.validate("COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'T')")
    assert ex.columns(node) == [("licenses", "license_id"), ("licenses", "status")]
    assert ex.is_aggregate(node)
    assert not ex.is_aggregate(ex.validate("SUM(x) OVER (PARTITION BY y)"))

    physical = {"license_id": "AGENT_AGENCY_LIC_ID_C", "status": "LIC_STATUS"}

    def resolver(qualifier, name):
        return exp.column(physical[name], table="t", quoted=True)

    resolved = ex.resolve(node, resolver)
    assert ex.render(resolved, "tsql") == "COUNT_BIG(IIF([t].[LIC_STATUS] = 'T', [t].[AGENT_AGENCY_LIC_ID_C], NULL))"
    assert ex.render(resolved, "sqlite") == \
        "COUNT(\"t\".\"AGENT_AGENCY_LIC_ID_C\") FILTER(WHERE \"t\".\"LIC_STATUS\" = 'T')"


def test_portable_functions_execute_on_sqlite():
    con = sqlite3.connect(":memory:")
    for text, expected in [("5 / 2", 2.5), ("IFF(1 > 0, 'y', 'n')", "y"), ("ZEROIFNULL(NULL)", 0),
                           ("COALESCE(NULL, 3)", 3), ("UPPER('a') || 'b'", "Ab")]:
        sql = ex.to_sql({"sql": text}, "sqlite")
        assert con.execute(f"SELECT {sql}").fetchone()[0] == expected, sql


def test_unsupported_rendering_is_an_error_not_a_silent_change():
    with pytest.raises(ex.ExpressionError, match="Not supported on TSQL"):
        ex.to_sql({"sql": "TO_CHAR(d, 'YYYY-MM')"}, "tsql")


def test_rename_reference_rewrites_only_that_name():
    text = "COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'T')"
    out = ex.rename_reference(text, ("licenses", "status"), ("licenses", "license_status"))
    assert out == "COUNT(licenses.license_id) FILTER (WHERE licenses.license_status = 'T')"
    assert ex.rename_reference("status + COUNT(status)", (None, "status"), (None, "s")) == "s + COUNT(s)"
    assert ex.rename_reference(text, ("other", "status"), ("other", "x")) == text


def test_dialect_tokens_round_trip():
    assert ex.token("tsql") == "TSQL" and ex.sqlglot_dialect("TSQL") == "tsql"
    assert ex.sqlglot_dialect(ex.OSSIE) == ex.READ and ex.sqlglot_dialect(ex.ANSI) is None


def test_distinct_over_several_fields_is_rejected_with_the_alternative():
    assert ex.problems(ex.parse("COUNT(DISTINCT customer_id)")) == []
    issues = ex.problems(ex.parse("COUNT(DISTINCT a, b)"))
    assert len(issues) == 1 and "distinct combinations" in issues[0]
