"""Agent-facing text for each semantic object.

Retrieval indexes these cards instead of raw JSON, and the planner and assistant read the same text, so
what an agent finds is what it is shown. A card leads with the label and description, then adds what an
agent needs to use the object: synonyms and examples from `ai_context`, field labels, value-mapping
labels with their stored codes, and how relationships connect datasets. Physical SQL is left out.
"""

from __future__ import annotations

from ihub_retrieval import MAX_EMBED_CHARS

from .model import Model, value_groups

# A table's card is embedded whole or not at all: a card longer than the embedding input is told in parts.
TABLE_CARD_CHARS = MAX_EMBED_CHARS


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


DISTINCT_NOTE = "Rows are distinct combinations of the fields: duplicate source rows are counted once"


def card(model: Model, kind: str, body: dict) -> str:
    if kind == "dataset":
        lines = [f"Dataset {body['label']} ({body['name']})"]
        if body.get("description"):
            lines.append(body["description"])
        if body.get("row_meaning"):
            lines.append(f"One row: {body['row_meaning']}")
        if body.get("distinct"):
            lines.append(DISTINCT_NOTE)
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
    if kind == "verified_query":
        lines = [f"Verified query: {body['question']}"]
        lines += [f"Also answers: {q}" for q in body.get("questions", [])]
        if body.get("label"):
            lines.append(body["label"])
        if body.get("description"):
            lines.append(body["description"])
        if body.get("scope"):
            lines.append(f"Scope: {body['scope']}")
        if body.get("parameters"):
            lines.append("Inputs: " + ", ".join(p["name"] + (f" ({p['field']})" if p.get("field") else "")
                                                for p in body["parameters"]))
        if body.get("tags"):
            lines.append("Tags: " + ", ".join(body["tags"]))
        from .deps import dependencies
        uses = [d for d in dependencies(model, kind, body) if not d.startswith("domain:")]
        if uses:
            lines.append("Uses: " + ", ".join(uses))
        return "\n".join(lines + _ai(body))
    if kind == "metric":
        text = body["expression"].get("sql") or body["expression"]["dialects"][0]["expression"]
        lines = [f"Metric {body['label']} ({body['name']})"]
        if body.get("description"):
            lines.append(body["description"])
        home = model.dataset(body.get("dataset")) if body.get("dataset") else None
        lines.append(f"Measures: {text}" + (f" over {home['label']}" if home else ""))
        return "\n".join(lines + _ai(body))
    lines = [f"{kind.replace('_', ' ').capitalize()} {body.get('label') or body.get('name')}"]
    if body.get("description"):
        lines.append(body["description"])
    if body.get("bindings"):
        lines.append("Implemented by: " + ", ".join(body["bindings"]))
    return "\n".join(lines + _ai(body))


