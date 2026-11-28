"""Render structural changes and relationships as plain-language sentences for business review."""

from __future__ import annotations

from typing import Any

from .diff import ORDER, get_at

USE_SHORT = {"qualify": "Qualify", "exclude": "Exclude", "enrich": "Enrich", "expand": "Expand"}
USE_PLAIN = {
    "qualify": "keep rows that have a match (EXISTS)",
    "exclude": "keep rows that have no match (NOT EXISTS)",
    "enrich": "add related columns, one related row per row",
    "expand": "one row per related match",
}
CARDINALITY_PLAIN = {
    "one_to_one": "exactly one on each side",
    "many_to_one": "many here to one there",
    "one_to_many": "one here to many there",
    "many_to_many": "many to many",
}

ATTR_LABELS = {
    "label": "name",
    "description": "description",
    "row_meaning": "row meaning",
    "identity": "identity",
    "population": "population filter",
    "source": "source",
    "table": "source table",
    "sql": "SQL",
    "default_columns": "default columns",
    "match": "match conditions",
    "conditions": "technical match conditions",
    "uses": "uses",
    "cardinality": "expected cardinality",
    "keep_unmatched": "keep rows with no match",
    "to": "target",
    "values": "value mapping",
    "literals": "source literals",
    "aliases": "aliases",
    "calculated": "calculation",
    "identifier_default": "identifier default",
    "example_questions": "example questions",
    "owners": "owners",
    "expects": "expected result",
    "question": "question",
    "text": "text",
    "status": "status",
    "role": "role",
    "parameters": "parameters",
}

KIND_LABELS = {
    "domain": "Domain",
    "vocabulary": "Value set",
    "dataset": "Dataset",
    "reference_query": "Reference query",
    "rule": "Model rule",
    "concept": "Business concept",
    "verified_example": "Verified example",
    "convention": "Convention",
}
CHILD_LABELS = {"fields": "Field", "relationships": "Relationship", "values": "Value"}


def fmt(v: Any, attr: str | None = None) -> str:
    if v is None or v == [] or v == "":
        return "(none)"
    if attr == "uses" and isinstance(v, list):
        return " + ".join(USE_SHORT.get(u, u) for u in v)
    if attr == "cardinality":
        return CARDINALITY_PLAIN.get(v, v)
    if attr == "match" and isinstance(v, list):
        return " and ".join(f"{a} = {b}" for a, b in v)
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        return ", ".join(fmt(x) for x in v)
    if isinstance(v, dict):
        if "sql" in v:
            return "SQL: " + _short(v["sql"])
        if "label" in v:
            return v["label"]
        return ", ".join(f"{k}={fmt(x)}" for k, x in v.items() if x not in (None, [], ""))
    return f'"{_short(str(v))}"'


def _short(s: str, n: int = 90) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe_change(kind: str, before_doc: dict | None, after_doc: dict | None, change: dict) -> str:
    path = change["path"]
    doc = after_doc or before_doc or {}
    name = doc.get("label") or doc.get("question") or doc.get("id") or ""
    head = f'{KIND_LABELS.get(kind, kind)} "{name}"'
    if kind == "rule":
        contract = doc.get("contract", {})
        if contract.get("kind") == "value_set" and (not path or path == ["contract", "members"]) and after_doc:
            def literals(rule):
                return [repr(v["text"]) if v["string"] else v["text"]
                        for v in (rule or {}).get("contract", {}).get("members", [])]
            before, after = literals(before_doc), literals(after_doc)
            added = [v for v in after if v not in before]
            removed = [v for v in before if v not in after]
            sentences = ([f'Include {", ".join(added)} in "{name}".'] if added else [])
            if removed:
                sentences.append(f'Remove {", ".join(removed)} from "{name}".')
            if sentences:
                return " ".join(sentences)
        if contract.get("kind") == "count_distinct_tuples" and (not path or path == ["contract", "fields"]) and after_doc:
            names = ", ".join(f["field"].replace("_", " ") for f in contract["fields"])
            return f'Count distinct combinations of {names} for "{name}". Keep raw values and null components.'
    if not path:
        if change["before"] is None:
            return f"Add {head}"
        if change["after"] is None:
            return f"Delete {head}"
        return f"Replace {head}"

    parts = [head]
    i = 0
    while i < len(path):
        seg = path[i]
        nxt = path[i + 1] if i + 1 < len(path) else None
        if isinstance(seg, str) and seg in CHILD_LABELS and isinstance(nxt, dict):
            child = get_at(after_doc, path[: i + 2]) or get_at(before_doc, path[: i + 2]) or {}
            parts.append(f'{CHILD_LABELS[seg].lower()} "{child.get("label") or nxt["id"]}"')
            i += 2
            continue
        break
    rest = path[i:]

    if not rest:
        verb = "add" if change["before"] is None else "remove" if change["after"] is None else "replace"
        target = parts.pop()
        detail = ""
        if verb == "add" and isinstance(change["after"], dict):
            detail = _child_detail(change["after"])
        return f"{' › '.join(parts)}: {verb} {target}{detail}"
    if rest[-1] == ORDER:
        return f"{' › '.join(parts)}: reorder {ATTR_LABELS.get(rest[-2], rest[-2]) if len(rest) > 1 else 'items'}"

    attr = rest[-1] if isinstance(rest[-1], str) else str(rest[-1])
    attr_label = " ".join(ATTR_LABELS.get(s, s) for s in rest if isinstance(s, str))
    return f"{' › '.join(parts)}: {attr_label} {fmt(change['before'], attr)} → {fmt(change['after'], attr)}"


def _child_detail(child: dict) -> str:
    if "uses" in child:
        return f" ({fmt(child.get('uses'), 'uses')}, {fmt(child.get('match'), 'match')})"
    if "literals" in child:
        return f" ({', '.join(child['literals'])})"
    if child.get("source"):
        return f" (column {child['source']})"
    if child.get("calculated"):
        return " (calculated)"
    return ""


def describe_relationship(ds: dict, rel: dict, target: dict | None) -> str:
    tlabel = target["label"] if target else rel["to"]
    pairs = " and ".join(f"{ds['label']}.{a} = {tlabel}.{b}" for a, b in rel["match"])
    uses = "; ".join(f"{USE_SHORT[u]}: {USE_PLAIN[u]}" for u in rel["uses"])
    return f"{ds['label']} → {tlabel} when {pairs}. Allowed uses — {uses}. Expected: {CARDINALITY_PLAIN[rel['cardinality']]}."
