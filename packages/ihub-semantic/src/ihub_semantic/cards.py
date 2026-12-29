"""Agent-facing text for each semantic object.

Retrieval indexes these cards instead of raw JSON, and the planner and assistant read the same text, so
what an agent finds is what it is shown. A card leads with the label and description, then adds what an
agent needs to use the object: synonyms and examples from `ai_context`, field labels, value-mapping
labels with their stored codes, and how relationships connect datasets. A value mapping's own card holds
every label with its codes, synonyms and description, and the fields that use it. Physical SQL is left out.
"""

from __future__ import annotations

from collections import Counter

from ihub_retrieval import MAX_EMBED_CHARS, terms

from .model import Model, value_groups

# A table's card is embedded whole or not at all: a card longer than the embedding input is told in parts.
TABLE_CARD_CHARS = MAX_EMBED_CHARS


# How answering uses what an author writes. SEARCH: it is in a card that answering searches, by words and by
# embeddings (dataset ranking reads `routing.ROUTING_KINDS`; an approved wording is matched on its verified
# query's card). PROMPT: the LLM planner is told it when its object is described or the question matched it
# (`planner_context`). RESOLVE: a question's or a plan's words are turned into stored codes by lookup of it
# (`values.Lexicon`). A sentence instead says why answering leaves the attribute out.
SEARCH, PROMPT, RESOLVE = "search", "prompt", "resolve"
_NAMED = (PROMPT,)  # an identifier or a reference: the planner is shown it and writes it; people say the label
_MEANING = (SEARCH, PROMPT)
_AI = {"ai_context.instructions": _MEANING, "ai_context.synonyms": _MEANING, "ai_context.examples": _MEANING}
_DOMAIN = "Every object is listed under the domain a question is asked in."
_PHYSICAL = "Physical SQL: the compiler reads it. A question is asked and planned in business terms."
_RECORD = "A record of who owns, approved or produced it, not of what it means."
_EXPRESSION = {"expression.sql": _NAMED, "expression.dialects.dialect": _PHYSICAL, "expression.dialects.expression": _PHYSICAL}
_LOOKUP = ("Where a lookup field reads its value: the compiler follows it (`lookups`). A question names the field "
           "like any other, by its label and description.")
_TEST = ("A test checks answers; it does not describe the catalog. Dataset ranking leaves tests out, since a test's "
         "wording outvoted the dataset a new question named (`routing.ROUTING_KINDS`).")
