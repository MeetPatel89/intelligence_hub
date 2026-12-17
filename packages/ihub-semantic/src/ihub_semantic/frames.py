"""The rows of one answer as a Polars frame: what they hold (`profile`) and typed questions of them (`run`).

The summary of an answer (`insight`) is written by a model that is not given the rows. It is given the
profile, and it may ask for a `FrameQuery`: filters, groups and measures over the rows the answer returned.
A query names columns of the frame and is checked against them. No SQL and no code from a model is run.
Every output is bounded in rows, in the length of a value and in bytes, and says when it stopped short.

A frame holds what the source returned for one answer, so never more than the source's row ceiling. What the
rows the answer did not return would say is the source's to compute, not this module's.

Polars is imported here and nowhere else, when the first frame is made.
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from decimal import Decimal
import json
import math
import os
import re
from typing import Any, Literal

from pydantic import Field as PField, ValidationError, field_validator, model_validator

from .semantic_query import FilterOp, OrderBy, Scalar, Strict, rejection_reason

# The most cells a frame holds: 50,000 rows of 40 columns, or 5,000 rows of the widest dataset's 400. An answer
# with more is framed by its first rows, so a summary's memory and time do not grow with the widest answer.
MAX_CELLS = 2_000_000
# The most rows one query returns, and the most characters of one value.
QUERY_ROWS = 50
CELL_CHARS = 120
# A column's most frequent values in the profile, and how many columns are profiled; the rest are named.
TOP_VALUES = 5
PROFILED = 80
# A number with no more distinct values than this is profiled by its values too: a year, a code, a rating.
FEW_VALUES = 12
# Column names told in an error, so a model that misnamed one can correct itself.
NAMES_TOLD = 30
GRAINS = {"day": "1d", "week": "1w", "month": "1mo", "quarter": "1q", "year": "1y"}
_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?")


def _polars():
    """Polars, imported when it is first needed. A server answers several requests at once and each frame is
    small, so its thread pool is kept to a few threads unless the deployment sets POLARS_MAX_THREADS."""
    os.environ.setdefault("POLARS_MAX_THREADS", str(min(4, os.cpu_count() or 1)))
    import polars
    return polars


@dataclass(frozen=True)
class Frame:
    """The rows of one answer. `data` is a `polars.DataFrame` whose columns are numbers, booleans, dates,
    times and text; `labels` gives each column the name the person sees. `of` is how many rows the answer
    returned, which is more than the frame holds when they passed `MAX_CELLS`."""
    data: Any
    labels: dict[str, str]
    of: int = 0

    @property
    def rows(self) -> int:
        return self.data.height

    @property
    def columns(self) -> list[str]:
        return list(self.data.columns)


# ---------------------------------------------------------------- making a frame

def frame_of(columns: list, rows: list, max_cells: int | None = None) -> Frame:
    """The frame of an answer's `columns` (keys, or `{key, label}`) and `rows` (a list of rows): all of them,
    or the first that fit in `max_cells` (`MAX_CELLS` unless given).

    A column keeps the type its values have. Decimals become floats, text that is a date or a date and time in
    every row becomes one, and anything else that is not a number, a boolean or a date is told as text. Two
    columns with one key are told apart by a number."""
    pl = _polars()
    names, labels = [], {}
    for n, column in enumerate(columns or []):
        key = str((column.get("key") if isinstance(column, dict) else column) or f"column_{n + 1}")
        label = str(column.get("label") or key) if isinstance(column, dict) else key
        name, again = key, 2
        while name in labels:
            name, again = f"{key}_{again}", again + 1
        names.append(name)
        labels[name] = label
    returned = len(rows)
    cells = MAX_CELLS if max_cells is None else max_cells
    if names and returned * len(names) > cells:
        rows = rows[:max(1, cells // len(names))]
    try:
        data = pl.DataFrame(rows, schema=names, orient="row", infer_schema_length=None)
    except (pl.exceptions.PolarsError, TypeError, ValueError, OverflowError):
        # One column Polars cannot type does not cost the others theirs.
        data = pl.DataFrame([_series(pl, name, [row[i] if i < len(row) else None for row in rows])
                             for i, name in enumerate(names)])
    return Frame(_plain(pl, data), labels, returned)


def _series(pl, name: str, values: list):
    try:
        return pl.Series(name, values, strict=False)
    except (pl.exceptions.PolarsError, TypeError, ValueError, OverflowError):
        return pl.Series(name, [None if v is None else _told(v) for v in values], dtype=pl.String)


def _told(value) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"(binary, {len(value):,} bytes)"
    return str(value)


def _plain(pl, data):
    changes = []
    for name, kind in data.schema.items():
        if kind.is_decimal():
            changes.append(pl.col(name).cast(pl.Float64))
        elif kind.is_numeric() or kind.is_temporal() or kind in (pl.Boolean, pl.Null):
            continue
        elif kind == pl.String:
            if (dated := _dated(pl, data[name])) is not None:
                changes.append(dated)
        else:
            changes.append(pl.Series(name, [None if v is None else _told(v) for v in data[name].to_list()],
                                     dtype=pl.String))
    return data.with_columns(changes) if changes else data


def _dated(pl, series):
    """`series` as dates, or as dates and times, when every value it has is one; otherwise None."""
    present = series.drop_nulls()
    if not len(present) or not _DATE_TEXT.fullmatch(present[0]):
        return None
    for parse in (lambda s: s.str.to_date("%Y-%m-%d", strict=False), lambda s: s.str.to_datetime(strict=False)):
        try:
            parsed = parse(series)
        except pl.exceptions.PolarsError:
            continue
        if parsed.null_count() == series.null_count():
            return parsed
    return None


def _kind(pl, kind) -> str:
    if kind == pl.Null:
        return "empty"
    if kind == pl.Boolean:
        return "boolean"
    if kind.is_numeric():
        return "number"
    if kind in (pl.Date, pl.Datetime):
        return "date"
    return "time" if kind.is_temporal() else "text"


def _cell(value, chars: int = CELL_CHARS):
    """A value as it is told in JSON: numbers rounded, dates in ISO form, text cut at `chars`."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return round(value, 4) if abs(value) >= 1 or value == 0 else float(f"{value:.4g}")
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    text = str(value)
    return text if len(text) <= chars else text[:chars - 1] + "…"


