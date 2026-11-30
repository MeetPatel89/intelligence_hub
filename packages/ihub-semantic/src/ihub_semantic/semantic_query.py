"""The typed semantic query an agent proposes. A deterministic compiler turns it into SQL.

Neither the agent nor the user writes SQL: they name catalog objects (datasets, fields,
relationships, metrics, verified queries) and the compiler checks every name against the catalog before
it builds SQL for the source's dialect. The shape follows the common semantic-layer query models (dbt
MetricFlow and its MCP `query_metrics`, Cube's query JSON, the Ossie wide-table query draft): named
measures and fields, structured filters, order and limit.

- `RowsQuery` returns rows of one dataset. Filters are an AND-list. A related dataset can
  restrict rows (`related`: EXISTS / NOT EXISTS) or contribute columns (`include`). Whether `include`
  keeps one row per base row follows from the relationship's direction and cardinality, and the answer's
  trace says so when it does not.
- `MetricQuery` evaluates metrics, optionally grouped by dimensions. In this release every metric has
  the same home dataset, and dimensions are its fields or fields reached along many-to-one relationships.
- `VerifiedCall` runs a verified query as written, with values for its declared parameters.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field as PField, field_validator

Scalar = str | int | float | bool
FilterOp = Literal["in", "not_in", "eq", "ne", "gt", "gte", "lt", "lte", "between", "like", "is_null", "not_null"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Filter(Strict):
    field: str = PField(description="Field of the dataset the filter applies to.")
    op: FilterOp = "in"
    values: list[Scalar] = PField(default_factory=list, description="Stored codes; value-mapping labels are resolved.")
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
    group_by: list[str] = PField(default_factory=list)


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
    limit: int = PField(default=200, ge=1, le=50_000)


class MetricRef(Strict):
    metric: str
    alias: str | None = None


class Dimension(Strict):
    field: str = PField(description="Field of the home dataset, or dataset.field across a many-to-one relationship.")
    grain: Literal["day", "week", "month", "quarter", "year"] | None = None
    alias: str | None = None


class MetricQuery(Strict):
    type: Literal["metric"] = "metric"
    metrics: list[MetricRef] = PField(min_length=1)
    dimensions: list[Dimension] = PField(default_factory=list)
    filters: list[Filter] = PField(default_factory=list, description="Filters on the home dataset.")
    related: list[Related] = PField(default_factory=list)
    order_by: list[OrderBy] = PField(default_factory=list)
    limit: int = PField(default=200, ge=1, le=50_000)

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


FILTER_TEXT = ('{"field": str, "op": "in"|"not_in"|"eq"|"ne"|"gt"|"gte"|"lt"|"lte"|"between"|"like"|"is_null"|'
               '"not_null", "values": [str|number]}')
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
        return f"{rows}. {VALUE_RULES}"
    metric = ('{"type": "metric", "metrics": [str], "dimensions": [str | {"field": str, "grain": "day"|"week"|'
              '"month"|"quarter"|"year"}], "filters": [filter], "related": [...], "order_by": [...], "limit": int}')
    return f"{rows} or {metric}. {VALUE_RULES}"
