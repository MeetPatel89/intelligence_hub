"""Technical catalog: discovered schema, samples, and bounded profiling used as evidence."""

from __future__ import annotations

import re

from sqlalchemy.exc import SQLAlchemyError

from . import config
from .compiler import dataset_select, q
from .db import run_source_query, source_schema, source_table
from .sources import active_source
from .model import Model, is_raw


TYPE_PATTERNS = [(r"bool|bit\b", "Boolean"), (r"datetimeoffset|timestamptz|with time zone", "DateTimeTz"),
                 (r"datetime|timestamp", "DateTime"), (r"^date$", "Date"), (r"^time", "Time"),
                 (r"int\b|integer|bigint|smallint|tinyint", "Integer"), (r"decimal|numeric|money", "Decimal"),
                 (r"float|real|double", "Float"), (r"char|text|string|clob|uniqueidentifier", "String")]


def datatype(sql_type: str | None) -> str | None:
    """Ossie datatype for a discovered column type, when it is clear."""
    t = (sql_type or "").lower().strip()
    return next((name for pattern, name in TYPE_PATTERNS if re.search(pattern, t)), None)


PAGE_LIMIT = 200  # most tables one page of the listing returns


def table_page(model: Model | None = None, domain: str | None = None, *, query: str = "", offset: int = 0,
               limit: int = 50, published: Model | None = None) -> dict:
    """One page of source tables, searched on the server, so a response never grows with the schema.

    Tables whose name contains `query` come first, then tables with a column whose name contains it (with up to
    three `matched_columns`), each group by name. A row has the table's `name`, `column_count`, `row_count` where
    known and `row_count_estimated`, the `dataset` that publishes it in `domain` and `draft` when that dataset exists
    only in the change set (`published` is the published model; None means nothing is a draft). `total` counts the
    tables that match; `published_count` and `draft_count` count the schema's tables bound in `domain`. `discovery`
    is the source's discovery status: while the first read runs (`reading`) or after a read that stopped early
    (`partial`) the page covers only the tables read so far. Columns and keys are in `table_detail`. Row counts are
    read for the page's tables only."""
    limit, offset = max(1, min(int(limit), PAGE_LIMIT)), max(0, int(offset))
    tables = source_schema()
    names, columns_text = _search_index(tables)
    needle = query.strip().casefold()
    if needle:
        by_name = [i for i, name in enumerate(names) if needle in name]
        matched = by_name + [i for i, text in enumerate(columns_text) if needle in text and needle not in names[i]]
    else:
        matched = range(len(tables))
    rows = []
    for i in matched[offset:offset + limit]:
        t = tables[i]
        row = {"name": t["name"], "column_count": len(t["columns"])}
        if needle and needle not in names[i]:
            row["matched_columns"] = [c["name"] for c in t["columns"] if needle in c["name"].casefold()][:3]
        rows.append(row)
    _annotate(rows, model, domain, published)
    bound = _bindings(model, domain)
    present = set(names)
    in_schema = {t: d for t, d in bound.items() if t.casefold() in present}
    drafts = sum(1 for d in in_schema.values() if published is not None and not published.dataset(d["name"]))
    return {"tables": rows, "total": len(matched), "offset": offset, "limit": limit,
            "published_count": len(in_schema) - drafts, "draft_count": drafts,
            "discovery": active_source().discovery_status()}


def table_detail(name: str, model: Model | None = None, domain: str | None = None,
                 published: Model | None = None) -> dict:
    """One source table with its columns (each with its Ossie `datatype`), keys, row count, column count and the
    dataset that publishes it, as in `table_page`."""
    t = source_table(name)
    if t is None:
        raise ValueError(f"Unknown table {name}")
    for c in t["columns"]:
        c["datatype"] = datatype(c.get("type"))
    t["column_count"] = len(t["columns"])
    _annotate([t], model, domain, published)
    return t