# ---------------------------------------------------------------- what a frame holds

def profile(frame: Frame) -> dict:
    """What the rows hold, column by column: its type, how many values are empty and how many distinct; the
    range, mean, median and sum of a number; the range of a date; and the most frequent values of text, of a
    boolean and of a number with few values. A column whose values are all different has none worth telling.

    The first `PROFILED` columns are profiled and the rest are named in `unprofiled`."""
    pl = _polars()
    data, told = frame.data, []
    for name in data.columns[:PROFILED]:
        series = data[name]
        kind = _kind(pl, series.dtype)
        empty = series.null_count()
        present = len(series) - empty
        entry = {"name": name, "label": frame.labels.get(name, name), "type": kind, "empty": empty}
        if not present:
            told.append(entry)
            continue
        entry["distinct"] = distinct = series.drop_nulls().n_unique()
        if kind == "number":
            entry.update(min=_cell(series.min()), max=_cell(series.max()), mean=_cell(series.mean()),
                         median=_cell(series.median()), sum=_cell(series.sum()))
        elif kind in ("date", "time"):
            entry.update(min=_cell(series.min()), max=_cell(series.max()))
        repeats = distinct < present or distinct <= TOP_VALUES
        if repeats and (kind in ("text", "boolean") or (kind == "number" and distinct <= FEW_VALUES)):
            counted = (data.lazy().filter(pl.col(name).is_not_null()).group_by(name).agg(pl.len().alias("__n"))
                       .sort(["__n", name], descending=[True, False]).head(TOP_VALUES).collect())
            entry["top"] = [{"value": _cell(value, 40), "count": n} for value, n in counted.rows()]
        told.append(entry)
    return {"rows": data.height, "columns": told, "unprofiled": list(data.columns[PROFILED:])}


def _line(column: dict) -> str:
    name = column["name"] + (f" ({column['label']})" if column["label"] != column["name"] else "")
    parts = [f"{name}: {column['type']}"]
    if column["empty"]:
        parts.append(f"{column['empty']:,} empty")
    if "distinct" in column:
        parts.append(f"{column['distinct']:,} distinct")
    if "mean" in column:
        parts.append(f"min {column['min']}, max {column['max']}, mean {column['mean']}, median {column['median']}, "
                     f"sum {column['sum']}")
    elif "min" in column:
        parts.append(f"{column['min']} to {column['max']}")
    if column.get("top"):
        parts.append("most frequent: " + ", ".join(f"{t['value']} ({t['count']:,})" for t in column["top"]))
    return "- " + "; ".join(parts)