# Every attribute of every kind of catalog object (`models.KIND_MODELS`), by its stored path. Adding an attribute
# to a model fails `test_attribute_coverage.py` until it is declared here, and the test holds each declaration
# of a text attribute to what the cards and the planner context really contain.
ATTRIBUTE_USE: dict[str, dict[str, tuple[str, ...] | str]] = {
    "domain": {
        "name": _NAMED, "label": (PROMPT,), "description": (PROMPT,),
        "owners.business": _RECORD, "owners.developer": _RECORD, "owners.reviewer": _RECORD,
        "identifier_default.field": (PROMPT,), "identifier_default.pattern": (PROMPT,),
        "identifier_default.example": "Shown to the author beside the pattern; the pattern is what the planner is told.",
        "ai_context.instructions": (PROMPT,),
        "ai_context.synonyms": "A question is asked inside a domain the person chose; nothing ranks domains.",
        "ai_context.examples": "A question is asked inside a domain the person chose; nothing ranks domains.",
    },
    "concept": {
        "name": _NAMED, "domain": _DOMAIN, "label": _MEANING, "description": _MEANING,
        "category": "Says whether the concept is a thing or a property of one, for the Domain page.",
        "bindings": _NAMED, **_AI,
    },
    "dataset": {
        "name": _NAMED, "domain": _DOMAIN, "label": _MEANING, "description": _MEANING, "row_meaning": _MEANING,
        "connection": _PHYSICAL, "source": _PHYSICAL, "filter.sql": _PHYSICAL, "filter.dialects.dialect": _PHYSICAL,
        "filter.dialects.expression": _PHYSICAL, "primary_key": _NAMED,
        "unique_keys": "Used to check a relationship's cardinality; the planner is told the primary key.",
        "distinct": (PROMPT,),
        "settings.default_columns": "The columns an answer shows when the plan names none (`compiler`).",
        "fields.name": _NAMED, "fields.label": _MEANING, "fields.description": _MEANING,
        "fields.expression.sql": _PHYSICAL, "fields.expression.dialects.dialect": _PHYSICAL,
        "fields.expression.dialects.expression": _PHYSICAL,
        "fields.lookup.via": _LOOKUP, "fields.lookup.field": _LOOKUP,
        "fields.datatype": (PROMPT,), "fields.dimension.is_time": (PROMPT,), "fields.value_mapping": (RESOLVE,),
        **{f"fields.{path}": use for path, use in _AI.items()}, **_AI,
    },
    "relationship": {
        "name": _NAMED, "domain": _DOMAIN, "label": _MEANING, "description": _MEANING,
        "from": _NAMED, "to": _NAMED, "from_columns": _NAMED, "to_columns": _NAMED, "cardinality": (PROMPT,),
        "join_type": "How the compiler joins; a plan says whether related rows are required (`related`, `include`).",
        **_AI,
    },
    "metric": {
        "name": _NAMED, "domain": _DOMAIN, "label": _MEANING, "description": _MEANING, "dataset": _NAMED,
        **_EXPRESSION, "datatype": "How a result is formatted; the planner picks a metric by what it measures.",
        **_AI,
    },
    "value_mapping": {
        "name": "A field names its mapping; the planner is told the values on the field's line.",
        "domain": _DOMAIN, "label": (SEARCH,), "description": (SEARCH,),
        "values.value": (SEARCH, PROMPT, RESOLVE), "values.label": (SEARCH, PROMPT, RESOLVE),
        "values.description": _MEANING, "values.synonyms": (SEARCH, PROMPT, RESOLVE),
    },
    # A verified query answers as it was reviewed: it is found by search and never planned.
    "verified_query": {
        "name": "An identifier; an approved wording is matched by the question.", "domain": _DOMAIN,
        "label": (SEARCH,), "question": (SEARCH,), "questions": (SEARCH,), "description": (SEARCH,),
        "scope": (SEARCH,), "tags": (SEARCH,), "parameters.name": (SEARCH,), "parameters.field": (SEARCH,),
        "parameters.description": (SEARCH,), "dimensions": (SEARCH,),
        "ai_context.instructions": (SEARCH,), "ai_context.synonyms": (SEARCH,), "ai_context.examples": (SEARCH,),
        "connection": _PHYSICAL, "dialect": _PHYSICAL, "sql": _PHYSICAL,
        "parameters.datatype": "How an input is read and bound.", "parameters.default": "The value an input takes when none is given.",
        "semantic_query": "The reviewed SQL's modelled form, checked on validation; the SQL is what runs.",
        "status": "Decides whether the query may answer (`studio.consumption.gate`).",
        "use_as_onboarding_question": "Lists the question as a suggestion on the Ask page.",
        "verified_at": _RECORD, "verified_by": _RECORD, "owner": _RECORD, "artifact": _RECORD,
        "source_assets": _RECORD, "result_columns": "The reviewed result's columns, kept to detect a change in them.",
    },
    "test": dict.fromkeys(("name", "domain", "question", "expects.dataset", "expects.operations", "expects.row_count",
                           "expects.key_set", "expects.key_counts", "origin", "note"), _TEST),
}


# How a card's line of synonyms and its line of example questions begin. `search_parts` finds them again.
ALSO_CALLED = "Also called: "
EXAMPLE_QUESTIONS = "Example questions: "