def _annotate(rows: list[dict], model: Model | None, domain: str | None, published: Model | None) -> None:
    """Add row counts and dataset bindings to rows of the listing, reading counts for these tables only."""
    source = active_source()
    try:
        counts = source.row_counts([r["name"] for r in rows]) if rows else {}
    except SQLAlchemyError:
        counts = {}
    bound = _bindings(model, domain)
    for r in rows:
        r["row_count"] = counts.get(r["name"])
        r["row_count_estimated"] = source.row_counts_estimated and r["row_count"] is not None
        ds = bound.get(r["name"].lower())
        r["dataset"] = ds["name"] if ds else None
        r["draft"] = bool(ds and published is not None and not published.dataset(ds["name"]))


def _bindings(model: Model | None, domain: str | None) -> dict[str, dict]:
    """The dataset bound to each source table in `domain`, by lowercased table name, as
    `Model.dataset_for_table` chooses it: a raw binding first."""
    if model is None:
        return {}
    found: dict[str, list[dict]] = {}
    for d in model.datasets(domain):
        found.setdefault(d["source"].lower().split(".")[-1], []).append(d)
    return {t: next(iter([d for d in ds if is_raw(d)] + ds)) for t, ds in found.items()}


_INDEX: tuple[str, tuple[list[str], list[str]]] | None = None


def _search_index(tables) -> tuple[list[str], list[str]]:
    """Casefolded table names and column names, kept for one revision of the snapshot (`Tables.tag`). The names
    are what a search of the schema needs of it; the tables themselves are read for the page shown."""
    global _INDEX
    tag = getattr(tables, "tag", None)
    cached = _INDEX
    if cached is None or tag is None or cached[0] != tag:
        names, columns_text = [], []
        for t in tables:
            names.append(t["name"].casefold())
            columns_text.append("\x00".join(c["name"].casefold() for c in t["columns"]))
        cached = (tag, (names, columns_text))
        if tag is not None:
            _INDEX = cached
    return cached[1]


def columns(table: str) -> list[dict]:
    """One table's columns with their source type and Ossie `datatype`, read from metadata only: no rows are counted
    or read, so a dataset page can show its fields' default types cheaply. `table` may be schema-qualified."""
    found = active_source().metadata({table.split(".")[-1]})
    if not found:
        raise ValueError(f"Unknown table {table}")
    return [{**c, "datatype": datatype(c.get("type"))} for c in found[0]["columns"]]


def sample(table: str, n: int = 20) -> dict:
    if not _known(table):
        raise ValueError(f"Unknown table {table}")
    return run_source_query(f"SELECT * FROM {q(table)} LIMIT {int(n)}", max_rows=n)


def _from_for(table: str | None = None, dataset: dict | None = None) -> str:
    if dataset:
        return f"({dataset_select(dataset)})"
    if not _known(table):
        raise ValueError(f"Unknown table {table}")
    return q(table)


def _known(table: str | None) -> dict | None:
    """The source table spelled exactly `table`, or None."""
    found = source_table(table) if table else None
    return found if found and found["name"] == table else None


def _first_rows(src: str, rows: int) -> str:
    """The first `rows` rows of a table or dataset as a derived table: all that a profile or key check reads, so
    its cost is bounded by `rows` and not by the size of the table."""
    return f"(SELECT * FROM {src} AS p LIMIT {int(rows)})"


def profile(column: str, table: str | None = None, dataset: dict | None = None, top: int = 15,
            max_rows: int | None = None) -> dict:
    """Row, empty and distinct counts of a column and its most frequent values, over the first `max_rows` rows of
    the table or dataset (`config.CHECK_MAX_ROWS` when omitted). `truncated` says the limit was reached: the
    figures then describe those `rows_limit` rows, not the whole table."""
    _check_column(column, table, dataset)
    limit = max_rows or config.CHECK_MAX_ROWS
    src = _first_rows(_from_for(table, dataset), limit)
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
        "rows_limit": limit,
        "truncated": (stats[0] or 0) >= limit,
    }


