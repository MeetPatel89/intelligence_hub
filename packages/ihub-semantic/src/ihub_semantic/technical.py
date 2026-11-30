"""Technical catalog: discovered schema, samples, and bounded profiling used as evidence."""

from __future__ import annotations

from .compiler import dataset_select, q
from .db import run_source_query, source_schema
from .model import Model


def tables(model: Model | None = None, domain: str | None = None) -> list[dict]:
    """Source tables, each with the dataset that publishes it in `domain` (any domain when omitted)."""
    out = source_schema()
    if model:
        for t in out:
            ds = model.dataset_for_table(t["name"], domain)
            t["dataset"] = ds["name"] if ds else None
    return out


def sample(table: str, n: int = 20) -> dict:
    names = {t["name"] for t in source_schema()}
    if table not in names:
        raise ValueError(f"Unknown table {table}")
    return run_source_query(f"SELECT * FROM {q(table)} LIMIT {int(n)}", max_rows=n)


def _from_for(table: str | None = None, dataset: dict | None = None) -> str:
    if dataset:
        return f"({dataset_select(dataset)})"
    names = {t["name"] for t in source_schema()}
    if table not in names:
        raise ValueError(f"Unknown table {table}")
    return q(table)


def profile(column: str, table: str | None = None, dataset: dict | None = None, top: int = 15) -> dict:
    _check_column(column, table, dataset)
    src = _from_for(table, dataset)
    col = q(column)
    stats = run_source_query(
        f"SELECT COUNT(*), SUM(CASE WHEN {col} IS NULL THEN 1 ELSE 0 END), COUNT(DISTINCT {col}) FROM {src} AS s"
    )["rows"][0]
    top = run_source_query(
        f"SELECT {col} AS value, COUNT(*) AS n FROM {src} AS s GROUP BY {col} ORDER BY n DESC, 1 LIMIT {max(1, min(int(top), 200))}"
    )["rows"]
    return {
        "column": column,
        "rows": stats[0],
        "nulls": stats[1] or 0,
        "distinct": stats[2],
        "top_values": [{"value": v, "count": n} for v, n in top],
    }


def key_check(dataset: dict, fields: list[str]) -> dict:
    """How many rows the dataset has, and how many of them share their values of `fields` with another row.

    Counts follow the dataset as defined (its filter, and its de-duplication when rows are distinct combinations).
    NULLs compare equal, as in the validation check of the primary key."""
    for f in fields:
        _check_column(f, None, dataset)
    src = _from_for(dataset=dataset)
    total = run_source_query(f"SELECT COUNT(*) FROM {src} AS s")["rows"][0][0]
    if not fields:
        return {"rows": total, "fields": [], "keys": None, "repeated": None, "unique": None}
    cols = ", ".join(q(f) for f in fields)
    keys, repeated = run_source_query(
        f"SELECT COUNT(*), SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END) FROM "
        f"(SELECT COUNT(*) AS n FROM {src} AS s GROUP BY {cols}) AS k")["rows"][0]
    return {"rows": total, "fields": fields, "keys": keys, "repeated": repeated or 0, "unique": not repeated}


def _check_column(column: str, table: str | None, dataset: dict | None):
    names = {f["name"] for f in dataset["fields"]} if dataset else {
        c["name"] for t in source_schema() if t["name"] == table for c in t["columns"]}
    if column not in names:
        raise ValueError(f"Unknown column {column}")


def sample_values(column: str, table: str | None = None, dataset: dict | None = None, n: int = 10) -> dict:
    _check_column(column, table, dataset)
    n = max(1, min(int(n), 50))
    result = run_source_query(f"SELECT DISTINCT {q(column)} FROM {_from_for(table, dataset)} AS s LIMIT {n}", max_rows=n)
    return {"column": column, "values": [row[0] for row in result["rows"]], "limit": n}


def match_stats(left_from: str, right_from: str, pairs: list[tuple[str, str]]) -> dict:
    """Evidence for a relationship: uniqueness on each side, match rate, and matches per left row."""
    lcols = ", ".join(q(a) for a, _ in pairs)
    rcols = ", ".join(q(b) for _, b in pairs)
    on = " AND ".join(f"r.{q(b)} = l.{q(a)}" for a, b in pairs)
    left_max = run_source_query(
        f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) n FROM {left_from} AS s GROUP BY {lcols}) AS grouped_left")["rows"][0][0]
    right_max = run_source_query(
        f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) n FROM {right_from} AS s GROUP BY {rcols}) AS grouped_right")["rows"][0][0]
    per_left = run_source_query(
        f"""SELECT COUNT(*), SUM(CASE WHEN m = 0 THEN 1 ELSE 0 END), MIN(m), MAX(m), AVG(CAST(m AS FLOAT)) FROM (
              SELECT (SELECT COUNT(*) FROM {right_from} AS r WHERE {on}) AS m FROM {left_from} AS l) AS per_row"""
    )["rows"][0]
    total, unmatched, mn, mx, avg = per_left
    left_unique, right_unique = left_max <= 1, right_max <= 1
    if left_unique and right_unique:
        observed = "one_to_one"
    elif right_unique:
        observed = "many_to_one"
    elif left_unique:
        observed = "one_to_many"
    else:
        observed = "many_to_many"
    return {
        "left_rows": total,
        "unmatched_left": unmatched or 0,
        "unmatched_share": round((unmatched or 0) / total, 3) if total else 0,
        "matches_per_left": {"min": mn, "max": mx, "avg": round(avg or 0, 2)},
        "left_key_unique": left_unique,
        "right_key_unique": right_unique,
        "observed_cardinality": observed,
    }


def dataset_match_stats(model: Model, ds_id: str, target_id: str, pairs: list[tuple[str, str]]) -> dict:
    ds, target = model.dataset(ds_id), model.dataset(target_id)
    return match_stats(_from_for(dataset=ds), _from_for(dataset=target), pairs)


def table_match_stats(left_table: str, right_table: str, pairs: list[tuple[str, str]]) -> dict:
    return match_stats(_from_for(left_table), _from_for(right_table), pairs)
