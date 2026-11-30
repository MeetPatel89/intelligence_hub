"""Agent-facing text for each semantic object.

Retrieval indexes these cards instead of raw JSON, and the planner and assistant read the same text, so
what an agent finds is what it is shown. A card leads with the label and description, then adds what an
agent needs to use the object: synonyms and examples from `ai_context`, field labels, value-mapping
labels with their stored codes, and how relationships connect datasets. Physical SQL is left out.
"""

from __future__ import annotations

from .model import Model, value_groups


def _ai(body: dict) -> list[str]:
    ai = body.get("ai_context") or {}
    out = []
    if ai.get("synonyms"):
        out.append("Also called: " + ", ".join(ai["synonyms"]))
    if ai.get("instructions"):
        out.append("Instructions: " + ai["instructions"])
    if ai.get("examples"):
        out.append("Example questions: " + "; ".join(ai["examples"]))
    return out


def _values(model: Model, mapping_name: str | None, limit: int = 12) -> str:
    groups = value_groups(model.value_mapping(mapping_name))
    items = [f"{label} ({', '.join(map(str, codes))})" for label, codes in list(groups.items())[:limit]]
    more = f", and {len(groups) - limit} more" if len(groups) > limit else ""
    return ", ".join(items) + more


def field_card(model: Model, ds: dict, f: dict) -> str:
    lines = [f"Field {ds['label']} › {f['label']} ({ds['name']}.{f['name']})"]
    if f.get("description"):
        lines.append(f["description"])
    if f.get("datatype"):
        lines.append(f"Type: {f['datatype']}" + (" (time)" if (f.get("dimension") or {}).get("is_time") else ""))
    if f.get("value_mapping"):
        lines.append("Values: " + _values(model, f["value_mapping"]))
    return "\n".join(lines + _ai(f))


def relationship_text(model: Model, rel: dict) -> str:
    frm, to = model.dataset(rel["from"]), model.dataset(rel["to"])
    flabel, tlabel = (frm or {}).get("label", rel["from"]), (to or {}).get("label", rel["to"])
    pairs = " and ".join(f"{rel['from']}.{a} = {rel['to']}.{b}" for a, b in zip(rel["from_columns"], rel["to_columns"]))
    how = {"many_to_one": f"many {flabel} rows to one {tlabel} row",
           "one_to_one": f"one {flabel} row to one {tlabel} row",
           "many_to_many": f"many {flabel} rows to many {tlabel} rows"}[rel["cardinality"]]
    return f"{flabel} → {tlabel} when {pairs} ({how})"


def card(model: Model, kind: str, body: dict) -> str:
    if kind in ("dataset", "base_query"):
        what = "Base query" if kind == "base_query" else "Dataset"
        lines = [f"{what} {body['label']} ({body['name']})"]
        if body.get("description"):
            lines.append(body["description"])
        if body.get("row_meaning"):
            lines.append(f"One row: {body['row_meaning']}")
        lines += _ai(body)
        if body["fields"]:
            lines.append("Fields: " + "; ".join(
                f"{f['label']} ({f['name']})" + (f": {_values(model, f['value_mapping'], 6)}" if f.get("value_mapping") else "")
                for f in body["fields"]))
        rels = [relationship_text(model, r) for r, _ in model.relationships_of(body["name"])]
        if rels:
            lines.append("Related: " + "; ".join(rels))
        return "\n".join(lines)
    if kind == "relationship":
        lines = [f"Relationship {body['label']} ({body['name']})", relationship_text(model, body)]
        if body.get("description"):
            lines.append(body["description"])
        return "\n".join(lines + _ai(body))
    if kind == "value_mapping":
        lines = [f"Value mapping {body['label']} ({body['name']})"]
        if body.get("description"):
            lines.append(body["description"])
        lines.append("Values: " + _values(model, body["name"], 40))
        synonyms = sorted({s for v in body["values"] for s in v.get("synonyms", [])})
        if synonyms:
            lines.append("Synonyms: " + ", ".join(synonyms))
        return "\n".join(lines)
    if kind == "domain":
        lines = [f"Domain {body['label']} ({body['name']})"]
        if body.get("description"):
            lines.append(body["description"])
        return "\n".join(lines + _ai(body))
    if kind == "test":
        return f"Test: {body['question']}\nExpects rows of {body['expects']['dataset']}"
    if kind == "reference_query":
        definition = body.get("definition") or {}
        lines = [f"Query: {body.get('question') or body['id']}"]
        for question in definition.get("questions", []):
            if question != body.get("question"):
                lines.append(f"Also answers: {question}")
        for key in ("scope", "mode"):
            if definition.get(key):
                lines.append(f"{key.capitalize()}: {definition[key]}")
        if definition.get("tags"):
            lines.append("Tags: " + ", ".join(definition["tags"]))
        if definition.get("dependencies"):
            lines.append("Uses: " + ", ".join(definition["dependencies"]))
        return "\n".join(lines)
    lines = [f"{kind.replace('_', ' ').capitalize()} {body.get('label') or body.get('id')}"]
    if body.get("description"):
        lines.append(body["description"])
    if body.get("aliases"):
        lines.append("Also called: " + ", ".join(body["aliases"]))
    return "\n".join(lines)


def catalog_brief(model: Model, domain: str | None) -> str:
    """Compact catalog for the query planner: names it may use and the codes behind labels."""
    lines = []
    dom = model.get("domain", domain) if domain else None
    if dom and dom.get("identifier_default"):
        lines.append(f"Bare identifiers matching /{dom['identifier_default']['pattern']}/ mean "
                     f"{dom['identifier_default']['field']}.")
    if dom and (dom.get("ai_context") or {}).get("instructions"):
        lines.append("Instructions: " + dom["ai_context"]["instructions"])
    names = {d["name"] for d in model.datasets(domain)}
    for ds in model.datasets(domain):
        lines.append(f"DATASET {ds['name']} ({ds['label']}): {ds['row_meaning']}")
        for f in ds["fields"]:
            mapping = model.value_mapping(f.get("value_mapping"))
            vals = ""
            if mapping:
                vals = " values: " + "; ".join(f"{label}={list(map(str, codes))}"
                                               for label, codes in value_groups(mapping).items())
            lines.append(f"  field {f['name']} ({f['label']}){vals}")
    for rel in model.all("relationship"):
        if rel["from"] in names or rel["to"] in names:
            pairs = ", ".join(f"{rel['from']}.{a} = {rel['to']}.{b}"
                              for a, b in zip(rel["from_columns"], rel["to_columns"]))
            lines.append(f"RELATIONSHIP {rel['name']}: {pairs} ({rel['cardinality']})")
    return "\n".join(lines)