def key_check(dataset: dict, fields: list[str], examples: int = 3, max_rows: int | None = None) -> dict:
    """How many rows the dataset has, and how many of them share their values of `fields` with another row.

    Counts follow the dataset as defined (its filter, and its de-duplication when rows are distinct combinations).
    `source_rows` counts rows before de-duplication. When values repeat, `identical` counts the distinct rows across
    all fields (equal to `keys` when every repeat is an identical copy) and `examples` shows the most repeated values.
    When the repeated rows are not identical copies, `differences` names the other fields that tell them apart:
    `groups` counts the repeated key values whose rows hold more than one value of the field, and `completes` says
    the field alone gives each of those rows its own value, so adding it to `fields` makes them a key.
    NULLs compare equal, as in the validation check of the primary key.

    Every statement reads the dataset's first `max_rows` rows (`config.CHECK_MAX_ROWS` when omitted). `truncated`
    says the dataset has at least that many, so the counts describe those `rows_limit` rows: a repeat found there
    is real, and no repeat there does not prove the key over the rows after them."""
    for f in fields:
        _check_column(f, None, dataset)
    limit = max_rows or config.CHECK_MAX_ROWS
    src = _first_rows(_from_for(dataset=dataset), limit)
    total = run_source_query(f"SELECT COUNT(*) FROM {src} AS s")["rows"][0][0]
    source_rows = total
    if dataset.get("distinct"):
        every = {k: v for k, v in dataset.items() if k != "distinct"}
        source_rows = run_source_query(
            f"SELECT COUNT(*) FROM {_first_rows(_from_for(dataset=every), limit)} AS s")["rows"][0][0]
    out = {"rows": total, "source_rows": source_rows, "fields": fields, "keys": None, "repeated": None, "unique": None,
           "identical": None, "examples": [], "differences": [], "rows_limit": limit,
           "truncated": max(total or 0, source_rows or 0) >= limit}
    if not fields:
        return out
    cols = ", ".join(q(f) for f in fields)
    keys, repeated = run_source_query(
        f"SELECT COUNT(*), SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END) FROM "
        f"(SELECT COUNT(*) AS n FROM {src} AS s GROUP BY {cols}) AS k")["rows"][0]
    out.update(keys=keys, repeated=repeated or 0, unique=not repeated)
    if repeated:
        every_field = ", ".join(q(f["name"]) for f in dataset["fields"])
        out["identical"] = run_source_query(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT {every_field} FROM {src} AS s) AS d")["rows"][0][0]
        top = run_source_query(f"SELECT {cols}, COUNT(*) AS n FROM {src} AS s GROUP BY {cols} HAVING COUNT(*) > 1 "
                               f"ORDER BY n DESC LIMIT {max(1, min(int(examples), 20))}")["rows"]
        out["examples"] = [{"values": list(r[:-1]), "rows": r[-1]} for r in top]
        if out["identical"] != keys:
            out["differences"] = _differences(src, dataset, fields, cols, repeated)
    return out


def _differences(src: str, dataset: dict, fields: list[str], cols: str, repeated: int) -> list[dict]:
    """For each field outside `fields`, how many repeated key values have rows that differ in it, in one scan."""
    others = [f["name"] for f in dataset["fields"] if f["name"] not in fields]
    if not others:
        return []
    # Distinct values per key, a NULL counting as one more value, as GROUP BY and DISTINCT count it.
    per_key = ", ".join(f"COUNT(DISTINCT {q(f)}) + MAX(CASE WHEN {q(f)} IS NULL THEN 1 ELSE 0 END) AS v{i}"
                        for i, f in enumerate(others))
    totals = ", ".join(f"SUM(CASE WHEN v{i} > 1 THEN 1 ELSE 0 END), SUM(CASE WHEN v{i} = n THEN 1 ELSE 0 END)"
                       for i in range(len(others)))
    row = run_source_query(f"SELECT {totals} FROM (SELECT COUNT(*) AS n, {per_key} FROM {src} AS s "
                           f"GROUP BY {cols} HAVING COUNT(*) > 1) AS g")["rows"][0]
    found = [{"field": f, "groups": row[2 * i] or 0, "completes": (row[2 * i + 1] or 0) == repeated}
             for i, f in enumerate(others)]
    return sorted((d for d in found if d["groups"]), key=lambda d: (not d["completes"], -d["groups"]))


def _check_column(column: str, table: str | None, dataset: dict | None):
    names = {f["name"] for f in dataset["fields"]} if dataset else {
        c["name"] for c in (_known(table) or {}).get("columns", [])}
    if column not in names:
        raise ValueError(f"Unknown column {column}")


