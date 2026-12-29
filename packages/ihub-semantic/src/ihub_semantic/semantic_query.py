"""The typed semantic query an agent proposes. A deterministic compiler turns it into SQL.

Neither the agent nor the user writes SQL: they name catalog objects (datasets, fields,
relationships, metrics, verified queries) and the compiler checks every name against the catalog before
it builds SQL for the source's dialect. The shape follows the common semantic-layer query models (dbt
MetricFlow and its MCP `query_metrics`, Cube's query JSON, the Ossie wide-table query draft): named
measures and fields, structured filters, order and limit.

- `RowsQuery` returns rows of one dataset. Filters are an AND-list. A related dataset can
  restrict rows (`related`: EXISTS / NOT EXISTS) or contribute columns (`include`). Whether `include`
  keeps one row per base row follows from the relationship's direction and cardinality, and the answer's
  trace says so when it does not. A count is grouped by the dataset's fields or by fields one relationship
  away that keeps one row for each row.
- `MetricQuery` evaluates metrics, optionally grouped by dimensions. In this release every metric has
  the same home dataset, and dimensions are its fields or fields reached along many-to-one relationships.

A field is named by its bare name. `dataset.field`, the way the catalog writes one, is read as the same field
where the dataset is the one the name applies to, and a group or a dimension reaches a related dataset's
field as `relationship.field` or `dataset.field` (`compiler.resolve_field`, `compiler.normalize_fields`).
- `VerifiedCall` runs a verified query as written, with values for its declared parameters.
"""

from __future__ import annotations

from types import NoneType
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field as PField, ValidationError, field_validator, model_validator

from . import config