def table_cards(table: dict, limit: int = TABLE_CARD_CHARS) -> list[str]:
    """A discovered source table as readable text: its name, key, columns with types, and references.

    One card when it fits `limit` characters, which is nearly every table. A wider table is told in parts, each
    within the limit and each naming the table, its place among the parts and the key, so every column and
    reference is in a text the embedding provider reads whole. The mapped dataset is left out on purpose, so the
    text (and its embedding) is the same in every draft."""
    columns = table.get("columns") or []
    keys = [c["name"] for c in columns if c.get("pk")]
    named = [f"{c['name']} ({c['type']})" if c.get("type") else c["name"] for c in columns]
    references = [f"{fk['column']} → {fk['ref_table']}.{fk['ref_column']}" for fk in table.get("foreign_keys") or []]
    lines = [f"Source table {table['name']}"]
    if keys:
        lines.append("Key: " + ", ".join(keys))
    if named:
        lines.append("Columns: " + ", ".join(named))
    if references:
        lines.append("References: " + "; ".join(references))
    whole = "\n".join(lines)
    if len(whole) <= limit:
        return [whole]
    key = _within("Key: " + ", ".join(keys), limit // 4) if keys else ""
    # What every part starts with, at its longest: the part numbers are not known until the parts are.
    head = len(f"Source table {table['name']} (part 9999 of 9999)\n{key}\n")
    room = max(limit - head, 200)
    bodies = _filled("Columns: ", ", ", named, room) + _filled("References: ", "; ", references, room)
    return ["\n".join(filter(None, [f"Source table {table['name']} (part {n} of {len(bodies)})", key, body]))[:limit]
            for n, body in enumerate(bodies, 1)]


def _within(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 2].rstrip(", ") + " …"


def _filled(lead: str, separator: str, items: list[str], room: int) -> list[str]:
    """`items` as lines of at most `room` characters, each starting with `lead`. No item is split."""
    lines, current, length = [], [], len(lead)
    for item in items:
        if current and length + len(separator) + len(item) > room:
            lines.append(lead + separator.join(current))
            current, length = [], len(lead)
        length += len(item) + (len(separator) if current else 0)
        current.append(item)
    if current:
        lines.append(lead + separator.join(current))
    return lines


FULL_DATASETS = 4
PLANNER_CONTEXT_TOKENS = 6000  # about four characters a token


def _dataset_brief(model: Model, ds: dict) -> list[str]:
    head = f"DATASET {ds['name']} ({ds['label']}): {ds['row_meaning'] or 'row meaning not defined'}"
    if ds.get("distinct"):
        head += f" ({DISTINCT_NOTE[0].lower()}{DISTINCT_NOTE[1:]})"
    lines = [head]
    if ds.get("description"):
        lines.append("  " + ds["description"])
    lines += ["  " + line for line in _ai(ds)]
    for f in ds["fields"]:
        kind = f.get("datatype") or "type not recorded"
        if (f.get("dimension") or {}).get("is_time"):
            kind += ", time"
        text = f"  field {f['name']} ({f['label']}; {kind})"
        if f.get("description"):
            text += f": {f['description']}"
        mapping = model.value_mapping(f.get("value_mapping"))
        if mapping:
            text += " values: " + "; ".join(f"{label}={list(map(str, codes))}"
                                            for label, codes in value_groups(mapping).items())
        instructions = (f.get("ai_context") or {}).get("instructions")
        if instructions:
            text += f" Instructions: {instructions}"
        lines.append(text)
    return lines


def planner_context(model: Model, domain: str | None, ranked: list[str], today: str,
                    max_tokens: int = PLANNER_CONTEXT_TOKENS) -> tuple[str, list[str]]:
    """Catalog context for the LLM planner, best datasets first.

    The top FULL_DATASETS datasets of `ranked` (names, best first) are described in full: description, AI
    context, and every field's name, label, data type, time flag, description, stored codes and
    instructions. Other datasets get one line. Relationships that touch a described dataset and the
    domain's metrics follow. Fewer datasets are described in full when the text would pass max_tokens.
    Returns the text and the datasets described in full."""
    dom = model.get("domain", domain) if domain else None
    head = [f"Today is {today}."]
    if dom and dom.get("identifier_default"):
        head.append(f"Bare identifiers matching /{dom['identifier_default']['pattern']}/ mean "
                    f"{dom['identifier_default']['field']}.")
    if dom and (dom.get("ai_context") or {}).get("instructions"):
        head.append("Instructions: " + dom["ai_context"]["instructions"])
    datasets = {d["name"]: d for d in model.datasets(domain)}
    order = [n for n in ranked if n in datasets] + [n for n in datasets if n not in ranked]

    def render(full: list[str]) -> str:
        lines = list(head)
        for name in full:
            lines += _dataset_brief(model, datasets[name])
        rest = [n for n in order if n not in full]
        if rest:
            lines.append("OTHER DATASETS: " + "; ".join(
                f"{n} ({datasets[n]['label']}): {datasets[n]['row_meaning']}" for n in rest))
        for rel in model.all("relationship"):
            if rel["from"] in full or rel["to"] in full:
                pairs = ", ".join(f"{rel['from']}.{a} = {rel['to']}.{b}"
                                  for a, b in zip(rel["from_columns"], rel["to_columns"]))
                lines.append(f"RELATIONSHIP {rel['name']} ({rel['label']}): {pairs} ({rel['cardinality']})")
        for m in model.all("metric"):
            if not domain or m["domain"] == domain:
                text = m["expression"].get("sql") or m["expression"]["dialects"][0]["expression"]
                lines.append(f"METRIC {m['name']} ({m['label']}): {text}" + (f" over {m['dataset']}" if m.get("dataset") else ""))
        return "\n".join(lines)
    full = order[:FULL_DATASETS]
    text = render(full)
    while len(full) > 1 and len(text) > max_tokens * 4:
        full = full[:-1]
        text = render(full)
    return text[:max_tokens * 4], full
