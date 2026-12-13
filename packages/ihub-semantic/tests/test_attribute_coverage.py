"""Every attribute an author writes is used when a question is answered, or is left out for a stated reason.

`cards.ATTRIBUTE_USE` declares, for each attribute of each kind of catalog object, how answering uses it. The
tests hold the declaration to the models and to what answering does: an attribute added to `models.py` fails
here until someone decides whether dataset ranking searches it, whether the planner is told it, or why not."""
from typing import get_args

from pydantic import BaseModel
import pytest

from ihub_semantic import cards, models, retrieval, routing, values
from ihub_semantic.model import Model

SEARCH, PROMPT, RESOLVE = cards.SEARCH, cards.PROMPT, cards.RESOLVE


def paths(model: type[BaseModel], prefix: str = "") -> list[str]:
    """Every attribute path of a pydantic model, by the name it is stored under."""
    found = []
    for name, field in model.model_fields.items():
        path = prefix + (field.alias or name)
        nested = _models(field.annotation)
        found += [p for inner in nested for p in paths(inner, path + ".")] if nested else [path]
    return list(dict.fromkeys(found))


def _models(annotation) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [found for arg in get_args(annotation) for found in _models(arg)]


def mark(kind: str, path: str) -> str:
    """A word found nowhere else, for the text of one attribute."""
    return "mk" + kind.replace("_", "") + "".join(c for c in path if c.isalnum())


def ai(kind: str, prefix: str = "") -> dict:
    return {name: mark(kind, f"{prefix}ai_context.{name}") if name == "instructions"
            else [mark(kind, f"{prefix}ai_context.{name}")] for name in ("instructions", "synonyms", "examples")}


def text(kind: str, *names: str) -> dict:
    return {name: mark(kind, name) for name in names}


def marked() -> Model:
    """A catalog in which the text of every attribute is a word of its own."""
    field = {"name": "status", "label": mark("dataset", "fields.label"), "description": mark("dataset", "fields.description"),
             "expression": {"sql": "MKDATASETFIELDSEXPRESSIONSQL"}, "datatype": "String", "value_mapping": "states",
             "ai_context": ai("dataset", "fields.")}
    facts = {"name": "facts", "domain": "d", **text("dataset", "label", "description", "row_meaning"),
             "connection": "mkdatasetconnection", "source": "MKDATASETSOURCE", "primary_key": ["id"], "unique_keys": [["id"]],
             "filter": {"sql": "MKDATASETFILTERSQL = 1"}, "settings": {"default_columns": ["id"]}, "ai_context": ai("dataset"),
             "fields": [{"name": "id", "label": "Id", "expression": {"sql": "ID"}, "datatype": "String"}, field,
                        {"name": "seen", "label": "Seen", "expression": {"sql": "SEEN"}, "datatype": "Date",
                         "dimension": {"is_time": True}}]}
    others = {"name": "others", "domain": "d", "label": "Others", "row_meaning": "One other", "source": "OTHERS",
              "primary_key": ["id"], "fields": [{"name": "id", "label": "Id", "expression": {"sql": "ID"}}]}
    elements = {
        "domain": {"d": {"name": "d", **text("domain", "label", "description"), "ai_context": ai("domain"),
                         "owners": {role: [mark("domain", f"owners.{role}")] for role in ("business", "developer", "reviewer")},
                         "identifier_default": {"field": "facts.id", "pattern": "MKPATTERN\\d+",
                                                "example": mark("domain", "identifier_default.example")}}},
        "dataset": {"facts": facts, "others": others},
        "relationship": {"link": {"name": "link", "domain": "d", **text("relationship", "label", "description"),
                                  "from": "facts", "to": "others", "from_columns": ["id"], "to_columns": ["id"],
                                  "cardinality": "many_to_one", "ai_context": ai("relationship")}},
        "metric": {"total": {"name": "total", "domain": "d", **text("metric", "label", "description"), "dataset": "facts",
                             "expression": {"sql": "COUNT(facts.id)"}, "datatype": "Integer", "ai_context": ai("metric")}},
        "value_mapping": {"states": {"name": "states", "domain": "d", **text("value_mapping", "label", "description"),
                                     "values": [{"value": "MKCODE", "label": mark("value_mapping", "values.label"),
                                                 "description": mark("value_mapping", "values.description"),
                                                 "synonyms": [mark("value_mapping", "values.synonyms")]}]}},
        "concept": {"idea": {"name": "idea", "domain": "d", **text("concept", "label", "description"), "category": "concept",
                             "bindings": ["dataset:facts"], "ai_context": ai("concept")}},
        "verified_query": {"asked": {
            "name": "asked", "domain": "d", **text("verified_query", "label", "question", "description", "scope", "owner",
                                                  "artifact"),
            "questions": [mark("verified_query", "questions")], "tags": [mark("verified_query", "tags")],
            "source_assets": [mark("verified_query", "source_assets")], "result_columns": [mark("verified_query", "result_columns")],
            "connection": "mkverifiedqueryconnection", "dialect": "sqlite", "sql": "SELECT MKVERIFIEDQUERYSQL FROM FACTS WHERE S = :p",
            "parameters": [{"name": "p", "datatype": "String", "field": "facts.status",
                            "description": mark("verified_query", "parameters.description")}],
            "dimensions": ["facts.status"], "status": "verified", "verified_by": mark("verified_query", "verified_by"),
            "ai_context": ai("verified_query")}},
        "test": {"case": {"name": "case", "domain": "d", **text("test", "question", "origin", "note"),
                          "expects": {"dataset": "facts", "operations": []}}},
    }
    return Model({kind: {name: models.normalize(kind, body) for name, body in items.items()}
                  for kind, items in elements.items()}, 1)


