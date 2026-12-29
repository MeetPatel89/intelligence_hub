"""Compare bounded complete results with duplicates, column order and DBAPI types intact.

The reference is the reviewed SQL as written (parameters at their reviewed values). When a verified query
has a typed semantic query, that query is compiled from the catalog and must return the same rows: this
is what makes the catalog objects it uses trustworthy. Column headings differ by design (catalog field
names versus SQL column names), so columns are compared by position, after the compiled columns of a listing
are put in the order the reviewed SQL shows the same table columns in.
"""
from __future__ import annotations

from collections import Counter
import time

from sqlalchemy.exc import DBAPIError
from sqlglot import exp

from .. import config, lookups, store, tracing
from ..compiler import PlanError, bind_parameters, compile_semantic, literal_sql
from ..model import field_column
from ..semantic_query import parse_query
from ..sources import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, SqlSource, timed_out
from .analysis import parsed
from .reconcile import query_mode


def _typed(rows):
    return [tuple((type(v).__name__, v) for v in row) for row in rows]


def _positions(tree, semantic, model, columns) -> list[int] | None:
    """For each column of the reviewed SQL, the position of the same table column in the compiled rows, or None
    when the two do not pair off one to one (the comparison is then by position).

    A typed query lists the columns of its home dataset first. Lowering starts a query at another table than the
    SQL's FROM when a join takes its key from two tables, so the same columns can come in another order."""
    if getattr(semantic, "type", None) != "rows" or semantic.count or not isinstance(tree, exp.Select):
        return None
    sources = [tree.args["from_"].this, *(j.this for j in tree.args.get("joins") or [])] if tree.args.get("from_") else []
    if not sources or not all(isinstance(s, exp.Table) for s in sources):
        return None
    tables = {s.alias_or_name.casefold(): s.name.casefold() for s in sources}
    steps = [*semantic.related, *semantic.include]  # the compiler names their rows r1, r2, ... in this order
    compiled = []
    for column in columns:
        alias, _, name = column["key"].rpartition(".")
        ds = model.dataset(semantic.dataset)
        if alias:
            rel = model.relationship(steps[int(alias[1:]) - 1].relationship)
            ds = model.dataset(rel["to"] if rel["from"] == ds["name"] else rel["from"])
        read = lookups.origin(model, ds["name"], name)  # a lookup field shows a column of the table it reads
        if not read:
            return None
        compiled.append((read[0].casefold(), read[1].casefold()))
    reviewed = []
    for output in tree.expressions:
        value = output.unalias()
        if not isinstance(value, exp.Column) or value.is_star:
            return None
        name = value.name.casefold()
        owners = [tables.get(value.table.casefold())] if value.table else [t for t, c in compiled if c == name]
        if len(owners) != 1:
            return None
        reviewed.append((owners[0], name))
    if len(set(compiled)) != len(compiled) or sorted(compiled) != sorted(reviewed):
        return None
    return [compiled.index(key) for key in reviewed]


def verify(query, model, source: SqlSource, *, limit=DEFAULT_MAX_ROWS, expected=None, reference: str | None = None):
    """`reference` is the reviewed input SQL; by default the verified SQL at its parameter defaults."""
    mode = query_mode(query)
    report = {"query": query["name"], "mode": mode, "at": store.now(),
              "structural": "passed", "equivalence": "not_applicable", "reference": "not_run",
              "business_test": "not_run" if expected else "not_applicable", "snapshot": None, "columns": [], "rows": None,
              "reference_dialect": query["dialect"], "execution_dialect": source.dialect}
    if mode == "evidence_only":
        return report
    reviewed = reference or literal_sql(query)
    tree = parsed(reviewed, query["dialect"])
    ordered = bool(tree.args.get("order"))
    semantic = parse_query(query["semantic_query"]) if query.get("semantic_query") else None
    is_metric = getattr(semantic, "type", None) == "metric"
    order = None
    checks = [("reference", reviewed, (), query["dialect"], True)]
    if query["parameters"] or query["sql"] != reviewed:
        defaults = {p["name"]: p["default"] for p in query["parameters"]}
        sql, args = bind_parameters(query["sql"], query["dialect"], defaults)
        checks.append(("parameterized", sql, tuple(args), query["dialect"], True))
    if semantic is not None:
        try:
            bounded = type(semantic).model_validate({**semantic.model_dump(), "limit": min(limit + 1, config.ANSWER_MAX_ROWS)})
            compiled = compile_semantic(bounded, model, source.dialect)
        except PlanError as e:
            report.update(structural="failed", equivalence="failed", limitation=str(e)[:300])
            return report
        report["compiled_sql"] = compiled["sql"]
        checks.append(("compiled", compiled["sql"], tuple(compiled["params"]), compiled["dialect"], False))
        order = _positions(tree, semantic, model, compiled["columns"])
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
        # Each statement gets the source's statement limit, and all of them together the check budget.
        deadline = time.monotonic() + config.CHECK_BUDGET_S

        def read(sql, args, dialect, reviewed_sql):
            render = source.render_reviewed if reviewed_sql else source.render
            native, bound = render(sql, args, dialect)
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            source.prepare_read(conn, min(DEFAULT_TIMEOUT_S, left))
            began = time.perf_counter()
            cursor = conn.exec_driver_sql(native, bound)
            rows = cursor.fetchmany(limit + 1)
            # These statements share one read transaction, so they do not pass through `Source.query`.
            tracing.add_sql(native, bound, rows=min(len(rows), limit), truncated=len(rows) > limit,
                            duration_ms=round((time.perf_counter() - began) * 1000, 2))
            return list(cursor.keys()), rows

        results = []
        try:
            for role, sql, args, dialect, reviewed_sql in checks:
                columns, rows = read(sql, args, dialect, reviewed_sql)
                if len(rows) > limit:
                    report.update(equivalence="inconclusive", reference="inconclusive",
                                  limitation=f"Result exceeded the {limit}-row comparison limit")
                    return report
                if role == "compiled" and order:
                    rows = [tuple(row[i] for i in order) for row in rows]
                typed = _typed(rows)
                results.append((role, len(columns), typed if ordered else Counter(typed)))
                if role == "reference":
                    report.update(columns=columns, rows=len(rows), reference="passed")
                    if expected is not None:
                        values = _typed(expected["rows"])
                        match = values == typed if expected["ordered"] else Counter(values) == Counter(typed)
                        report["business_test"] = "passed" if match and expected["columns"] == columns else "failed"
                        if expected["ordered"] and not ordered:
                            report.update(business_test="inconclusive", limitation="An ordered expectation requires an explicit ORDER BY")
                        report["expected_rows"] = len(values)
                    if is_metric and rows:
                        report["reference_count"] = rows[0][0]
                elif role == "compiled" and is_metric and rows:
                    report["compiled_count"] = rows[0][-1]
            report["group_tests"] = _group_tests(query, model, source, tree, read, limit) if query.get("dimensions") else {}
        except (TimeoutError, DBAPIError) as exc:
            if isinstance(exc, DBAPIError) and not timed_out(exc):
                raise
            # Too slow is not wrong: the draft can be validated again, or the query narrowed.
            report.update(equivalence="inconclusive", limitation=(
                f"The comparison took longer than its limits ({DEFAULT_TIMEOUT_S:g}s a statement, "
                f"{config.CHECK_BUDGET_S:g}s in all), so it is inconclusive, not failed."))
            report["reference"] = report["reference"] if report["reference"] == "passed" else "inconclusive"
            if report["business_test"] == "not_run":
                report["business_test"] = "inconclusive"
            return report
    others = results[1:]
    if others:
        reference = results[0][1:]
        failed = [role for role, *shape in others if tuple(shape) != reference]
        report["equivalence"] = "failed" if failed else "passed"
        if failed:
            report["limitation"] = (f"The {' and '.join(failed)} result differs from the reviewed SQL: column count, "
                                    f"typed values, order or row multiplicities.")
    return report