def _ai(body: dict) -> list[str]:
    ai = body.get("ai_context") or {}
    out = []
    if ai.get("synonyms"):
        out.append(ALSO_CALLED + ", ".join(ai["synonyms"]))
    if ai.get("instructions"):
        out.append("Instructions: " + ai["instructions"])
    if ai.get("examples"):
        out.append(EXAMPLE_QUESTIONS + "; ".join(ai["examples"]))
    return out


def search_parts(text: str, names: list[str]) -> tuple[str, str, str]:
    """A card as word search weighs it (`ihub_retrieval.Document.parts`): what the object is called (`names` and
    the card's synonyms), what the card says, and the example questions it gives.

    A word in a name counts the same whatever the word. In an example question, where an author says which
    object answers such a question, it counts twice what it does in the rest of the card. An embedding reads
    the card whole."""
    called, says, examples = list(names), [], []
    for line in text.split("\n"):
        if line.startswith(EXAMPLE_QUESTIONS):
            examples.append(line[len(EXAMPLE_QUESTIONS):])
        elif line.startswith(ALSO_CALLED):
            called.append(line[len(ALSO_CALLED):])
        else:
            says.append(line)
    return "\n".join(called), "\n".join(says), "\n".join(examples)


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
        return mapping_cards(model, body)[0]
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
            lines.append("Inputs: " + ", ".join(
                p["name"] + (f" ({p['field']})" if p.get("field") else "")
                + (f": {p['description']}" if p.get("description") else "") for p in body["parameters"]))
        if body.get("dimensions"):
            lines.append("Can be grouped by: " + ", ".join(body["dimensions"]))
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


# Fields a value mapping's card names as using it, before it counts the rest.
MAPPING_USED_BY = 10


