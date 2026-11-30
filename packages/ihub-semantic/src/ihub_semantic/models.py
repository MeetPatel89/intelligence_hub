"""Authoring schema for the logical layer: the YAML/JSON format of every semantic object and its JSON Schema.

Objects follow Apache Ossie (core-spec 0.3.0.dev0) wherever Ossie defines the concept: `name`, `source`,
`primary_key`, `unique_keys`, `fields`, `expression: {sql, dialects}`, `datatype`, `dimension.is_time`,
relationships with `from`/`to`/`from_columns`/`to_columns`, and `ai_context`. Keys Ossie does not define
(domain, label, row meaning, cardinality, value mappings, queries) are plain extra keys; a strict Ossie
export moves them into `nonportable_extensions` (see ossie.py).

Field `label` is display text here. In Ossie it is a categorization tag; ossie.py translates.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field as PField, PositiveInt, model_validator

from .studio.contracts import Concept, QueryDefinition, Rule

DataType = Literal["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz",
                   "Opaque"]
Cardinality = Literal["many_to_one", "one_to_one", "many_to_many"]
JoinType = Literal["left_outer", "inner"]
Scalar = str | int | float | bool


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class AIContext(BaseModel):
    """Ossie `ai_context`, object form. Label and description stay the primary agent text; this holds the
    rest: alternative names, usage instructions and example questions. Extra keys are kept, as in Ossie."""
    model_config = ConfigDict(extra="allow")
    instructions: str = ""
    synonyms: list[str] = PField(default_factory=list)
    examples: list[str] = PField(default_factory=list)


class DialectExpression(Strict):
    dialect: str = PField(min_length=1, description="Ossie dialect token, e.g. TSQL or ANSI_SQL.")
    expression: str = PField(min_length=1)


class Expression(Strict):
    """Ossie expression. `sql` is portable OSSIE_SQL_2026 and wins over a variant for the same dialect."""
    sql: str | None = PField(default=None, min_length=1)
    dialects: list[DialectExpression] = PField(default_factory=list)

    @model_validator(mode="after")
    def check_some(self):
        if not self.sql and not self.dialects:
            raise ValueError("An expression needs `sql` or at least one dialect variant")
        return self


class Dimension(Strict):
    is_time: bool | None = None


class Field(Strict):
    name: str
    label: str
    description: str = ""
    expression: Expression = PField(description="Over source columns of the dataset (or base query outputs).")
    datatype: DataType | None = None
    dimension: Dimension | None = None
    value_mapping: str | None = PField(default=None, description="Value mapping that labels this field's codes.")
    ai_context: AIContext | None = None


class DatasetSettings(Strict):
    default_columns: list[str] = PField(default_factory=list)


class _Tabular(Strict):
    name: str
    domain: str
    label: str
    description: str = ""
    row_meaning: str = ""
    connection: str = "demo"
    primary_key: list[str] = PField(default_factory=list)
    unique_keys: list[list[str]] = PField(default_factory=list)
    fields: list[Field] = PField(default_factory=list)
    settings: DatasetSettings = PField(default_factory=DatasetSettings)
    ai_context: AIContext | None = None


class Dataset(_Tabular):
    source: str = PField(description="Physical table or view, optionally schema-qualified.")
    filter: Expression | None = PField(default=None, description="Predicate over source columns applied to every row.")


class BaseQuery(_Tabular):
    """A reviewed SELECT that the agent may query with any filters over its output columns.

    In Ossie terms it is a dataset whose `source` is a query; `dialect` says how to read that query."""
    source: str = PField(description="One read-only SELECT over physical tables.")
    dialect: str = "sqlite"


class Relationship(Strict):
    """Ossie relationship: `from` is the many side and `to` the one side, joined on equal fields."""
    name: str
    domain: str
    label: str
    description: str = ""
    from_: str = PField(alias="from")
    to: str
    from_columns: list[str] = PField(min_length=1)
    to_columns: list[str] = PField(min_length=1)
    cardinality: Cardinality = "many_to_one"
    join_type: JoinType = PField(default="left_outer", description="When columns are added: keep unmatched rows.")
    ai_context: AIContext | None = None

    @model_validator(mode="after")
    def check_columns(self):
        if len(self.from_columns) != len(self.to_columns):
            raise ValueError("from_columns and to_columns need the same number of fields")
        return self


class MappedValue(Strict):
    value: Scalar
    label: str
    description: str = ""
    synonyms: list[str] = PField(default_factory=list)


class ValueMapping(Strict):
    """Business labels for a field's stored codes. Several codes may share a label; the label then
    stands for all of them."""
    name: str
    domain: str
    label: str
    description: str = ""
    values: list[MappedValue] = PField(default_factory=list)


class IdentifierDefault(Strict):
    field: str = PField(description="dataset.field used for a bare identifier.")
    pattern: str = PField(description="Regex an identifier token must fully match.")
    example: str = ""


class Owners(Strict):
    business: list[str] = PField(default_factory=list)
    developer: list[str] = PField(default_factory=list)
    reviewer: list[str] = PField(default_factory=list)


class Domain(Strict):
    name: str
    label: str
    description: str = ""
    owners: Owners = PField(default_factory=Owners)
    identifier_default: IdentifierDefault | None = None
    ai_context: AIContext | None = None


class QueryParameter(Strict):
    literal: str
    field: str


class ReferenceQuery(Strict):
    id: str
    domain: str
    question: str = ""
    dialect: str = "sqlite"
    sql: str
    definition: QueryDefinition | None = None
    parameters: list[QueryParameter] = PField(default_factory=list)
    role: Literal["evidence", "implementation"] = "evidence"
    implements: str | None = None
    status: Literal["draft", "extracted", "reconciled", "verified", "promoted", "retired"] = "draft"


class Expectations(Strict):
    dataset: str
    operations: list[dict] = PField(
        default_factory=list,
        description='{"filter": {field, op, values}}, {"related": {relationship, exists, where}} or '
                    '{"include": {relationship, where}}.',
    )
    row_count: int | None = None
    key_set: list[str] | None = None
    key_counts: dict[str, PositiveInt] | None = None


class Test(Strict):
    """A question with the answer the catalog must keep giving."""
    name: str
    domain: str
    question: str
    expects: Expectations
    origin: str = ""
    note: str = ""


KIND_MODELS: dict[str, type[BaseModel]] = {
    "domain": Domain,
    "value_mapping": ValueMapping,
    "dataset": Dataset,
    "base_query": BaseQuery,
    "relationship": Relationship,
    "reference_query": ReferenceQuery,
    "rule": Rule,
    "concept": Concept,
    "test": Test,
}

KIND_YAML_NAMES = {
    "domain": "Domain",
    "value_mapping": "ValueMapping",
    "dataset": "Dataset",
    "base_query": "BaseQuery",
    "relationship": "Relationship",
    "reference_query": "ReferenceQuery",
    "rule": "Rule",
    "concept": "Concept",
    "test": "Test",
}
YAML_NAME_KINDS = {v: k for k, v in KIND_YAML_NAMES.items()}

KIND_FOLDERS = {
    "domain": "domains",
    "value_mapping": "value_mappings",
    "dataset": "datasets",
    "base_query": "base_queries",
    "relationship": "relationships",
    "reference_query": "queries",
    "rule": "rules",
    "concept": "concepts",
    "test": "tests",
}
TABULAR = ("dataset", "base_query")
API_VERSION = "catalog/v2"


def element_id(body: dict) -> str:
    """The identifier of an object body. Studio contracts still use `id`."""
    return body["name"] if "name" in body else body["id"]


def normalize(kind: str, body: dict) -> dict:
    """Validate and return the canonical JSON form stored in the catalog."""
    result = KIND_MODELS[kind].model_validate(body).model_dump(mode="json", by_alias=True)
    if kind == "reference_query" and result["definition"] is None:
        del result["definition"]  # Preserve the wire format of existing queries.
    return result


def json_schema() -> dict:
    defs = {}
    one_of = []
    for kind, model in KIND_MODELS.items():
        schema = model.model_json_schema(ref_template="#/$defs/{model}")
        defs.update(schema.pop("$defs", {}))
        schema["properties"] = {
            "apiVersion": {"const": API_VERSION},
            "kind": {"const": KIND_YAML_NAMES[kind]},
            "deleted": {"type": "boolean"},
            **schema["properties"],
        }
        defs[KIND_YAML_NAMES[kind]] = schema
        one_of.append({"$ref": f"#/$defs/{KIND_YAML_NAMES[kind]}"})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": API_VERSION,
        "title": "Semantic catalog element",
        "oneOf": one_of,
        "$defs": defs,
    }