def profile_text(told: dict, max_chars: int = 6000) -> str:
    """A profile for a prompt, within `max_chars`, in whole lines: columns in full while they fit, the ones
    after them by name and type, and a count of the rest. A reader can tell a short list from a shortened one."""
    columns = told["columns"]
    brief = [f"{c['name']} ({c['type']})" for c in columns] + list(told.get("unprofiled") or [])
    lines = [f"{told['rows']:,} rows, {len(brief):,} columns. Columns are named as a query names them."]
    reserve = 40  # the line that counts what was left out
    used = len(lines[0]) + 1
    shown = 0
    for column in columns:
        line = _line(column)
        if used + len(line) + 1 > max_chars - reserve:
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1
    rest = brief[shown:]
    if rest:
        head = "Other columns: "
        named = []
        size = used + len(head)
        for name in rest:
            if size + len(name) + 2 > max_chars - reserve:
                break
            named.append(name)
            size += len(name) + 2
        if named:
            lines.append(head + ", ".join(named))
        if len(named) < len(rest):
            lines.append(f"and {len(rest) - len(named):,} more columns not named")
    return "\n".join(lines)


def whole(frame: Frame, byte_limit: int, max_rows: int = 30) -> dict | None:
    """Every row of a small frame, as a query would return them, or None when it has more than `max_rows`
    rows or they do not fit in `byte_limit`. A single count is its own summary: it needs no query."""
    if frame.rows > max_rows:
        return None
    table = {"columns": frame.columns, "rows": [[_cell(v) for v in row] for row in frame.data.rows()]}
    return table if _bytes(table) <= byte_limit else None


# ---------------------------------------------------------------- a typed question of the rows

class FrameFilter(Strict):
    column: str
    op: FilterOp = "in"
    values: list[Scalar] = PField(default_factory=list)


class Group(Strict):
    column: str
    grain: Literal["day", "week", "month", "quarter", "year"] | None = PField(
        default=None, description="Groups a date column by the period it falls in.")


class Measure(Strict):
    fn: Literal["count", "count_distinct", "sum", "mean", "median", "min", "max", "std", "quantile"]
    column: str | None = PField(default=None, description="Left out, count counts rows.")
    q: float | None = PField(default=None, ge=0, le=1, description="The quantile, for fn quantile: 0.9 is the 90th percentile.")
    alias: str | None = PField(default=None, max_length=60)

    @model_validator(mode="after")
    def complete(self):
        if self.fn != "count" and not self.column:
            raise ValueError(f"{self.fn} needs a column")
        if (self.fn == "quantile") != (self.q is not None):
            raise ValueError("q goes with fn quantile, and quantile needs q")
        return self


class FrameQuery(Strict):
    """With `measures` or `group_by` the query aggregates: one row per group, or one row in all. Without
    them it returns rows: the `columns` named, or all of them."""
    filters: list[FrameFilter] = PField(default_factory=list, description="All must hold.")
    group_by: list[Group] = PField(default_factory=list)
    measures: list[Measure] = PField(default_factory=list, description="Empty with group_by counts the rows of each group.")
    share: bool = PField(default=False, description="Adds each count and sum as a share of its total, 0 to 1.")
    columns: list[str] = PField(default_factory=list)
    distinct: bool = False
    order_by: list[OrderBy] = PField(default_factory=list, description="By output column.")
    limit: int = PField(default=20, ge=1, le=QUERY_ROWS)

    @field_validator("group_by", mode="before")
    @classmethod
    def group_names(cls, value):
        return [{"column": v} if isinstance(v, str) else v for v in value or []]

    @field_validator("measures", mode="before")
    @classmethod
    def measure_names(cls, value):
        return [{"fn": v} if isinstance(v, str) else v for v in value or []]

    @model_validator(mode="after")
    def one_shape(self):
        if (self.measures or self.group_by) and (self.columns or self.distinct):
            raise ValueError("columns and distinct belong to a query without measures or group_by")
        return self


_FILTER = {"type": "object", "additionalProperties": False, "required": ["column"], "properties": {
    "column": {"type": "string"},
    "op": {"type": "string", "enum": ["in", "not_in", "eq", "ne", "gt", "gte", "lt", "lte", "between", "like",
                                      "is_null", "not_null"]},
    "values": {"type": "array", "items": {"type": ["string", "number", "boolean"]},
               "description": "Dates as YYYY-MM-DD. between takes [low, high], both included. like takes one pattern with %."}}}
