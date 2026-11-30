"""Draft a base query from a SELECT: read its output columns and propose one field per column.

A base query is queried as a derived table (`SELECT ... FROM (<source>) AS rows`), so its SELECT must name
every output column, take no parameters and leave ordering to the caller. `draft` checks those rules,
runs the query the same way validation does, and infers each field's datatype from a few sample rows.
"""

import datetime as dt
from decimal import Decimal

from sqlglot import exp

from .compiler import literal_sql
from .db import QueryRejected, run_source_query
from .extract import discovered_field
from .sources import read_tree

SAMPLE_ROWS = 100
TIME_TYPES = ("Date", "DateTime", "DateTimeTz", "Time")


def _datatype(values: list) -> str | None:
    """Ossie datatype of the first non-null sample value."""
    v = next((x for x in values if x is not None), None)
    if v is None:
        return None
    if isinstance(v, bool):
        return "Boolean"
    if isinstance(v, int):
        return "Integer"
    if isinstance(v, float):
        return "Float"
    if isinstance(v, Decimal):
        return "Decimal"
    if isinstance(v, dt.datetime):
        return "DateTimeTz" if v.tzinfo else "DateTime"
    if isinstance(v, dt.date):
        return "Date"
    if isinstance(v, dt.time):
        return "Time"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "Opaque"
    return "String"


def _static_problems(tree: exp.Query, dialect: str) -> tuple[list[str], list[str]]:
    """Output names readable from the SQL alone, and what stops it being a base query."""
    problems, names = [], []
    if tree.find(exp.Placeholder):
        problems.append("A base query takes no parameters. Replace each :name with a value, or remove that "
                        "filter so agents can choose it.")
    if tree.args.get("order") is not None:
        problems.append("Remove ORDER BY. A base query is used as a subquery, and agents choose their own order.")
    for i, e in enumerate(tree.selects, 1):
        if e.is_star:
            return problems, []
        name = e.alias_or_name if isinstance(e, (exp.Alias, exp.Column)) else ""
        if not name:
            problems.append(f"Output column {i} ({e.sql(dialect=dialect)[:60]}) needs a name: add AS <name>.")
        names.append(name)
    seen: dict[str, str] = {}
    for n in filter(None, names):
        if n.casefold() in seen:
            problems.append(f"Two output columns are called {n}. Give each a different name with AS.")
        seen[n.casefold()] = n
    return problems, names


def draft(sql: str, dialect: str, parameters: list[dict] | None = None, run: bool = True) -> dict:
    """The SQL to store, its output columns with proposed fields, and the problems to fix before saving.

    `parameters` are a verified query's declarations: their reviewed defaults replace the placeholders."""
    notes: list[str] = []
    if parameters:
        sql = literal_sql({"sql": sql, "dialect": dialect, "parameters": parameters})
        notes.append("Parameters now use their reviewed values: "
                     + ", ".join(f"{p['name']} = {p.get('default')!r}" for p in parameters)
                     + ". Remove any of those filters that agents should choose.")
    tree = read_tree(sql, dialect)
    problems, names = _static_problems(tree, dialect)
    samples: list[list] = []
    checked = False
    if run and not problems:
        try:
            res = run_source_query(f"SELECT * FROM ({sql}) AS source_rows", max_rows=SAMPLE_ROWS, dialect=dialect)
        except QueryRejected as e:
            problems.append(f"The source rejected the query: {e}")
        else:
            names, samples, checked = res["columns"], res["rows"], True
            if not samples:
                notes.append("The query returned no rows, so data types could not be read from samples.")
    columns, used = [], set()
    for i, name in enumerate(names):
        if not name:
            continue
        field = discovered_field({"name": name})
        base, n = field["name"], 2
        while field["name"] in used:
            field["name"], n = f"{base}_{n}", n + 1
        used.add(field["name"])
        values = [row[i] for row in samples]
        if dtype := _datatype(values):
            field["datatype"] = dtype
            if dtype in TIME_TYPES:
                field["dimension"] = {"is_time": True}
        shown = list(dict.fromkeys(str(v) for v in values if v is not None))[:3]
        unique = bool(values) and None not in values and len(set(map(repr, values))) == len(values)
        columns.append({"column": name, "field": field, "samples": shown, "unique_in_sample": unique})
    if not columns and not problems:
        problems.append("List the output columns by name instead of SELECT *." if not checked else
                        "The query returns no named columns.")
    return {"sql": sql, "dialect": dialect, "columns": columns, "problems": problems, "notes": notes,
            "checked": checked}
