"""Checks of a model against its source data: key uniqueness, mapped values and declared cardinality.

Each check reads at most `config.CHECK_MAX_ROWS` rows of a dataset (its first rows, after its filter and
de-duplication) and says how many it read, so a check costs the same on a table of a thousand rows and on one of a
hundred million. A violation among the rows read is reported as usual, saying which rows it was found in. A check
that stops at the limit never passes silently: the dataset gets an `info` issue saying how many rows were checked,
since the rows after them may still break a rule. See docs/scale.md (B-3).
"""

from __future__ import annotations

from . import config
from .compiler import PlanError, dataset_select, q
from .db import QueryRejected, run_source_query
from .model import Model, value_groups
from .technical import dataset_match_stats


def issue(level: str, element: str, message: str, check: str) -> dict:
    return {"level": level, "element": element, "message": message, "check": check}


def first_rows(ds: dict, rows: int) -> str:
    """The dataset's first `rows` rows as a derived table: all that a check reads."""
    return f"(SELECT * FROM ({dataset_select(ds)}) AS p LIMIT {int(rows)})"


def rows_read(ds: dict, rows: int) -> int:
    """How many of the dataset's first `rows` rows exist: `rows` when the dataset has at least that many."""
    return int(run_source_query(f"SELECT COUNT(*) FROM {first_rows(ds, rows)} AS d")["rows"][0][0] or 0)


def duplicate_keys(ds: dict, fields: list[str], rows: int) -> dict:
    """Values of `fields` held by more than one of the dataset's first `rows` rows, NULLs comparing equal, and
    how many rows were read. One statement."""
    cols = ", ".join(q(f) for f in fields)
    read, duplicates = run_source_query(
        f"SELECT COALESCE(SUM(n), 0), SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END) FROM "
        f"(SELECT COUNT(*) AS n FROM {first_rows(ds, rows)} AS d GROUP BY {cols}) AS g")["rows"][0]
    return {"rows_read": int(read or 0), "duplicates": int(duplicates or 0)}


def unmapped_values(ds: dict, field: str, known: set[str], rows: int, top: int = 50) -> list[tuple]:
    """The most frequent non-NULL values of `field` in the dataset's first `rows` rows that `known` lacks, with
    their row counts. One statement."""
    col = q(field)
    found = run_source_query(
        f"SELECT {col}, COUNT(*) AS frequency FROM {first_rows(ds, rows)} AS d WHERE {col} IS NOT NULL "
        f"GROUP BY {col} ORDER BY frequency DESC LIMIT {int(top)}")["rows"]
    return [(v, n) for v, n in found if str(v) not in known]


def dataset_issues(model: Model, ds: dict, rows: int) -> list[dict]:
    """Key uniqueness and unmapped values of one dataset, over its first `rows` rows."""
    ref, out = model.ref(ds["name"]), []
    mapped = [(f, m) for f in ds["fields"] if (m := model.value_mapping(f.get("value_mapping")))]
    if not ds["primary_key"] and not mapped:
        return out
    read = None
    if ds["primary_key"]:
        found = duplicate_keys(ds, ds["primary_key"], rows)
        read = found["rows_read"]
        if found["duplicates"]:
            out.append(issue("error", ref, f"Primary key ({', '.join(ds['primary_key'])}) is not unique: "
                                           f"{found['duplicates']} duplicated key(s){_within(read, rows)}", "identity"))
    if mapped and read is None:
        read = rows_read(ds, rows)
    for f, mapping in mapped:
        known = {str(c) for codes in value_groups(mapping).values() for c in codes}
        unknown = unmapped_values(ds, f["name"], known, rows)
        if unknown:
            desc = ", ".join(f"{v} ({n} rows)" for v, n in unknown[:5])
            out.append(issue("warning", f"{ref}/fields/{f['name']}",
                             f"Values in data with no mapping in “{mapping['label']}”{_within(read, rows)}: {desc}",
                             "values"))
    if read >= rows:
        out.append(issue("info", ref, f"Data checks read the first {rows:,} rows of {ds['label']}; the rows after "
                                      "them were not checked", "data"))
    return out


def relationship_issues(model: Model, rel: dict, rows: int) -> list[dict]:
    """Whether the data bears out a relationship's declared cardinality, over each side's first `rows` rows.
    Only a declared many-to-one or one-to-one says something the data can contradict."""
    declared, ref = rel["cardinality"], f"relationship:{rel['name']}"
    if declared not in ("many_to_one", "one_to_one"):
        return []
    stats = dataset_match_stats(model, rel["from"], rel["to"], list(zip(rel["from_columns"], rel["to_columns"])),
                                max_rows=rows)
    target = model.dataset(rel["to"])["label"]
    if not stats["right_key_unique"]:
        within = f" in its first {rows:,} rows" if stats["right_truncated"] else ""
        return [issue("error", ref, f"Declared {declared.replace('_', ' ')} but {target} has several rows per key"
                                    f"{within} (max {stats['matches_per_left']['max']})", "cardinality")]
    if stats["right_truncated"]:
        return [issue("info", ref, f"Declared {declared.replace('_', ' ')}: no key repeats in the first {rows:,} rows "
                                   f"of {target}; the rows after them were not checked", "cardinality")]
    return []


def data_issues(model: Model, only: set[str] | None = None, rows: int | None = None) -> list[dict]:
    """Data checks of the model's datasets and relationships, or of those that involve a dataset in `only`, each
    reading at most `rows` (default `config.CHECK_MAX_ROWS`) rows of a dataset."""
    rows = int(rows or config.CHECK_MAX_ROWS)
    out = []
    for ds in model.datasets():
        if only is not None and ds["name"] not in only:
            continue
        try:
            out += dataset_issues(model, ds, rows)
        except (QueryRejected, PlanError) as e:
            out.append(issue("error", model.ref(ds["name"]), f"Data check failed: {e}", "data"))
    for rel in model.all("relationship"):
        if only is not None and not ({rel["from"], rel["to"]} & only):
            continue
        if not model.dataset(rel["from"]) or not model.dataset(rel["to"]):
            continue
        try:
            out += relationship_issues(model, rel, rows)
        except (QueryRejected, PlanError) as e:
            out.append(issue("error", f"relationship:{rel['name']}", f"Data check failed: {e}", "data"))
    return out


def _within(read: int, rows: int) -> str:
    return f" in the first {rows:,} rows" if read >= rows else ""