def mapping_cards(model: Model, mapping: dict, used_by: list[tuple[str, str]] | None = None,
                  limit: int = TABLE_CARD_CHARS) -> list[str]:
    """A value mapping as readable text: each business label with its stored codes, the synonyms people use for
    it and what it means, then the fields that use the mapping.

    One card when it fits `limit` characters. A longer mapping is told in parts, as a wide table is
    (`table_cards`): each within the limit, each naming the mapping, its place among the parts and the fields
    that use it, so every label and synonym is in a text the embedding provider reads whole.

    `used_by` is the (dataset, field) names that use the mapping (`values.Lexicon.fields`); left out, the
    model's fields are read for it."""
    if used_by is None:
        used_by = [(ds["name"], f["name"]) for ds in model.datasets() for f in ds["fields"]
                   if f.get("value_mapping") == mapping["name"]]
    synonyms: dict[str, list[str]] = {}
    meanings: dict[str, list[str]] = {}
    for v in mapping["values"]:
        synonyms.setdefault(v["label"], []).extend(s for s in v.get("synonyms") or [] if s not in synonyms[v["label"]])
        if v.get("description") and v["description"] not in meanings.setdefault(v["label"], []):
            meanings[v["label"]].append(v["description"])
    items = []
    for label, codes in value_groups(mapping).items():
        inside = ", ".join(map(str, codes)) + (f"; also: {', '.join(sorted(synonyms[label]))}" if synonyms[label] else "")
        items.append(f"{label} ({inside})" + (f": {' / '.join(meanings[label])}" if meanings.get(label) else ""))
    fields = []
    for ds_name, field_name in used_by[:MAPPING_USED_BY]:
        ds = model.dataset(ds_name) or {}
        f = model.field(ds_name, field_name) or {}
        fields.append(f"{ds.get('label', ds_name)} › {f.get('label', field_name)} ({ds_name}.{field_name})")
    users = ("Used by: " + "; ".join(fields) + (f"; and {len(used_by) - len(fields)} more fields"
                                                if len(used_by) > len(fields) else "")) if fields else ""
    title = f"Value mapping {mapping['label']} ({mapping['name']})"
    whole = "\n".join(filter(None, [title, mapping.get("description"), "Values: " + "; ".join(items) if items else "",
                                    users]))
    if len(whole) <= limit:
        return [whole]
    about = _within(mapping.get("description") or "", limit // 4)
    users = _within(users, limit // 4)
    head = len(f"{title} (part 9999 of 9999)\n{about}\n{users}\n")
    room = max(limit - head, 200)
    bodies = _filled("Values: ", "; ", [_within(item, room - len("Values: ")) for item in items], room)
    return ["\n".join(filter(None, [f"{title} (part {n} of {len(bodies)})", about, body, users]))[:limit]
            for n, body in enumerate(bodies, 1)]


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
# Of the planner context's room, what the sections after the full datasets may count on: the other datasets'
# one-liners, the relationships, the metrics and the concepts. They use more when the full datasets leave it.
PLANNER_REST_SHARE = 0.25
# Values of one field the planner is shown, the ones the question names first. The rest are counted: the planner
# may write one by its label, and the plan check turns that into its codes (`planner.hold_values`).
VALUES_SHOWN = 30
# Of a value's description, what its field's line tells.
VALUE_MEANING_CHARS = 160
# Lines that say which stored codes the question's own words stand for.
NAMED_VALUES = 20
# Concepts the planner is shown: the ones the question matched, then those bound to a described dataset.
CONCEPTS_SHOWN = 5


def _field_line(model: Model, f: dict, *, detail: bool = True, key: bool = False, named=()) -> str:
    """One field for the planner. `named` holds the stored codes of this field the question names."""
    kind = f.get("datatype") or "type not recorded"
    if (f.get("dimension") or {}).get("is_time"):
        kind += ", time"
    if key:
        kind += ", key"
    if not detail:
        return f"  field {f['name']} ({f['label']}; {kind})"
    ai = f.get("ai_context") or {}
    also = f"; also called: {', '.join(ai['synonyms'])}" if ai.get("synonyms") else ""
    text = f"  field {f['name']} ({f['label']}; {kind}{also})"
    if f.get("description"):
        text += f": {f['description']}"
    mapping = model.value_mapping(f.get("value_mapping"))
    if mapping:
        synonyms: dict[str, set[str]] = {}
        meaning: dict[str, str] = {}
        for v in mapping["values"]:
            synonyms.setdefault(v["label"], set()).update(v.get("synonyms") or [])
            if v.get("description"):
                meaning.setdefault(v["label"], v["description"])
        groups = list(value_groups(mapping).items())
        if named:  # stable: the mapping's order among the named, then among the others
            groups.sort(key=lambda group: not any(str(code) in named for code in group[1]))

        def value(label: str, codes: list) -> str:
            notes = ([f"also: {', '.join(sorted(synonyms[label]))}"] if synonyms[label] else []) + (
                [f"means: {_within(meaning[label], VALUE_MEANING_CHARS)}"] if label in meaning else [])
            return f"{label}={list(map(str, codes))}" + (f" ({'; '.join(notes)})" if notes else "")

        told = "; ".join(value(label, codes) for label, codes in groups[:VALUES_SHOWN])
        more = len(groups) - VALUES_SHOWN
        text += " values: " + told + (f"; and {more} more values, which a filter may name by label" if more > 0 else "")
    if ai.get("instructions"):
        text += f" Instructions: {ai['instructions']}"
    if ai.get("examples"):
        text += " Example questions: " + "; ".join(ai["examples"])
    return text


def _dataset_head(ds: dict) -> list[str]:
    head = f"DATASET {ds['name']} ({ds['label']}): {ds['row_meaning'] or 'row meaning not defined'}"
    if ds.get("distinct"):
        head += f" ({DISTINCT_NOTE[0].lower()}{DISTINCT_NOTE[1:]})"
    lines = [head]
    if ds.get("description"):
        lines.append("  " + ds["description"])
    return lines + ["  " + line for line in _ai(ds)]


def _dataset_brief(model: Model, ds: dict, named: dict[str, set[str]]) -> list[str]:
    key = set(ds.get("primary_key") or [])
    return _dataset_head(ds) + [_field_line(model, f, key=f["name"] in key, named=named.get(f["name"], ()))
                                for f in ds["fields"]]


def _size(lines: list[str]) -> int:
    return sum(len(line) + 1 for line in lines)


def _fitted(lines: list[str], room: int, omitted) -> list[str]:
    """As many of `lines` as fit `room` characters, then `omitted(count)` saying how many were left out."""
    if _size(lines) <= room:
        return lines
    kept, used = [], len(omitted(len(lines))) + 1
    for line in lines:
        if used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    return kept + [omitted(len(lines) - len(kept))]


def _dataset_within(model: Model, ds: dict, room: int, wanted: set[str], named: dict[str, set[str]]) -> list[str]:
    """One dataset for the planner in `room` characters, when all of it does not fit.

    Every field is told by name, label and type. The room that leaves goes to whole lines (description, stored
    codes, instructions): the key and the fields with a value the question names first, then the fields the
    question names, the ones sharing its rarer words ahead, then the others in order. When a line each does not
    fit, the key and the named fields keep a line, the others are listed by name, and the ones that still do
    not fit are counted as omitted."""
    key = set(ds.get("primary_key") or [])
    fields = ds["fields"]
    words = [wanted & (terms(f["name"]) | terms(f["label"])) for f in fields]
    spread = Counter(t for found in words for t in found)
    weight = [float("inf") if f["name"] in key or f["name"] in named else sum(1 / spread[t] for t in found)
              for f, found in zip(fields, words)]
    order = sorted(range(len(fields)), key=lambda i: -weight[i])  # stable: the dataset's order among equals
    head = _fitted(_dataset_head(ds), room // 2, lambda n: f"  ({n} more lines of this dataset omitted)")

    def line(f: dict, detail: bool = True) -> str:
        return _field_line(model, f, detail=detail, key=f["name"] in key, named=named.get(f["name"], ()))

    short = [line(f, False) for f in fields]
    left = room - _size(head)
    if _size(short) <= left:
        lines, left = list(short), left - _size(short)
        for i in order:
            whole = line(fields[i])
            if len(whole) - len(short[i]) <= left:
                lines[i], left = whole, left - (len(whole) - len(short[i]))
        return head + lines
    left -= len(f"  other fields:  (and {len(fields)} more fields omitted)") + 1
    told, lines_room = {}, left // 2
    for i in order:
        if not weight[i]:
            break
        text = next((text for text in (line(fields[i]), short[i]) if len(text) + 1 <= lines_room), None)
        if text is None:
            break
        told[i] = text
        lines_room -= len(text) + 1
    left -= sum(len(text) + 1 for text in told.values())
    names = []
    for i, f in enumerate(fields):
        if i in told:
            continue
        if len(f["name"]) + 2 > left:
            break
        names.append(f["name"])
        left -= len(f["name"]) + 2
    more = len(fields) - len(told) - len(names)
    lines = head + [told[i] for i in sorted(told)]
    if names:
        lines.append("  other fields: " + ", ".join(names) + (f" (and {more} more fields omitted)" if more else ""))
    elif more:
        lines.append(f"  ({more} more fields omitted)")
    return lines


def _named_values(model: Model, question: str, datasets: list[dict]) -> tuple[list[str], dict[str, dict[str, set[str]]]]:
    """What the question's own words stand for among the stored values of these datasets: a line for each, and
    for each dataset the codes named of each of its fields. A word is resolved by lookup (`values.bind`), for a
    dataset's own fields and the fields one relationship away."""
    lines: dict[tuple, str] = {}
    named: dict[str, dict[str, set[str]]] = {}
    if not question or not model.elements.get("value_mapping"):
        return [], named
    from . import values
    for ds in datasets:
        for scope, field_name, literals, _, negated, how in values.bind(question, model, ds, []):
            holder = ds["name"]
            if scope is not None:
                rel = model.relationship(scope)
                holder = rel["to"] if rel["from"] == ds["name"] else rel["from"]
            else:
                named.setdefault(ds["name"], {}).setdefault(field_name, set()).update(literals)
            phrase, _, meaning = how.partition(" → ")
            lines.setdefault((holder, field_name, tuple(literals), negated),
                             f"  {phrase} is {meaning.rpartition(' (')[0]}: {holder}.{field_name} "
                             f"{'not in' if negated else 'in'} {literals}")
    told = list(lines.values())
    if len(told) > NAMED_VALUES:
        told = told[:NAMED_VALUES] + [f"  ({len(told) - NAMED_VALUES} more named values omitted)"]
    return told, named


def _detail(body: dict) -> str:
    """What an author wrote about a metric, relationship or concept beyond its definition, on its line."""
    parts = ([body["description"]] if body.get("description") else []) + _ai(body)
    return "".join(f" | {part}" for part in parts)


def planner_context(model: Model, domain: str | None, ranked: list[str], today: str,
                    max_tokens: int = PLANNER_CONTEXT_TOKENS, question: str = "",
                    matched: list[str] | tuple[str, ...] = ()) -> tuple[str, list[str]]:
    """Catalog context for the LLM planner, best datasets first, within `max_tokens`.

    The top FULL_DATASETS datasets of `ranked` (names, best first) are described in full: description, AI
    context, and every field's name, label, synonyms, data type, time and key flags, description, stored codes
    with their synonyms and what each means, instructions and examples. Other datasets get one line. Relationships that touch a
    described dataset, the domain's metrics and a few concepts follow. Returns the text and the datasets
    described in full.

    Detail follows relevance. `matched` is the refs of the other cards the question matched
    (`routing.rank_datasets`): those metrics, relationships and concepts come first in their lists with what
    their authors wrote about them (description, synonyms, instructions), as do the metrics of the described
    datasets, the relationships between them and the concepts bound to them. The values the question itself
    names are resolved by lookup and told ahead of the datasets, with the stored codes to filter on; a field
    with many values shows those first and counts the rest.

    Nothing is cut part way. Fewer datasets are described in full when they would pass their share of the room;
    when the best one alone does, the fields `question` names and the key keep their detail and the rest are told
    more briefly. The other datasets, the relationships, the metrics and the concepts are listed while they fit,
    each list ending with how many it omitted."""
    budget = max_tokens * 4
    dom = model.get("domain", domain) if domain else None
    head = [f"Today is {today}."]
    if dom and dom.get("description"):
        head.append(_within(f"Catalog {dom['label']}: {dom['description']}", budget // 8))
    if dom and dom.get("identifier_default"):
        head.append(f"Bare identifiers matching /{dom['identifier_default']['pattern']}/ mean "
                    f"{dom['identifier_default']['field']}.")
    if dom and (dom.get("ai_context") or {}).get("instructions"):
        head.append(_within("Instructions: " + dom["ai_context"]["instructions"], budget // 4))
    datasets = {d["name"]: d for d in model.datasets(domain)}
    order = [n for n in ranked if n in datasets] + [n for n in datasets if n not in ranked]
    full = order[:FULL_DATASETS]
    said, named = _named_values(model, question, [datasets[n] for n in full])
    if said:
        head += ["VALUES NAMED IN THE QUESTION, with the stored codes to filter on:"] + said
    place = {ref: n for n, ref in enumerate(matched)}

    def first(kind: str, name: str, also: bool) -> tuple[int, int]:
        """Matched ones in the order they matched, then the ones `also` relevant, then the rest."""
        return (0, place[f"{kind}:{name}"]) if f"{kind}:{name}" in place else (1 if also else 2, 0)

    def relationship(rel: dict, detail: bool) -> str:
        pairs = ", ".join(f"{rel['from']}.{a} = {rel['to']}.{b}" for a, b in zip(rel["from_columns"], rel["to_columns"]))
        return (f"RELATIONSHIP {rel['name']} ({rel['label']}): {pairs} ({rel['cardinality']})"
                + (_detail(rel) if detail else ""))

    def metric(m: dict, detail: bool) -> str:
        text = m["expression"].get("sql") or m["expression"]["dialects"][0]["expression"]
        return (f"METRIC {m['name']} ({m['label']}): {text}" + (f" over {m['dataset']}" if m.get("dataset") else "")
                + (_detail(m) if detail else ""))

    def concept(c: dict) -> str:
        return f"CONCEPT {c['label']} ({c['name']}): implemented by {', '.join(c['bindings'])}" + _detail(c)

    def bound(c: dict, described: set[str]) -> bool:
        return any(ref.partition(":")[0] == "dataset" and ref.partition(":")[2].split("/")[0] in described
                   for ref in c["bindings"])

    def other(name: str) -> str:
        return f"{name} ({datasets[name]['label']}): {datasets[name]['row_meaning']}"

    def after(full: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
        """The one-liners, relationships, metrics and concepts that follow these described datasets."""
        described = set(full)
        touching = [(first("relationship", r["name"], r["from"] in described and r["to"] in described), r)
                    for r in model.all("relationship") if r["from"] in described or r["to"] in described]
        metrics = [(first("metric", m["name"], m.get("dataset") in described), m)
                   for m in model.all("metric") if not domain or m["domain"] == domain]
        concepts = [(first("concept", c["name"], True), c) for c in model.all("concept")
                    if (not domain or c["domain"] == domain) and (f"concept:{c['name']}" in place or bound(c, described))]
        return ([other(n) for n in order if n not in described],
                [relationship(r, rank[0] < 2) for rank, r in sorted(touching, key=lambda item: item[0])],
                [metric(m, rank[0] < 2) for rank, m in sorted(metrics, key=lambda item: item[0])],
                [concept(c) for _, c in sorted(concepts, key=lambda item: item[0])[:CONCEPTS_SHOWN]])

    room = budget - _size(head)
    briefs = [_dataset_brief(model, datasets[n], named.get(n, {})) for n in full]

    def spare() -> int:
        """Room the described datasets may use: all of it but what the later sections need, up to their share."""
        others, relationships, metrics, concepts = after(full)
        listed = len("OTHER DATASETS: ") + sum(len(item) + 2 for item in others) if others else 0
        return room - min(int(budget * PLANNER_REST_SHARE),
                          listed + _size(relationships) + _size(metrics) + _size(concepts))

    while len(full) > 1 and sum(map(_size, briefs)) > spare():
        full, briefs = full[:-1], briefs[:-1]
    if briefs and _size(briefs[0]) > spare():
        briefs = [_dataset_within(model, datasets[full[0]], spare(), terms(question), named.get(full[0], {}))]
    lines = head + [line for brief in briefs for line in brief]
    others, relationships, metrics, concepts = after(full)
    left = budget - _size(lines)
    # Each later section may use what is left, less what the ones after it need of their share.
    share = int(budget * PLANNER_REST_SHARE) // 4
    needs = [min(share, _size(concepts)), min(share, _size(metrics)), min(share, _size(relationships))]
    if others:
        allowed = left - sum(needs) - len("OTHER DATASETS: ")
        kept, used = others, 0
        if sum(len(item) + 2 for item in others) > allowed:
            kept, used = [], len(f"and {len(others)} more datasets omitted") + 2
            for item in others:
                if used + len(item) + 2 > allowed:
                    break
                kept.append(item)
                used += len(item) + 2
        more = len(others) - len(kept)
        if kept or more:
            lines.append("OTHER DATASETS: " + "; ".join(kept + ([f"and {more} more datasets omitted"] if more else [])))
        left = budget - _size(lines)
    lines += _fitted(relationships, left - needs[0] - needs[1], lambda n: f"({n} more relationships of these datasets omitted)")
    lines += _fitted(metrics, budget - _size(lines) - needs[0], lambda n: f"({n} more metrics omitted)")
    lines += _fitted(concepts, budget - _size(lines), lambda n: f"({n} more concepts omitted)")
    return "\n".join(_fitted(lines, budget, lambda n: f"({n} more lines omitted)")), full
