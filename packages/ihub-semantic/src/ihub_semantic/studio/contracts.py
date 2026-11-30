"""Version one catalog contracts. Field references always address raw logical bindings."""
from __future__ import annotations

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Column(Contract):
    dataset: str
    field: str


class MappedColumn(Column):
    vocabulary: str | None = None


class SqlValue(Contract):
    text: str
    string: bool  # SQL '01' and 1 must remain distinct.


class ValueFilter(Contract):
    kind: Literal["value_set"] = "value_set"
    field: Column
    operator: Literal["equals", "in"]
    members: list[SqlValue] = Field(min_length=1)


class Equality(Contract):
    left: MappedColumn
    right: MappedColumn


class MatchingRule(Contract):
    kind: Literal["relationship"] = "relationship"
    target: str
    conditions: list[Equality] = Field(min_length=1)
    prerequisites: list[str] = Field(default_factory=list)
    cardinality: Literal["unverified"] = "unverified"


class MatchUse(Contract):
    relationship: str
    # Preserve operand order, including the SQL engine's comparison/collation precedence.
    reversed_terms: list[bool]


class Membership(Contract):
    kind: Literal["exists_related"] = "exists_related"
    match: MatchUse
    target_filters: list[str]
    matching_policy: Literal["at_least_one"] = "at_least_one"
    source_row_multiplicity: Literal["unchanged"] = "unchanged"


class ColumnCount(Contract):
    kind: Literal["count_non_null"] = "count_non_null"
    field: Column
    population: list[str] = Field(default_factory=list)


class TupleMetric(Contract):
    kind: Literal["count_distinct_tuples"] = "count_distinct_tuples"
    dataset: str
    fields: list[Column] = Field(min_length=1)
    population: list[str]
    eligibility: str
    comparison_semantics: Literal["source_sql_select_distinct"] = "source_sql_select_distinct"
    retain_null_components: Literal[True] = True
    grain_scope: Literal["metric", "reusable"] = "metric"
    compatible_dimensions: list[str] = Field(default_factory=list)
    supported_filters: list[str] = Field(default_factory=list)


class Rule(Contract):
    id: str
    label: str
    domain: str
    description: str = ""
    reporting_scope: str = "Observed reporting queries"
    contract: Annotated[ValueFilter | MatchingRule | Membership | TupleMetric | ColumnCount, Field(discriminator="kind")]


class Concept(Contract):
    id: str
    label: str
    domain: str
    description: str
    category: Literal["concept", "property"] = "concept"
    bindings: list[str] = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)


class Join(MatchUse):
    join: Literal["inner", "left"]


class Projection(Contract):
    column: MappedColumn | None = None  # None represents SELECT *.
    star_dataset: str | None = None
    alias: str | None = None


class Detail(Contract):
    kind: Literal["detail"] = "detail"
    dataset: str
    joins: list[Join]
    projection: list[Projection] = Field(min_length=1)
    where: list[str]
    distinct: bool = False


class CountMetric(Contract):
    kind: Literal["metric"] = "metric"
    metric: str
    alias: str | None = None


class QueryDefinition(Contract):
    version: Literal[1] = 1
    artifact: str
    connection: str
    questions: list[str] = Field(min_length=1)
    scope: str
    owner: str = ""
    tags: list[str] = Field(default_factory=list)
    mode: Literal["fully_modeled", "verified_sql_backed", "evidence_only"]
    implementation: Annotated[Detail | CountMetric, Field(discriminator="kind")] | None = None
    dependencies: list[str] = Field(default_factory=list)
    inputs: dict[str, str] = Field(default_factory=dict, description="Detail equality filter reference to approved input name")
    parameter_sites: dict[str, list[tuple[int, int]]] = Field(default_factory=dict, description="Literal spans in the immutable SQL-backed artifact")
    source_assets: list[str] = Field(default_factory=list)
    result_columns: list[str] = Field(default_factory=list)
    restrictions: Literal["approved_question_only"] = "approved_question_only"

    @model_validator(mode="after")
    def check_implementation(self):
        if (self.mode == "fully_modeled") != (self.implementation is not None):
            raise ValueError("A fully modeled definition requires exactly one implementation")
        if len(set(self.inputs.values())) != len(self.inputs):
            raise ValueError("Each query input needs a distinct name")
        if self.mode == "evidence_only" and self.inputs:
            raise ValueError("An evidence-only query cannot accept execution inputs")
        return self


def field_ref(col: Column) -> str:
    return f"dataset:{col.dataset}/fields/{col.field}"


def dependencies(kind: str, body: dict) -> list[str]:
    """Direct references used by compilation, impact inspection and authorization fingerprints."""
    if kind == "reference_query":
        return (body.get("definition") or {}).get("dependencies", [])
    if kind == "concept":
        return body["bindings"]
    if kind != "rule":
        return []
    spec = Rule.model_validate(body).contract
    if isinstance(spec, ValueFilter):
        return [field_ref(spec.field)]
    if isinstance(spec, MatchingRule):
        columns = [col for pair in spec.conditions for col in (pair.left, pair.right)]
        return list(dict.fromkeys([*spec.prerequisites, *(field_ref(c) for c in columns),
                                   *(f"value_mapping:{c.vocabulary}" for c in columns if c.vocabulary)]))
    if isinstance(spec, Membership):
        return [spec.match.relationship, *spec.target_filters]
    if isinstance(spec, ColumnCount):
        return [field_ref(spec.field), *spec.population]
    return [f"dataset:{spec.dataset}", *(field_ref(c) for c in spec.fields), *spec.population, spec.eligibility]