# The parameters of the tool a model asks a `FrameQuery` with.
QUERY_PARAMETERS = {"type": "object", "additionalProperties": False, "properties": {
    "filters": {"type": "array", "items": _FILTER, "description": "Rows to keep; all filters must hold."},
    "group_by": {"type": "array", "description": "Columns to group by. A date column may be grouped by a period.",
                 "items": {"type": "object", "additionalProperties": False, "required": ["column"], "properties": {
                     "column": {"type": "string"}, "grain": {"type": "string", "enum": list(GRAINS)}}}},
    "measures": {"type": "array", "description": "What to compute for each group, or for all rows without group_by.",
                 "items": {"type": "object", "additionalProperties": False, "required": ["fn"], "properties": {
                     "fn": {"type": "string", "enum": ["count", "count_distinct", "sum", "mean", "median", "min", "max",
                                                       "std", "quantile"]},
                     "column": {"type": "string", "description": "Needed by every fn but count."},
                     "q": {"type": "number", "description": "For quantile, 0 to 1."},
                     "alias": {"type": "string"}}}},
    "share": {"type": "boolean", "description": "Add each count and sum as a share of its total."},
    "columns": {"type": "array", "items": {"type": "string"}, "description": "Without measures: the columns to return."},
    "distinct": {"type": "boolean"},
    "order_by": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["by"],
                                            "properties": {"by": {"type": "string"}, "desc": {"type": "boolean"}}}},
    "limit": {"type": "integer", "minimum": 1, "maximum": QUERY_ROWS}}}


def _known(data, name: str) -> str:
    if name in data.columns:
        return name
    names = ", ".join(data.columns[:NAMES_TOLD])
    more = f" and {len(data.columns) - NAMES_TOLD:,} more" if len(data.columns) > NAMES_TOLD else ""
    raise ValueError(f"There is no column '{name}'. The columns are: {names}{more}.")


def _number(column: str, value):
    if isinstance(value, bool):
        raise ValueError(f"{column} is a number: {value!r} is not one")
    if isinstance(value, (int, float)):
        return value
    try:
        return int(value) if re.fullmatch(r"[+-]?\d+", value.strip()) else float(value)
    except ValueError:
        raise ValueError(f"{column} is a number: {value!r} is not one") from None


def _moment(column: str, value):
    try:
        text = str(value).strip()
        return dt.date.fromisoformat(text) if len(text) == 10 else dt.datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        raise ValueError(f"{column} is a date: write {value!r} as YYYY-MM-DD") from None


def _truth(column: str, value):
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in ("true", "false"):
        return str(value).strip().lower() == "true"
    raise ValueError(f"{column} is true or false: {value!r} is neither")


def _condition(pl, data, f: FrameFilter):
    column = _known(data, f.column)
    kind, col = data.schema[column], pl.col(column)
    if f.op in ("is_null", "not_null"):
        return col.is_null() if f.op == "is_null" else col.is_not_null()
    wanted = {"in": None, "not_in": None, "between": 2}.get(f.op, 1)
    if not f.values or (wanted and len(f.values) != wanted):
        raise ValueError(f"{f.op} on {column} takes " + ("at least one value" if wanted is None else
                                                          "[low, high]" if wanted == 2 else "one value"))
    if f.op == "like":
        if kind != pl.String:
            raise ValueError(f"like reads text: {column} is of type {_kind(pl, kind)}")
        pattern = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in str(f.values[0]))
        return col.str.contains(f"(?is)^{pattern}$")
    if kind == pl.Null:
        return pl.lit(False)
    if kind == pl.Boolean:
        values = [_truth(column, v) for v in f.values]
    elif kind.is_numeric():
        values = [_number(column, v) for v in f.values]
    elif kind in (pl.Date, pl.Datetime):
        values = [_moment(column, v) for v in f.values]
        days = all(not isinstance(v, dt.datetime) for v in values)
        if kind == pl.Datetime and days:
            col = col.dt.date()  # a date asked of a date and time means that whole day
        elif kind == pl.Datetime:
            values = [v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time()) for v in values]
        elif not days:
            values = [v.date() if isinstance(v, dt.datetime) else v for v in values]
    elif kind == pl.String:
        values = [str(v) for v in f.values]
    else:
        raise ValueError(f"{column} is of type {_kind(pl, kind)}: it can be tested with is_null and not_null only")
    first = values[0]
    return {"in": lambda: col.is_in(values), "not_in": lambda: ~col.is_in(values), "eq": lambda: col == first,
            "ne": lambda: col != first, "gt": lambda: col > first, "gte": lambda: col >= first,
            "lt": lambda: col < first, "lte": lambda: col <= first,
            "between": lambda: col.is_between(values[0], values[-1])}[f.op]()


def _group(pl, data, group: Group):
    column = _known(data, group.column)
    if not group.grain:
        return pl.col(column)
    kind = data.schema[column]
    if kind not in (pl.Date, pl.Datetime):
        raise ValueError(f"Only a date is grouped by {group.grain}: {column} is of type {_kind(pl, kind)}")
    period = pl.col(column).dt.truncate(GRAINS[group.grain])
    return (period.dt.date() if kind == pl.Datetime else period).alias(column)