def _group_tests(query, model, source, tree, read, limit):
    """Each approved grouping of a counted metric must match the reviewed SQL grouped the same way."""
    from .consumption import grouped_query
    from ..compiler import compile_metric

    sub = tree.args.get("from_").this if tree.args.get("from_") else None
    metric = model.get("metric", query["semantic_query"]["metrics"][0]["metric"])
    rows = model.dataset(metric["dataset"]) if metric and metric.get("dataset") else None
    out = {}
    for fid in query["dimensions"]:
        index = next((i for i, f in enumerate((rows or {}).get("fields", [])) if f["name"] == fid), None)
        if not isinstance(sub, exp.Subquery) or index is None:
            out[fid] = "inconclusive"
            continue
        col = exp.column(sub.this.expressions[index].alias_or_name, table=sub.alias, quoted=True)
        reference = tree.copy()
        reference.set("expressions", [exp.alias_(col.copy(), fid, quoted=True),
                                      exp.alias_(exp.Count(this=exp.Star()), "count", quoted=True)])
        reference.set("group", exp.Group(expressions=[col]))
        compiled = compile_metric(grouped_query(query, fid), model, source.dialect)
        _, original = read(reference.sql(dialect=query["dialect"]), (), query["dialect"], True)
        _, actual = read(compiled["sql"], tuple(compiled["params"]), compiled["dialect"], False)
        if max(len(original), len(actual)) > limit:
            out[fid] = "inconclusive"
        else:
            out[fid] = "passed" if Counter(_typed(original)) == Counter(_typed(actual)) else "failed"
    return out


def profile_rules(model, findings, source):
    """Evidence about observed lookup-key multiplicity of new relationships and value-mapping coverage."""
    profiles = []
    for f in findings:
        if f["type"] != "relationship":
            continue
        rel = model.relationship(f["ref"].split(":", 1)[1])
        target = model.get("dataset", rel["to"]) if rel else None
        if not target:
            continue
        keys = []
        for name in rel["to_columns"]:
            column = field_column(model.field(target["name"], name))
            if not column:
                break
            keys.append(exp.column(column, quoted=True).sql(dialect=source.dialect))
        else:
            table = exp.to_table(target["source"].split(".")[-1]).sql(dialect=source.dialect)
            present = " AND ".join(f"{k} IS NOT NULL" for k in keys)
            counts = f"SELECT COUNT(*) AS n FROM {table} WHERE {present} GROUP BY {', '.join(keys)}"
            sql = f"SELECT COUNT(*) AS keys_seen, COALESCE(MAX(n),0) AS max_matches FROM ({counts}) AS key_counts"
            result = source.query(sql, max_rows=1, dialect=source.dialect)["rows"][0]
            profiles.append({"ref": f["ref"], "kind": "lookup_multiplicity", "at": store.now(), "dataset": target["name"],
                             "keys_seen": result[0], "max_matches": result[1],
                             "limitation": "Non-null target keys visible to the source principal at profiling time. Future uniqueness is unverified."})
    return profiles
