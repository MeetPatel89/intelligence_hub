"""Authoring schema for the logical layer. The same models produce the YAML/JSON format and its JSON Schema."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field as PField, PositiveInt

from .studio.contracts import Concept, QueryDefinition, Rule

RelationshipUse = Literal["qualify", "exclude", "enrich", "expand"]
Cardinality = Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Calculated(Strict):
    sql: str = PField(description="SQL expression over the dataset source; the source row is aliased as t.")
    output: list[str] = PField(default_factory=list, description="Expected output values, if a closed set.")


class Field(Strict):
    id: str
    label: str
    description: str = ""
    source: str | None = PField(default=None, description="Column in the dataset source.")
    calculated: Calculated | None = None
    values: str | None = PField(default=None, description="Vocabulary id mapping canonical values to source literals.")
    aliases: list[str] = PField(default_factory=list)


class Relationship(Strict):
    id: str
    label: str
    description: str = ""
    to: str = PField(description="Target dataset id.")
    match: list[tuple[str, str]] = PField(description="All pairs must match: [this dataset field, target field].")
    conditions: list[str] = PField(
        default_factory=list,
        description="Extra technical match predicates, using b. for this dataset and r. for the target.",
    )
    uses: list[RelationshipUse] = PField(description="How questions may use this relationship.")
    cardinality: Cardinality = "many_to_many"
    keep_unmatched: bool = PField(default=True, description="For enrich/expand: keep base rows with no match.")


class Source(Strict):
    connection: str = "demo"
    table: str | None = None
    sql: str | None = None


class DatasetSettings(Strict):
    default_columns: list[str] = PField(default_factory=list)


class Dataset(Strict):
    id: str
    label: str
    domain: str
    description: str = ""
    source: Source
    row_meaning: str = ""
    identity: list[str] = PField(default_factory=list)
    population: str | None = PField(default=None, description="Always-applied SQL predicate over the source (alias t).")
    fields: list[Field] = PField(default_factory=list)
    relationships: list[Relationship] = PField(default_factory=list)
    settings: DatasetSettings = PField(default_factory=DatasetSettings)


class VocabValue(Strict):
    id: str
    label: str
    literals: list[str]
    aliases: list[str] = PField(default_factory=list)


class Vocabulary(Strict):
    id: str
    label: str
    description: str = ""
    values: list[VocabValue] = PField(default_factory=list)


class IdentifierDefault(Strict):
    field: str = PField(description="dataset_id.field_id used for a bare identifier.")
    pattern: str = PField(description="Regex an identifier token must fully match.")
    example: str = ""


class Owners(Strict):
    business: list[str] = PField(default_factory=list)
    developer: list[str] = PField(default_factory=list)
    reviewer: list[str] = PField(default_factory=list)


class Domain(Strict):
    id: str
    label: str
    description: str = ""
    owners: Owners = PField(default_factory=Owners)
    identifier_default: IdentifierDefault | None = None
    example_questions: list[str] = PField(default_factory=list)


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
        description='Filters store a field, operator and list of source literals. Relationship operations can '
                    'include filters on the related dataset. Older examples may specify a single "value".',
    )
    row_count: int | None = None
    key_set: list[str] | None = None
    key_counts: dict[str, PositiveInt] | None = None


class VerifiedExample(Strict):
    id: str
    domain: str
    question: str
    expects: Expectations
    origin: str = ""
    note: str = ""


class Convention(Strict):
    id: str
    domain: str
    text: str


KIND_MODELS: dict[str, type[Strict]] = {
    "domain": Domain,
    "vocabulary": Vocabulary,
    "dataset": Dataset,
    "reference_query": ReferenceQuery,
    "rule": Rule,
    "concept": Concept,
    "verified_example": VerifiedExample,
    "convention": Convention,
}

KIND_YAML_NAMES = {
    "domain": "Domain",
    "vocabulary": "Vocabulary",
    "dataset": "Dataset",
    "reference_query": "ReferenceQuery",
    "rule": "Rule",
    "concept": "Concept",
    "verified_example": "VerifiedExample",
    "convention": "Convention",
}
YAML_NAME_KINDS = {v: k for k, v in KIND_YAML_NAMES.items()}

KIND_FOLDERS = {
    "domain": "domains",
    "vocabulary": "vocab",
    "dataset": "datasets",
    "reference_query": "queries",
    "rule": "rules",
    "concept": "concepts",
    "verified_example": "tests",
    "convention": "conventions",
}


def normalize(kind: str, body: dict) -> dict:
    """Validate and return the canonical JSON form stored in the catalog."""
    result = KIND_MODELS[kind].model_validate(body).model_dump(mode="json")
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
            "apiVersion": {"const": "catalog/v1"},
            "kind": {"const": KIND_YAML_NAMES[kind]},
            "deleted": {"type": "boolean"},
            **schema["properties"],
        }
        defs[KIND_YAML_NAMES[kind]] = schema
        one_of.append({"$ref": f"#/$defs/{KIND_YAML_NAMES[kind]}"})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "catalog/v1",
        "title": "Semantic catalog element",
        "oneOf": one_of,
        "$defs": defs,
    }
