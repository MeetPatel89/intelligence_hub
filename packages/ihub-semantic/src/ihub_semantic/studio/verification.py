"""Compare bounded complete results with duplicates, column order and DBAPI types intact."""
from __future__ import annotations

from collections import Counter
import time

from sqlalchemy.exc import DBAPIError

from .. import store
from ..sources import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, SqlSource
from .analysis import parsed
from .compiler import compile_query, reference_values


def verify(query, model, source: SqlSource, *, limit=DEFAULT_MAX_ROWS):
    definition = query["definition"]
    report = {"query": query["id"], "mode": definition["mode"], "at": store.now(),
              "structural": "passed", "equivalence": "not_applicable", "reference": "not_run",
              "snapshot": None, "columns": [], "rows": None}
    if definition["mode"] == "evidence_only":
        return report
    params = reference_values(model, definition)
    compiled, bindings = compile_query(model, query, params)
    report["compiled_sql"] = compiled
    ordered = bool(parsed(query["sql"], query["dialect"]).args.get("order"))
    checks = [(query["sql"], ())]
    if definition["mode"] == "fully_modeled":
        checks.append((compiled, bindings))
    with source.reader.connect() as conn:
        source.prepare_read(conn, DEFAULT_TIMEOUT_S)
        if source.dialect == "sqlite":
            conn.exec_driver_sql("BEGIN")
            report["snapshot"] = "SQLite read transaction"
        else:
            try:
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
                conn.exec_driver_sql("BEGIN TRANSACTION")
                report["snapshot"] = "SQL Server snapshot transaction"
            except DBAPIError:
                report.update(equivalence="inconclusive", limitation="Snapshot isolation is unavailable")
                return report
        results = []
        deadline = time.monotonic() + DEFAULT_TIMEOUT_S
        for sql, args in checks:
            native, bound = source.render(sql, args, query["dialect"])
            source.prepare_read(conn, max(0.001, deadline - time.monotonic()))
            cursor = conn.exec_driver_sql(native, bound)
            columns = list(cursor.keys())
            rows = cursor.fetchmany(limit + 1)
            if len(rows) > limit:
                report.update(equivalence="inconclusive", reference="inconclusive",
                              limitation=f"Result exceeded the {limit}-row comparison limit")
                return report
            typed = [tuple((type(v).__name__, v) for v in row) for row in rows]
            results.append((columns, typed if ordered else Counter(typed)))
            if len(results) == 1:
                report.update(columns=columns, rows=len(rows), reference="passed")
                if (definition.get("implementation") or {}).get("kind") == "metric" and rows:
                    report["reference_count"] = rows[0][0]
            elif "reference_count" in report and rows:
                report["compiled_count"] = rows[0][0]
    if len(results) == 2:
        report["equivalence"] = "passed" if results[0] == results[1] else "failed"
        if results[0] != results[1]:
            report["limitation"] = "Output columns, typed values, order or row multiplicities differ."
    return report
