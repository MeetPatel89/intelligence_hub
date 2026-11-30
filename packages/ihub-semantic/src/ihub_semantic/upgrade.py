"""Upgrade catalog/v1 object bodies to catalog/v2 (the Ossie-aligned format).

The upgrade works on a whole bundle because v1 and v2 objects do not map one to one:

- a v1 dataset whose source is SQL becomes a base query;
- relationships nested in a v1 dataset become top-level Relationship objects. Ossie fixes `from` as the
  many side, so a one-to-many relationship is flipped, and a name used by two datasets gets the owning
  dataset's name as a prefix;
- vocabularies become value mappings with one entry per stored code, owned by the domain of the
  datasets that use them;
- conventions become the instructions in their domain's `ai_context`, and verified examples become tests.

`upgrade` returns the new bundle, the reference renames ({old ref: new ref}) for everything that points
at objects, and notes about anything that could not be carried over.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from sqlglot import exp

from . import expressions as ex
from .models import normalize

SIMPLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
V1_KINDS = ("domain", "vocabulary", "dataset", "reference_query", "rule", "concept", "verified_example",
            "convention")


def column_expression(column: str) -> dict:
    """Ossie expression for a source column, quoted when it is not a plain identifier."""
    if SIMPLE.match(column):
        try:
            node = ex.parse(column)
            if isinstance(node, exp.Column) and node.name == column and not node.table:
                return {"sql": column}
        except ex.ExpressionError:
            pass
    return {"sql": '"' + column.replace('"', '""') + '"'}


def sql_expression(sql: str) -> dict:
    """An expression over the v1 source row alias `t`. Portable text drops the alias; text that needs
    the source's own syntax (subqueries, for example) keeps it as an ANSI_SQL variant."""
    try:
        node = ex.parse(sql, ex.ANSI)
        stripped = node.transform(
            lambda n: exp.column(n.this.copy()) if isinstance(n, exp.Column) and n.table == "t" else n)
        text = stripped.sql()
        ex.validate(text)
        return {"sql": text}
    except ex.ExpressionError:
        return {"dialects": [{"dialect": ex.ANSI, "expression": sql.strip()}]}