Scalar = str | int | float | bool
FilterOp = Literal["in", "not_in", "eq", "ne", "gt", "gte", "lt", "lte", "between", "like", "is_null", "not_null"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def null_means_left_out(cls, data):
        """A key sent as null is read as left out when its field has a default and null is not one of its
        values. A model shown a shape tends to write every key of it."""
        if not isinstance(data, dict):
            return data
        fields = cls.model_fields
        return {key: value for key, value in data.items() if value is not None or key not in fields
                or fields[key].is_required() or NoneType in get_args(fields[key].annotation)}


class Filter(Strict):
    field: str = PField(description="Field of the dataset the filter applies to.")
    op: FilterOp = "in"
    values: list[Scalar] = PField(default_factory=list, description="Stored codes. A value-mapping label or synonym is replaced "
                                 "by its codes when the plan is checked (`planner.hold_values`).")
    resolved_from: str | None = PField(default=None, description="Set by the planner for the trace.")


class Related(Strict):
    """Keep rows that have (exists) or have no (not exists) a matching row across a relationship."""
    relationship: str
    exists: bool = True
    where: list[Filter] = PField(default_factory=list, description="Filters on the related dataset.")


class Include(Strict):
    """Add columns of the related dataset."""
    relationship: str
    columns: list[str] = PField(default_factory=list, description="Related fields; empty means its defaults.")
    where: list[Filter] = PField(default_factory=list)
    keep_unmatched: bool | None = PField(default=None, description="None follows the relationship's join_type.")
    overridden: str | None = None


class RowCount(Strict):
    group_by: list[str] = PField(default_factory=list, description="Fields of the dataset, or relationship.field "
                                "(dataset.field) across a many-to-one or one-to-one relationship.")


class OrderBy(Strict):
    by: str
    desc: bool = False


class RowsQuery(Strict):
    type: Literal["rows"] = "rows"
    dataset: str = PField(description="A dataset.")
    columns: list[str] = PField(default_factory=list, description="Fields to show; empty means the defaults.")
    distinct: bool = False
    filters: list[Filter] = PField(default_factory=list)
    related: list[Related] = PField(default_factory=list)
    include: list[Include] = PField(default_factory=list)
    count: RowCount | None = None
    order_by: list[OrderBy] = PField(default_factory=list)
    limit: int = PField(default=config.ANSWER_ROWS, ge=1, le=config.ANSWER_MAX_ROWS)


class MetricRef(Strict):
    metric: str
    alias: str | None = None


class Dimension(Strict):
    field: str = PField(description="Field of the home dataset, or relationship.field (dataset.field) across a "
                                    "many-to-one or one-to-one relationship.")
    grain: Literal["day", "week", "month", "quarter", "year"] | None = None
    alias: str | None = None


class MetricQuery(Strict):
    type: Literal["metric"] = "metric"
    metrics: list[MetricRef] = PField(min_length=1)
    dimensions: list[Dimension] = PField(default_factory=list)
    filters: list[Filter] = PField(default_factory=list, description="Filters on the home dataset.")
    related: list[Related] = PField(default_factory=list)
    order_by: list[OrderBy] = PField(default_factory=list)
    limit: int = PField(default=config.ANSWER_ROWS, ge=1, le=config.ANSWER_MAX_ROWS)

    @field_validator("metrics", mode="before")
    @classmethod
    def metric_names(cls, value):
        return [{"metric": v} if isinstance(v, str) else v for v in value or []]

    @field_validator("dimensions", mode="before")
    @classmethod
    def dimension_names(cls, value):
        return [{"field": v} if isinstance(v, str) else v for v in value or []]


class VerifiedCall(Strict):
    type: Literal["verified"] = "verified"
    query: str = PField(description="A verified query.")
    parameters: dict[str, Scalar] = PField(default_factory=dict)


SemanticQuery = Annotated[RowsQuery | MetricQuery | VerifiedCall, PField(discriminator="type")]
_ADAPTER = None


def parse_query(data: dict) -> RowsQuery | MetricQuery | VerifiedCall:
    from pydantic import TypeAdapter
    global _ADAPTER
    if _ADAPTER is None:
        _ADAPTER = TypeAdapter(SemanticQuery)
    data = dict(data)
    data.setdefault("type", "metric" if "metrics" in data else "verified" if "query" in data else "rows")
    return _ADAPTER.validate_python(data)


def rejection_reason(exc: Exception) -> str:
    """Why a query was rejected, in one line its author can act on. A query that does not fit the schema names
    each field at fault; pydantic's own first line gives only a count."""
    if isinstance(exc, ValidationError):
        found = exc.errors(include_url=False, include_context=False, include_input=False)
        lines = []
        for error in found[:3]:
            where = [str(part) for part in error["loc"]]
            if len(where) > 1 and where[0] in ("rows", "metric", "verified"):
                where = where[1:]  # the query type it was read as
            lines.append(f"{'.'.join(where)}: {error['msg']}" if where else error["msg"])
        if len(found) > 3:
            lines.append(f"and {len(found) - 3} more")
        return "; ".join(lines)[:500]
    return str(exc).splitlines()[0][:500] if str(exc).strip() else type(exc).__name__


FILTER_TEXT = ('{"field": str, "op": "in"|"not_in"|"eq"|"ne"|"gt"|"gte"|"lt"|"lte"|"between"|"like"|"is_null"|'
               '"not_null", "values": [str|number|bool]}')
OPTIONAL_RULES = ("Leave out any key the question does not need. limit is optional: a whole number from 1 to "
                  f"{config.ANSWER_MAX_ROWS}, {config.ANSWER_ROWS} when left out.")
# What a name in a query may be. The rows shape alone has no dimensions to speak of.
# A field across a relationship is taught as relationship.field alone: it says which relationship when two reach
# one dataset, where dataset.field is refused (compiler.resolve_field), and what the compiler refuses is said here.
NAME_RULES = ("A field is written by its name; dataset.field is read as the same field. count.group_by{dimensions} "
              "also {take} a field one relationship away, written relationship.field, when each row of the dataset "
              "queried has one row there (it is the first dataset of a many_to_one relationship, or either of a "
              "one_to_one); across any other relationship use related. order_by.by names an output column: a field "
              "shown, a group{dimension}{metric} or \"count\".")
VALUE_RULES = ("Filter values follow the field type: stored codes for coded text, numbers for numeric fields, "
               "true or false for booleans, and ISO dates (YYYY-MM-DD, or YYYY-MM-DD HH:MM:SS) for date fields. "
               "A date on a date-time field means that whole day. between takes [low, high], both included. "
               "gt means after and lt means before.")


def schema_text(metrics: bool = True) -> str:
    """Compact JSON shapes for prompts."""
    rows = ('{"type": "rows", "dataset": str, "columns": [str], "distinct": bool, '
            f'"filters": [{FILTER_TEXT}], "related": [{{"relationship": str, "exists": bool, "where": [filter]}}], '
            '"include": [{"relationship": str, "columns": [str], "where": [filter]}], '
            '"count": null | {"group_by": [str]}, "order_by": [{"by": str, "desc": bool}], "limit": int}')
    if not metrics:
        names = NAME_RULES.format(dimensions="", take="takes", dimension="", metric="")
        return f"{rows}. {OPTIONAL_RULES} {names} {VALUE_RULES}"
    metric = ('{"type": "metric", "metrics": [str], "dimensions": [str | {"field": str, "grain": "day"|"week"|'
              '"month"|"quarter"|"year"}], "filters": [filter], "related": [...], "order_by": [...], "limit": int}')
    names = NAME_RULES.format(dimensions=" and dimensions", take="take", dimension=", a dimension", metric=", a metric")
    return f"{rows} or {metric}. {OPTIONAL_RULES} {names} {VALUE_RULES}"