def observed() -> dict[str, dict[str, set[str]]]:
    """For each kind, the attributes whose own word reaches each use."""
    model = marked()
    documents = retrieval.documents(model, [])  # the catalog alone: no source schema is read
    # Dataset ranking searches the cards of `routing.ROUTING_KINDS`; an approved wording is matched on its own card.
    searched = "\n".join(d["text"] for d in documents if d["kind"] in (*routing.ROUTING_KINDS, "verified_query")).lower()
    question = f"{mark('value_mapping', 'values.synonyms')} facts"
    told = cards.planner_context(model, "d", ["facts", "others"], "2026-01-01", question=question, matched=[
        "metric:total", "relationship:link", "concept:idea", "value_mapping:states"])[0].lower()
    lexicon = values.lexicon(model)
    found: dict[str, dict[str, set[str]]] = {}
    for kind, shape in models.KIND_MODELS.items():
        for path in paths(shape):
            word, uses = mark(kind, path).lower(), set()
            if word in searched:
                uses.add(SEARCH)
            if word in told:
                uses.add(PROMPT)
            if kind == "value_mapping" and lexicon.resolve("states", mark(kind, path)):
                uses.add(RESOLVE)
            found.setdefault(kind, {})[path] = uses
    return found


def test_every_attribute_of_every_kind_is_declared():
    for kind, shape in models.KIND_MODELS.items():
        assert sorted(cards.ATTRIBUTE_USE[kind]) == sorted(paths(shape)), kind
    assert set(cards.ATTRIBUTE_USE) == set(models.KIND_MODELS)
    for kind, declared in cards.ATTRIBUTE_USE.items():
        for path, use in declared.items():
            # A use, or a sentence that says why answering leaves the attribute out.
            assert (isinstance(use, tuple) and use and set(use) <= {SEARCH, PROMPT, RESOLVE}) or (
                isinstance(use, str) and use.endswith(".") and len(use) > 20), (kind, path)


def test_each_text_attribute_reaches_what_its_declaration_says():
    model, found = marked(), observed()
    written = repr(model.elements).lower()
    checked = 0
    for kind, declared in cards.ATTRIBUTE_USE.items():
        for path, use in declared.items():
            if mark(kind, path).lower() not in written:
                continue  # a name, a reference, a flag or SQL: declared, and not found by a word of its own
            checked += 1
            assert found[kind][path] == (set(use) if isinstance(use, tuple) else set()), (kind, path, use)
    assert checked >= 60


@pytest.mark.parametrize("kind", ["dataset", "relationship", "metric", "concept"])
def test_names_and_references_the_planner_writes_are_in_its_context(kind):
    model = marked()
    told = cards.planner_context(model, "d", ["facts", "others"], "2026-01-01", matched=["concept:idea"])[0]
    expected = {"dataset": ["DATASET facts (", "field status (", "String, key", "Date, time"],
                "relationship": ["RELATIONSHIP link (", "facts.id = others.id (many_to_one)"],
                "metric": ["METRIC total (", "COUNT(facts.id) over facts"],
                "concept": ["(idea): implemented by dataset:facts"]}[kind]
    assert all(part in told for part in expected), told