def _replace_refs(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_replace_refs(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _replace_refs(v, mapping) for k, v in value.items()}
    return value


def _operation(op: dict, owner: str, rel_names: dict[tuple[str, str], str]) -> dict:
    (kind, spec), = op.items()

    def filt(f):
        values = f.get("values", [f["value"]] if "value" in f else [])
        return {"field": f["field"], "op": f.get("op", "in"), "values": [str(v) for v in values]}

    if kind == "filter":
        return {"filter": filt(spec)}
    name = rel_names.get((owner, spec["relationship"]), spec["relationship"])
    where = [filt(f) for f in spec.get("filters", [])]
    if kind in ("qualify", "exclude"):
        return {"related": {"relationship": name, "exists": kind == "qualify", "where": where}}
    return {"include": {"relationship": name, "where": where}}


def relationship_names(bundles: list[dict[str, dict[str, dict]]]) -> dict[tuple[str, str], str]:
    """Global names for nested v1 relationships. An id used by more than one dataset in any bundle gets the
    owning dataset's name as a prefix, so names stay the same across every version of a catalog."""
    owners: dict[str, set[str]] = {}
    for bundle in bundles:
        for ds_id, ds in bundle.get("dataset", {}).items():
            for r in ds.get("relationships", []):
                owners.setdefault(r["id"], set()).add(ds_id)
    return {(ds_id, rid): (rid if len(dss) == 1 else f"{ds_id}_{rid}") for rid, dss in owners.items() for ds_id in dss}


def upgrade(v1: dict[str, dict[str, dict]], rel_names: dict[tuple[str, str], str] | None = None
            ) -> tuple[dict[str, dict[str, dict]], dict[str, str], list[str]]:
    v1 = copy.deepcopy(v1)
    notes: list[str] = []
    refs: dict[str, str] = {}
    out: dict[str, dict[str, dict]] = {}
    datasets = v1.get("dataset", {})
    domains = v1.get("domain", {})
    default_domain = sorted(domains)[0] if domains else ""

    def put(kind, body):
        out.setdefault(kind, {})[body["name"]] = normalize(kind, body)

    # Relationship names are global in v2; nested ids repeat across datasets.
    nested = [(ds_id, r) for ds_id, ds in sorted(datasets.items()) for r in ds.get("relationships", [])]
    rel_names = {**relationship_names([v1]), **(rel_names or {})}

    conventions: dict[str, list[str]] = {}
    for cid, c in sorted(v1.get("convention", {}).items()):
        conventions.setdefault(c["domain"], []).append(c["text"])
        refs[f"convention:{cid}"] = f"domain:{c['domain']}"
    for did, d in sorted(domains.items()):
        ai = {}
        if conventions.get(did):
            ai["instructions"] = "\n\n".join(conventions[did])
        if d.get("example_questions"):
            ai["examples"] = d["example_questions"]
        body = {"name": did, "label": d["label"], "description": d.get("description", ""),
                "owners": d.get("owners", {}), "identifier_default": d.get("identifier_default")}
        if ai:
            body["ai_context"] = ai
        put("domain", body)

    vocab_domains: dict[str, list[str]] = {}
    for ds in datasets.values():
        for f in ds.get("fields", []):
            if f.get("values"):
                vocab_domains.setdefault(f["values"], [])
                if ds["domain"] not in vocab_domains[f["values"]]:
                    vocab_domains[f["values"]].append(ds["domain"])
    for vid, v in sorted(v1.get("vocabulary", {}).items()):
        owners = vocab_domains.get(vid) or [default_domain]
        if len(owners) > 1:
            notes.append(f"Value mapping {vid} is used by {', '.join(owners)}; it now belongs to {owners[0]}")
        values = []
        for item in v.get("values", []):
            if not item.get("literals"):
                notes.append(f"Value mapping {vid}: label {item['label']!r} has no stored code and was dropped")
            for literal in item.get("literals", []):
                values.append({"value": literal, "label": item["label"], "synonyms": item.get("aliases", [])})
        put("value_mapping", {"name": vid, "domain": owners[0], "label": v["label"],
                              "description": v.get("description", ""), "values": values})
        refs[f"vocabulary:{vid}"] = f"value_mapping:{vid}"

    for ds_id, ds in sorted(datasets.items()):
        src = ds.get("source", {})
        kind = "dataset" if src.get("table") else "base_query"
        fields = []
        for f in ds.get("fields", []):
            if f.get("calculated"):
                expression = sql_expression(f["calculated"]["sql"])
            elif f.get("source"):
                expression = column_expression(f["source"])
            else:
                expression = {"sql": "NULL"}
                notes.append(f"Field {ds_id}.{f['id']} had no source column or calculation")
            field = {"name": f["id"], "label": f["label"], "description": f.get("description", ""),
                     "expression": expression, "value_mapping": f.get("values")}
            if f.get("aliases"):
                field["ai_context"] = {"synonyms": f["aliases"]}
            fields.append(field)
            if kind == "base_query":
                refs[f"dataset:{ds_id}/fields/{f['id']}"] = f"base_query:{ds_id}/fields/{f['id']}"
        body = {"name": ds_id, "domain": ds["domain"], "label": ds["label"], "description": ds.get("description", ""),
                "row_meaning": ds.get("row_meaning", ""), "connection": src.get("connection", "demo"),
                "primary_key": ds.get("identity", []), "fields": fields, "settings": ds.get("settings", {})}
        if kind == "dataset":
            body["source"] = src["table"]
            if ds.get("population"):
                body["filter"] = sql_expression(ds["population"])
        else:
            body["source"] = src.get("sql", "").strip()
            body["dialect"] = "sqlite"
            refs[f"dataset:{ds_id}"] = f"base_query:{ds_id}"
            if ds.get("population"):
                body["source"] = f"SELECT * FROM (\n{body['source']}\n) AS t WHERE {ds['population']}"
        put(kind, body)

    for ds_id, r in nested:
        owner = datasets[ds_id]
        name = rel_names[(ds_id, r["id"])]
        here = [a for a, _ in r["match"]]
        there = [b for _, b in r["match"]]
        if r.get("cardinality") == "one_to_many":
            frm, to, fc, tc, card = r["to"], ds_id, there, here, "many_to_one"
        else:
            frm, to, fc, tc, card = ds_id, r["to"], here, there, r.get("cardinality", "many_to_many")
        if r.get("conditions"):
            notes.append(f"Relationship {name}: technical conditions {r['conditions']} cannot be expressed as an "
                         f"equi-join and were dropped; model the match as a base query")
        if not r["match"]:
            notes.append(f"Relationship {name} had no match pairs and was dropped")
            continue
        put("relationship", {"name": name, "domain": owner["domain"], "label": r["label"],
                             "description": r.get("description", ""), "from": frm, "to": to,
                             "from_columns": fc, "to_columns": tc, "cardinality": card,
                             "join_type": "left_outer" if r.get("keep_unmatched", True) else "inner"})
        refs[f"dataset:{ds_id}/relationships/{r['id']}"] = f"relationship:{name}"

    for eid, e in sorted(v1.get("verified_example", {}).items()):
        expects = dict(e["expects"])
        owner = expects["dataset"]
        expects["operations"] = [_operation(op, owner, rel_names) for op in expects.get("operations", [])]
        put("test", {"name": eid, "domain": e["domain"], "question": e["question"], "expects": expects,
                     "origin": e.get("origin", ""), "note": e.get("note", "")})
        refs[f"verified_example:{eid}"] = f"test:{eid}"

    for kind in ("reference_query", "rule", "concept"):
        for eid, body in sorted(v1.get(kind, {}).items()):
            out.setdefault(kind, {})[eid] = normalize(kind, _replace_refs(body, refs))
    return out, refs, notes


def is_v1(kind: str, body: dict) -> bool:
    """Whether a stored or uploaded body is in the v1 shape."""
    if kind in ("vocabulary", "verified_example", "convention"):
        return True
    if kind in ("domain", "dataset"):
        return "id" in body and "name" not in body
    return False


def replace_refs(value: Any, mapping: dict[str, str]) -> Any:
    """Rewrite every string that is exactly an old reference."""
    return _replace_refs(value, mapping)