def _measure(pl, data, measure: Measure):
    if measure.column is None:
        return pl.len()
    column = _known(data, measure.column)
    kind, col = data.schema[column], pl.col(column)
    if measure.fn == "count":
        return col.count()
    if measure.fn == "count_distinct":
        return col.drop_nulls().n_unique()
    if measure.fn in ("min", "max"):
        return col.min() if measure.fn == "min" else col.max()
    if kind == pl.Boolean:
        col = col.cast(pl.Int64)
    elif not kind.is_numeric():
        raise ValueError(f"{measure.fn} reads numbers: {column} is of type {_kind(pl, kind)}. Use count, count_distinct, "
                         f"min or max.")
    if measure.fn == "quantile":
        return col.quantile(measure.q, interpolation="linear")
    return getattr(col, measure.fn)()


def _bytes(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def run(frame: Frame, query: FrameQuery | dict, byte_limit: int = 6000) -> dict:
    """Answer `query` from the frame: `{columns, rows, returned, of, matched_rows}`, with a `note` when
    fewer rows are returned than there are. At most `query.limit` rows, and as many of them as fit in
    `byte_limit`. A query that names a column the frame lacks, or asks a number of text, raises ValueError
    with what to change."""
    pl = _polars()
    if not isinstance(query, FrameQuery):
        try:
            query = FrameQuery.model_validate(query)
        except ValidationError as exc:
            raise ValueError(f"Invalid query: {rejection_reason(exc)}") from None
    data = frame.data
    for f in query.filters:
        data = data.filter(_condition(pl, data, f))
    matched = data.height
    grouped = bool(query.group_by or query.measures)
    if grouped:
        keys = [_group(pl, data, g) for g in query.group_by]
        key_names = list(dict.fromkeys(g.column for g in query.group_by))
        if len(key_names) != len(keys):
            raise ValueError("group_by names a column twice")
        measures, taken = [], set(key_names)
        for measure in query.measures or [Measure(fn="count")]:
            alias = base = measure.alias or (f"{measure.fn}_{measure.column}" if measure.column else "count")
            again = 2
            while alias in taken:
                alias, again = f"{base}_{again}", again + 1
            taken.add(alias)
            measures.append((measure, alias))
        computed = [_measure(pl, data, m).alias(alias) for m, alias in measures]
        out = data.group_by(keys, maintain_order=True).agg(computed) if keys else data.select(computed)
        if query.share:
            for measure, alias in measures:
                if measure.fn in ("count", "sum"):
                    total = out[alias].sum()
                    out = out.with_columns((pl.col(alias) / total if total else pl.lit(None, dtype=pl.Float64))
                                           .alias(f"{alias}_share"))
        if keys and not query.order_by:
            # Periods in order; otherwise the largest groups first. Keys break ties, so the order is the same each time.
            if any(g.grain for g in query.group_by):
                out = out.sort(key_names, nulls_last=True)
            else:
                first = measures[0][1]
                out = out.sort([first, *key_names], descending=[True, *[False] * len(key_names)], nulls_last=True)
    else:
        names = [_known(data, name) for name in query.columns] or data.columns
        out = data.select(list(dict.fromkeys(names)))
        if query.distinct:
            out = out.unique(maintain_order=True)
    if query.order_by:
        for order in query.order_by:
            if order.by not in out.columns:
                raise ValueError(f"order_by '{order.by}' is not an output column. They are: {', '.join(out.columns[:NAMES_TOLD])}.")
        out = out.sort([o.by for o in query.order_by], descending=[o.desc for o in query.order_by], nulls_last=True)
    total = out.height
    result = {"columns": list(out.columns), "rows": [], "returned": 0, "of": total, "matched_rows": matched}
    room = byte_limit - _bytes(result) - 160  # the note
    rows = []
    for row in out.head(query.limit).rows():
        told = [_cell(v) for v in row]
        room -= _bytes(told) + 1
        if room < 0:
            break
        rows.append(told)
    if total and not rows:
        raise ValueError("One row of this query does not fit in a result. Name fewer columns.")
    result.update(rows=rows, returned=len(rows))
    if len(rows) < total:
        what = "groups" if grouped and query.group_by else "rows"
        why = "the limit" if len(rows) == query.limit else "the size of a result"
        result["note"] = (f"The first {len(rows):,} of {total:,} {what}, by {why}. Narrow the query with filters or "
                          f"aggregate it to see the rest.")
    return result
