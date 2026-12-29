"""Render structural changes and relationships as plain-language sentences for business review."""

from __future__ import annotations

from typing import Any

from .diff import ORDER, get_at

CARDINALITY_PLAIN = {
    "one_to_one": "exactly one on each side",
    "many_to_one": "many to one",
    "many_to_many": "many to many",
}
JOIN_PLAIN = {"left_outer": "keep rows with no match", "inner": "drop rows with no match"}

ATTR_LABELS = {
    "label": "name",
    "description": "description",
    "row_meaning": "row meaning",
    "primary_key": "primary key",
    "unique_keys": "unique keys",
    "filter": "dataset filter",
    "source": "source",
    "connection": "connection",
    "dialect": "dialect",
    "default_columns": "default columns",
    "lookup": "lookup",
    "via": "relationships followed",
    "from": "from (many side)",
    "to": "to",
    "from_columns": "from fields",
    "to_columns": "to fields",
    "cardinality": "cardinality",
    "join_type": "unmatched rows",
    "values": "values",
    "value": "stored code",
    "value_mapping": "value mapping",
    "expression": "expression",
    "sql": "SQL",
    "dialects": "dialect variants",
    "datatype": "data type",
    "dimension": "dimension",
    "ai_context": "AI context",
    "synonyms": "synonyms",
    "instructions": "instructions",
    "examples": "example questions",
    "aliases": "aliases",
    "identifier_default": "identifier default",
    "owners": "owners",
    "expects": "expected result",
    "question": "question",
    "status": "status",
    "role": "role",
    "parameters": "parameters",
    "semantic_query": "semantic query",
    "dimensions": "approved groupings",
    "bindings": "bindings",
}

KIND_LABELS = {
    "domain": "Domain",
    "concept": "Business concept",
    "dataset": "Dataset",
    "relationship": "Relationship",
    "metric": "Metric",
    "value_mapping": "Value mapping",
    "verified_query": "Verified query",
    "test": "Test",
}
CHILD_LABELS = {"fields": "Field", "values": "Value"}


def fmt(v: Any, attr: str | None = None) -> str:
    if v is None or v == [] or v == "":
        return "(none)"
    if attr == "cardinality":
        return CARDINALITY_PLAIN.get(v, v)
    if attr == "join_type":
        return JOIN_PLAIN.get(v, v)
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        return ", ".join(fmt(x) for x in v)
    if isinstance(v, dict):
        if v.get("via") and v.get("field"):
            return f"{v['field']} via {', '.join(v['via'])}"
        if v.get("sql"):
            return "SQL: " + _short(v["sql"])
        if v.get("dialects"):
            return "; ".join(f"{d['dialect']}: {_short(d['expression'], 50)}" for d in v["dialects"])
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
    name = doc.get("label") or doc.get("question") or doc.get("name") or doc.get("id") or ""
    head = f'{KIND_LABELS.get(kind, kind)} "{name}"'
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


def where(kind: str, doc: dict | None, path: list) -> str:
    """Where a change lands, in words: 'Dataset "Licenses" › field "Status" › description'."""
    doc = doc or {}
    name = doc.get("label") or doc.get("question") or doc.get("name") or doc.get("id") or ""
    parts = [f'{KIND_LABELS.get(kind, kind)} "{name}"']
    i = 0
    while i < len(path):
        seg, nxt = path[i], path[i + 1] if i + 1 < len(path) else None
        if isinstance(seg, str) and seg in CHILD_LABELS and isinstance(nxt, dict):
            child = get_at(doc, path[: i + 2]) or {}
            parts.append(f'{CHILD_LABELS[seg].lower()} "{child.get("label") or nxt["id"]}"')
            i += 2
            continue
        break
    words = " ".join(ATTR_LABELS.get(s, s) for s in path[i:] if isinstance(s, str) and s != ORDER)
    return " › ".join(parts + ([words] if words else []))


def _child_detail(child: dict) -> str:
    if "value" in child and "label" in child:
        return f" ({child['value']})"
    if child.get("lookup"):
        return f" (looked up: {fmt(child['lookup'])})"
    expression = child.get("expression") or {}
    if expression.get("sql"):
        return f" ({_short(expression['sql'], 60)})"
    if expression.get("dialects"):
        return " (dialect-specific expression)"
    return ""


def describe_relationship(model, rel: dict) -> str:
    frm, to = model.dataset(rel["from"]), model.dataset(rel["to"])
    flabel, tlabel = (frm or {}).get("label", rel["from"]), (to or {}).get("label", rel["to"])
    pairs = " and ".join(f"{flabel}.{a} = {tlabel}.{b}" for a, b in zip(rel["from_columns"], rel["to_columns"]))
    return (f"{flabel} → {tlabel} when {pairs}. Expected: {CARDINALITY_PLAIN[rel['cardinality']]}; "
            f"when adding columns, {JOIN_PLAIN[rel['join_type']]}.")
