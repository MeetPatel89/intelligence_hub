"""The typed semantic query an agent proposes. A deterministic compiler turns it into SQL.

Neither the agent nor the user writes SQL: they name catalog objects (datasets, base queries, fields,
relationships, metrics, verified queries) and the compiler checks every name against the catalog before
it builds SQL for the source's dialect. The shape follows the common semantic-layer query models (dbt
MetricFlow and its MCP `query_metrics`, Cube's query JSON, the Ossie wide-table query draft): named
measures and fields, structured filters, order and limit.

`RowsQuery` returns rows of one dataset or base query. Filters are an AND-list. A related dataset can
restrict rows (`related`: EXISTS / NOT EXISTS) or contribute columns (`include`). Whether `include` keeps
one row per base row follows from the relationship's direction and cardinality, and the answer's trace
says so when it does not.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field as PField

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
    dataset: str = PField(description="A dataset or base query.")
    columns: list[str] = PField(default_factory=list, description="Fields to show; empty means the defaults.")
    filters: list[Filter] = PField(default_factory=list)
    related: list[Related] = PField(default_factory=list)
    include: list[Include] = PField(default_factory=list)
    count: RowCount | None = None
    order_by: list[OrderBy] = PField(default_factory=list)
    limit: int = PField(default=200, ge=1, le=50_000)


SemanticQuery = RowsQuery


def parse_query(data: dict) -> SemanticQuery:
    return RowsQuery.model_validate(data)


def schema_text() -> str:
    """Compact JSON shape for prompts."""
    return (
        '{"type": "rows", "dataset": str, "columns": [str], '
        '"filters": [{"field": str, "op": "in"|"not_in"|"eq"|"ne"|"gt"|"gte"|"lt"|"lte"|"between"|"like"|'
        '"is_null"|"not_null", "values": [str|number]}], '
        '"related": [{"relationship": str, "exists": bool, "where": [filter]}], '
        '"include": [{"relationship": str, "columns": [str], "where": [filter]}], '
        '"count": null | {"group_by": [str]}, "order_by": [{"by": str, "desc": bool}], "limit": int}'
    )
