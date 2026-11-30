"""Compare bounded complete results with duplicates, column order and DBAPI types intact."""
from __future__ import annotations

from collections import Counter
import time

from sqlalchemy.exc import DBAPIError
from sqlglot import exp

from .. import refs

from .. import store
from ..sources import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, SqlSource
from .analysis import parsed
from .compiler import compile_query, reference_values


def verify(query, model, source: SqlSource, *, limit=DEFAULT_MAX_ROWS, expected=None):
    definition = query["definition"]
    report = {"query": query["id"], "mode": definition["mode"], "at": store.now(),
              "structural": "passed", "equivalence": "not_applicable", "reference": "not_run",
              "business_test": "not_run" if expected else "not_applicable", "snapshot": None, "columns": [], "rows": None,
              "reference_dialect": query["dialect"], "execution_dialect": source.dialect}
    if definition["mode"] == "evidence_only":
        return report
    params = reference_values(model, definition)
    compiled, bindings = compile_query(model, query, params)
    report["compiled_sql"] = compiled
    tree = parsed(query["sql"], query["dialect"])
    ordered = bool(tree.args.get("order"))
    implementation = definition.get("implementation") or {}
    unnamed_count = (implementation.get("kind") == "metric" and not implementation.get("alias")
                     and len(tree.selects) == 1 and isinstance(tree.selects[0], exp.Count))
    checks = [(query["sql"], ())]
    if definition["mode"] == "fully_modeled" or definition.get("inputs"):
        checks.append((compiled, bindings))
    with source.reader.connect() as conn:
        source.prepare_read(conn, DEFAULT_TIMEOUT_S)
        if source.dialect == "sqlite":
            conn.exec_driver_sql("BEGIN")
            report["snapshot"] = "SQLite read transaction"
        else:
            try:
                conn.execution_options(isolation_level="SNAPSHOT")
                report["snapshot"] = "SQL Server snapshot transaction"
            except DBAPIError:
                report.update(equivalence="inconclusive", limitation="Snapshot isolation is unavailable")
                return report
        results = []
        deadline = time.monotonic() + DEFAULT_TIMEOUT_S
        def read(sql, args):
            native, bound = source.render_reviewed(sql, args, query["dialect"])
            source.prepare_read(conn, max(0.001, deadline - time.monotonic()))
            cursor = conn.exec_driver_sql(native, bound)
            columns = list(cursor.keys())
            rows = cursor.fetchmany(limit + 1)
            return columns, rows

        for sql, args in checks:
            columns, rows = read(sql, args)
            if len(rows) > limit:
                report.update(equivalence="inconclusive", reference="inconclusive",
                              limitation=f"Result exceeded the {limit}-row comparison limit")
                return report
            typed = [tuple((type(v).__name__, v) for v in row) for row in rows]
            # A database may use the spelling of an unnamed expression for its heading.
            headings = [""] if unnamed_count and len(columns) == 1 else columns
            results.append((headings, typed if ordered else Counter(typed)))
            if len(results) == 1:
                report.update(columns=columns, rows=len(rows), reference="passed")
                if expected is not None:
                    values = [tuple((type(v).__name__, v) for v in row) for row in expected["rows"]]
                    match = values == typed if expected["ordered"] else Counter(values) == Counter(typed)
                    report["business_test"] = "passed" if match and expected["columns"] == columns else "failed"
                    if expected["ordered"] and not ordered:
                        report.update(business_test="inconclusive", limitation="An ordered expectation requires an explicit ORDER BY")
                    report["expected_rows"] = len(values)
                if (definition.get("implementation") or {}).get("kind") == "metric" and rows:
                    report["reference_count"] = rows[0][0]
            elif "reference_count" in report and rows:
                report["compiled_count"] = rows[0][0]
        impl = definition.get("implementation") or {}
        if impl.get("kind") == "metric":
            spec = refs.body_of(model, impl["metric"])["contract"]
            report["group_tests"] = {}
            for fid in spec.get("compatible_dimensions", []):
                idx = next(i for i, col in enumerate(spec["fields"]) if col["field"] == fid)
                sub = tree.args["from_"].this
                col = exp.column(sub.this.expressions[idx].alias_or_name, table=sub.alias, quoted=True)
                reference = tree.copy()
                reference.set("expressions", [exp.alias_(col.copy(), fid, quoted=True),
                                              exp.alias_(exp.Count(this=exp.Star()), "count", quoted=True)])
                reference.set("group", exp.Group(expressions=[col]))
                actual_sql, args = compile_query(model, query, params, dimension=fid)
                names, original = read(reference.sql(dialect=query["dialect"]), ())
                out_names, actual = read(actual_sql, args)
                if max(len(original), len(actual)) > limit:
                    outcome = "inconclusive"
                else:
                    def typed_bag(rows):
                        return Counter(tuple((type(v).__name__, v) for v in row) for row in rows)
                    outcome = "passed" if names == out_names and typed_bag(original) == typed_bag(actual) else "failed"
                report["group_tests"][fid] = outcome
    if len(results) == 2:
        report["equivalence"] = "passed" if results[0] == results[1] else "failed"
        if results[0] != results[1]:
            report["limitation"] = "Output columns, typed values, order or row multiplicities differ."
    return report


def profile_rules(model, findings, source):
    """Aggregate evidence about observed reference-key multiplicity and mapping coverage."""
    from .compiler import Compiler
    from .contracts import MappedColumn, MatchingRule, Rule
    from .. import refs
    profiles = []
    mapped = set()
    for f in findings:
        if f["type"] != "relationship" or not f["ref"].startswith("rule:"):
            continue
        rule = Rule.model_validate(refs.body_of(model, f["ref"])).contract
        if not isinstance(rule, MatchingRule):
            continue
        compiler = Compiler(model, source.dialect, {}, {})
        target = compiler.table(rule.target)
        keys = [compiler.column(t.right) for t in rule.conditions]
        present = " AND ".join(f"{k} IS NOT NULL" for k in keys)
        counts = f"SELECT COUNT(*) AS n FROM {target} WHERE {present} GROUP BY {', '.join(keys)}"
        sql = f"SELECT COUNT(*) AS keys_seen, COALESCE(MAX(n),0) AS max_matches FROM ({counts}) AS key_counts"
        result = source.query(sql, max_rows=1, dialect=source.dialect)["rows"][0]
        profiles.append({"ref": f["ref"], "kind": "lookup_multiplicity", "at": store.now(), "dataset": rule.target,
                         "keys_seen": result[0], "max_matches": result[1],
                         "limitation": "Non-null target keys visible to the source principal at profiling time. Future uniqueness is unverified."})
        for pair in rule.conditions:
            for col in (pair.left, pair.right):
                key = (col.dataset, col.field, col.vocabulary)
                if not col.vocabulary or key in mapped:
                    continue
                mapped.add(key)
                compiler = Compiler(model, source.dialect, {}, {})
                table = compiler.table(col.dataset)
                raw = compiler.column(MappedColumn(dataset=col.dataset, field=col.field))
                expr = compiler.column(col)
                counts = source.query(f"SELECT COUNT(*) AS total, COUNT({raw}) AS present, COUNT({expr}) AS mapped FROM {table}",
                                      max_rows=1, dialect=source.dialect)["rows"][0]
                profiles.append({"ref": "value_mapping:" + col.vocabulary, "kind": "mapping_coverage", "at": store.now(),
                                 "dataset": col.dataset, "field": col.field, "rows": counts[0],
                                 "nulls": counts[0]-counts[1], "unmapped_non_null": counts[1]-counts[2],
                                 "limitation": "Counts describe the visible population at profiling time."})
    return profiles
