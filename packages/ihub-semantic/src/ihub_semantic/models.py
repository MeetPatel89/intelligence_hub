"""Authoring schema for the logical layer: the YAML/JSON format of every semantic object and its JSON Schema.

Objects follow Apache Ossie (core-spec 0.3.0.dev0) wherever Ossie defines the concept: `name`, `source`,
`primary_key`, `unique_keys`, `fields`, `expression: {sql, dialects}`, `datatype`, `dimension.is_time`,
relationships with `from`/`to`/`from_columns`/`to_columns`, and `ai_context`. Keys Ossie does not define
(domain, label, row meaning, cardinality, value mappings, queries) are plain extra keys; a strict Ossie
export moves them into `nonportable_extensions` (see ossie.py).

Field `label` is display text here. In Ossie it is a categorization tag; ossie.py translates.

A verified query has no Ossie counterpart and follows the nearest established convention instead: a vetted
question with SQL that runs as written (Snowflake semantic views' `verified_queries`), with declared
parameters (LookML `parameter`). It is the only object that holds a query; a dataset reads one table or view.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field as PField, PositiveInt, model_validator

DataType = Literal["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz",
                   "Opaque"]
Cardinality = Literal["many_to_one", "one_to_one", "many_to_many"]
JoinType = Literal["left_outer", "inner"]
Scalar = str | int | float | bool
MAX_LOOKUP_STEPS = 3  # relationships a lookup field may follow; each is a join when the field is used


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


class Lookup(Strict):
    """Where a lookup field reads its value: a field of the one row another dataset holds for this row. Not in
    Ossie, where a field is an expression over its own dataset; an Ossie export writes the subquery it stands for."""
    via: list[str] = PField(min_length=1, max_length=MAX_LOOKUP_STEPS, description=(
        "Relationships to follow from this dataset, in order. Each matches at most one row of the dataset it "
        "reaches: many-to-one from the side it is followed from, or one-to-one."))
    field: str = PField(min_length=1, description="Field of the dataset the last relationship reaches.")


class Field(Strict):
    """A column of a dataset: an `expression` over its source columns, or a `lookup` of another dataset's field."""
    name: str
    label: str
    description: str = ""
    expression: Expression | None = PField(default=None, description="Over source columns of the dataset.")
    lookup: Lookup | None = PField(default=None, description="Instead of an expression: the field of a related "
                                   "dataset this field reads.")
    datatype: DataType | None = None
    dimension: Dimension | None = None
    value_mapping: str | None = PField(default=None, description="Value mapping that labels this field's codes.")
    ai_context: AIContext | None = None

    @model_validator(mode="after")
    def check_one_source(self):
        if (self.expression is None) == (self.lookup is None):
            raise ValueError("A field needs an `expression` or a `lookup`, and not both")
        return self


class DatasetSettings(Strict):
    default_columns: list[str] = PField(default_factory=list)


class Dataset(Strict):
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
    source: str = PField(description="Physical table or view, optionally schema-qualified.")
    filter: Expression | None = PField(default=None, description="Predicate over source columns applied to every row.")
    distinct: bool = PField(default=False, description="One row per distinct combination of the fields: duplicate "
                            "source rows collapse after the filter, before any query.")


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


class Metric(Strict):
    """Ossie metric: an aggregate expression over fields, e.g. COUNT(licenses.license_id) FILTER (WHERE ...).

    `dataset` names the home dataset (Ossie's dataset-scoped metric). Without it, the home
    is the one dataset the expression's qualified names refer to."""
    name: str
    domain: str
    label: str
    description: str = ""
    dataset: str | None = None
    expression: Expression
    datatype: DataType | None = None
    ai_context: AIContext | None = None


class QueryParameter(Strict):
    name: str = PField(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", description="Placeholder :name in the SQL.")
    datatype: DataType = "String"
    default: Scalar | None = PField(default=None, description="The value the reviewed SQL was written with.")
    field: str | None = PField(default=None, description="dataset.field the parameter filters.")
    description: str = ""


class VerifiedQuery(Strict):
    """A vetted business question and the SQL that answers it, run as written.

    The SQL may contain :name placeholders for declared parameters. `semantic_query` is the typed query
    that reproduces it from catalog objects when one exists; validation compiles it and compares the two
    results, and it is never executed in place of the reviewed SQL."""
    name: str
    domain: str
    label: str = ""
    question: str
    questions: list[str] = PField(default_factory=list, description="Other approved wordings.")
    description: str = ""
    connection: str = "demo"
    dialect: str = "sqlite"
    sql: str
    parameters: list[QueryParameter] = PField(default_factory=list)
    status: Literal["draft", "evidence", "verified", "retired"] = "draft"
    verified_at: str | None = None
    verified_by: str | None = None
    use_as_onboarding_question: bool = False
    semantic_query: dict | None = None
    dimensions: list[str] = PField(default_factory=list, description="Approved groupings of a metric answer.")
    scope: str = ""
    owner: str = ""
    tags: list[str] = PField(default_factory=list)
    artifact: str = PField(default="", description="Fingerprint of the reviewed SQL input.")
    source_assets: list[str] = PField(default_factory=list)
    result_columns: list[str] = PField(default_factory=list)
    ai_context: AIContext | None = None

    @model_validator(mode="after")
    def check_parameters(self):
        names = [p.name for p in self.parameters]
        if len(set(names)) != len(names):
            raise ValueError("Each parameter needs a distinct name")
        return self


class Concept(Strict):
    """Business layer: a term and the catalog objects that implement it."""
    name: str
    domain: str
    label: str
    description: str
    category: Literal["concept", "property"] = "concept"
    bindings: list[str] = PField(min_length=1)
    ai_context: AIContext | None = None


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
    "concept": Concept,
    "dataset": Dataset,
    "relationship": Relationship,
    "metric": Metric,
    "value_mapping": ValueMapping,
    "verified_query": VerifiedQuery,
    "test": Test,
}

KIND_YAML_NAMES = {
    "domain": "Domain",
    "concept": "Concept",
    "dataset": "Dataset",
    "relationship": "Relationship",
    "metric": "Metric",
    "value_mapping": "ValueMapping",
    "verified_query": "VerifiedQuery",
    "test": "Test",
}
YAML_NAME_KINDS = {v: k for k, v in KIND_YAML_NAMES.items()}

KIND_FOLDERS = {
    "domain": "domains",
    "concept": "concepts",
    "dataset": "datasets",
    "relationship": "relationships",
    "metric": "metrics",
    "value_mapping": "value_mappings",
    "verified_query": "verified_queries",
    "test": "tests",
}
LAYERS = {"domain": "business", "concept": "business"}  # every other kind is in the logical layer
API_VERSION = "catalog/v2"


def element_id(body: dict) -> str:
    """The identifier of an object body."""
    return body["name"]


def normalize(kind: str, body: dict) -> dict:
    """Validate and return the canonical JSON form stored in the catalog."""
    out = KIND_MODELS[kind].model_validate(body).model_dump(mode="json", by_alias=True)
    if kind == "dataset":
        if not out.get("distinct"):
            out.pop("distinct", None)  # most datasets keep one row per source row; stored bodies stay as they were
        for field in out["fields"]:
            # A field holds one of the two, and most hold an expression: their stored bodies stay as they were.
            field.pop("expression" if field.get("lookup") else "lookup", None)
    return out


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