def sample_values(column: str, table: str | None = None, dataset: dict | None = None, n: int = 10) -> dict:
    """Up to `n` distinct values of a column among the first `config.CHECK_MAX_ROWS` rows."""
    _check_column(column, table, dataset)
    n = max(1, min(int(n), 50))
    src = _first_rows(_from_for(table, dataset), config.CHECK_MAX_ROWS)
    result = run_source_query(f"SELECT DISTINCT {q(column)} FROM {src} AS s LIMIT {n}", max_rows=n)
    return {"column": column, "values": [row[0] for row in result["rows"]], "limit": n}


def match_stats(left_from: str, right_from: str, pairs: list[tuple[str, str]], max_rows: int | None = None) -> dict:
    """Evidence for a relationship: uniqueness on each side, match rate, and matches per left row.

    Three statements, none correlated: matches per left row come from a join against the right side grouped by its
    key. With `max_rows`, each side is read only up to its first `max_rows` rows; `left_truncated` and
    `right_truncated` say a side reached the limit, so the figures describe those rows only (a left row whose match
    lies past the right side's limit counts as unmatched)."""
    if max_rows is not None:
        left_from = f"(SELECT * FROM {left_from} AS p LIMIT {int(max_rows)})"
        right_from = f"(SELECT * FROM {right_from} AS p LIMIT {int(max_rows)})"
    lcols = ", ".join(q(a) for a, _ in pairs)
    rcols = ", ".join(q(b) for b in dict.fromkeys(b for _, b in pairs))
    on = " AND ".join(f"r.{q(b)} = l.{q(a)}" for a, b in pairs)
    left_max = run_source_query(
        f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) AS n FROM {left_from} AS s GROUP BY {lcols}) AS grouped_left")["rows"][0][0]
    right_max, right_rows = run_source_query(
        f"SELECT COALESCE(MAX(n), 0), COALESCE(SUM(n), 0) FROM "
        f"(SELECT COUNT(*) AS n FROM {right_from} AS s GROUP BY {rcols}) AS grouped_right")["rows"][0]
    per_left = run_source_query(
        f"SELECT COUNT(*), SUM(CASE WHEN r.n IS NULL THEN 1 ELSE 0 END), MIN(COALESCE(r.n, 0)), MAX(COALESCE(r.n, 0)), "
        f"AVG(CAST(COALESCE(r.n, 0) AS FLOAT)) FROM {left_from} AS l LEFT JOIN "
        f"(SELECT {rcols}, COUNT(*) AS n FROM {right_from} AS s GROUP BY {rcols}) AS r ON {on}"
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
        "right_rows": int(right_rows or 0),
        "left_truncated": max_rows is not None and total >= max_rows,
        "right_truncated": max_rows is not None and int(right_rows or 0) >= max_rows,
        "rows_limit": max_rows,
        "unmatched_left": unmatched or 0,
        "unmatched_share": round((unmatched or 0) / total, 3) if total else 0,
        "matches_per_left": {"min": mn, "max": mx, "avg": round(avg or 0, 2)},
        "left_key_unique": left_unique,
        "right_key_unique": right_unique,
        "observed_cardinality": observed,
    }


def dataset_match_stats(model: Model, ds_id: str, target_id: str, pairs: list[tuple[str, str]],
                        max_rows: int | None = None) -> dict:
    """`match_stats` between two datasets, reading each one's first `max_rows` rows (`config.CHECK_MAX_ROWS` when
    omitted)."""
    ds, target = model.dataset(ds_id), model.dataset(target_id)
    return match_stats(_from_for(dataset=ds), _from_for(dataset=target), pairs, max_rows or config.CHECK_MAX_ROWS)


def table_match_stats(left_table: str, right_table: str, pairs: list[tuple[str, str]],
                      max_rows: int | None = None) -> dict:
    """`match_stats` between two source tables, reading each one's first `max_rows` rows (`config.CHECK_MAX_ROWS`
    when omitted)."""
    return match_stats(_from_for(left_table), _from_for(right_table), pairs, max_rows or config.CHECK_MAX_ROWS)
