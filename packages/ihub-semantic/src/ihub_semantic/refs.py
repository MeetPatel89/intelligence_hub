"""Element references ("dataset:licenses/fields/status"), certification aspects, and dependency fingerprints.

Certification is tracked per reference and aspect. Each certification stores a fingerprint of what the
certified thing depends on; when a dependency changes later, the certification is shown as Stale.
"""

from __future__ import annotations

import hashlib
import json

from .diff import ORDER, item_key
from .model import Model

ALL = ("meaning", "contract", "implementation")
SUB_KINDS = {"fields": "field"}

FIELD_MEANING = {"label", "description", "ai_context", "value_mapping", "datatype", "dimension"}
REL_MEANING = {"label", "description", "ai_context", "domain"}
REL_CONTRACT = {"cardinality", "join_type"}
DS_MEANING = {"label", "description", "row_meaning", "settings", "domain", "ai_context"}
DS_CONTRACT = {"primary_key", "unique_keys", "filter"}
MEANING = {"label", "description", "ai_context", "domain", "question", "questions", "scope", "tags", "owner",
           "use_as_onboarding_question", "category"}
TWO_ASPECTS = ("metric", "verified_query")


def parse(ref: str) -> tuple[str, str, str | None, str | None]:
    """'dataset:licenses/fields/status' -> ('dataset', 'licenses', 'fields', 'status')."""
    kind, _, rest = ref.partition(":")
    parts = rest.split("/")
    if len(parts) >= 3 and parts[1] in SUB_KINDS:
        return kind, parts[0], parts[1], parts[2]
    return kind, parts[0], None, None


def make(kind: str, element_id: str, sub: str | None = None, sub_id: str | None = None) -> str:
    return f"{kind}:{element_id}" + (f"/{sub}/{sub_id}" if sub else "")


def body_of(model: Model, ref: str) -> dict | None:
    kind, eid, sub, sub_id = parse(ref)
    body = model.get(kind, eid)
    if body is None or not sub:
        return body
    return next((x for x in body.get(sub, []) if str(item_key(x)) == sub_id), None)


def aspects(ref: str) -> tuple[str, ...]:
    kind, _, sub, _ = parse(ref)
    if kind == "relationship":
        return ALL
    if kind in TWO_ASPECTS:
        return ("meaning", "implementation")
    if kind != "dataset":
        return ("meaning",)
    if sub == "fields":
        return ("meaning", "implementation")
    return ALL


def element_refs(kind: str, eid: str, body: dict) -> list[str]:
    """An element's reference, then those of what is nested in it (a dataset's fields)."""
    nested = [make(kind, eid, "fields", f["name"]) for f in body["fields"]] if kind == "dataset" else []
    return [make(kind, eid), *nested]


def all_refs(model: Model) -> list[str]:
    return [ref for kind, items in model.elements.items() for eid, body in items.items()
            for ref in element_refs(kind, eid, body)]


def change_targets(kind: str, element_id: str, path: list) -> tuple[str, tuple[str, ...], bool]:
    """Which certification a change invalidates: (ref, aspects, cascade to sub-elements)."""
    if not path:
        return make(kind, element_id), ALL, True
    head = path[0]
    ref = make(kind, element_id)
    if kind == "relationship":
        if head in REL_MEANING:
            return ref, ("meaning",), False
        if head in REL_CONTRACT:
            return ref, ("contract",), False
        return ref, ("implementation",), False
    if kind in TWO_ASPECTS:
        return ref, (("meaning",) if head in MEANING else ("implementation",)), False
    if kind != "dataset":
        return ref, ("meaning",), False
    if head in SUB_KINDS:
        if len(path) < 2 or path[1] == ORDER:
            return ref, (), False
        sub_ref = make(kind, element_id, head, path[1]["id"])
        if len(path) == 2:
            return sub_ref, ALL, False
        return sub_ref, (("meaning",) if path[2] in FIELD_MEANING else ("implementation",)), False
    if head in DS_MEANING:
        return ref, ("meaning",), False
    if head in DS_CONTRACT:
        return ref, ("contract",), False
    return ref, ("implementation",), False


def digest(value) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _impl(field: dict | None) -> dict | None:
    if not field:
        return None
    return field.get("expression") or ({"lookup": field["lookup"]} if field.get("lookup") else None)


def _source(ds: dict | None):
    # The third slot held a base query's dialect. It stays None so existing source fingerprints, and the
    # certifications that rely on them, keep their values.
    return ds and [ds.get("connection"), ds["source"], None, ds.get("filter")]


def deps(model: Model, ref: str, aspect: str, *, recorded: dict | None = None) -> dict[str, str]:
    """What a certified aspect relies on outside itself: {readable dependency name: fingerprint}.

    `recorded` is what a certification kept of these when it was given. One given before every field a verified
    query's typed query writes was a dependency (`deps.dependencies`) lists fewer of them, and is read against
    those: what it relied on then still decides whether it is stale, and it is not stale for being older."""
    from .deps import dependencies

    kind, eid, sub, sub_id = parse(ref)
    body = body_of(model, ref)
    out: dict[str, object] = {}
    if body is None:
        return {}
    if kind == "dataset":
        ds = model.dataset(eid)
        if sub == "fields":
            if aspect == "meaning" and body.get("value_mapping"):
                mapping = model.value_mapping(body["value_mapping"])
                out[f"Value mapping “{mapping['label'] if mapping else body['value_mapping']}”"] = mapping
            if aspect == "implementation":
                out[f"Source of {ds['label']}"] = _source(ds)
                if body.get("lookup"):  # what its value is read through
                    from . import lookups
                    for name in body["lookup"]["via"]:
                        rel = model.relationship(name)
                        out[f"Relationship “{rel['label'] if rel else name}”"] = rel and {
                            k: v for k, v in rel.items() if k not in REL_MEANING and k != "join_type"}
                    reached = lookups.end(model, eid, body["lookup"])
                    read = model.field(reached, body["lookup"]["field"]) if reached else None
                    parent = model.dataset(reached) if reached else None
                    out[f"Field {parent['label'] if parent else '?'} › {read['label'] if read else body['lookup']['field']}"] = _impl(read)
        elif aspect == "contract":
            for i in body["primary_key"]:
                f = model.field(eid, i)
                out[f"Field {body['label']} › {f['label'] if f else i}"] = _impl(f)
    elif kind == "relationship":
        sides = [(name, model.dataset(name)) for name in (body["from"], body["to"])]
        if aspect == "meaning":
            for name, ds in sides:
                out[f"Row meaning of {ds['label'] if ds else name}"] = ds and ds["row_meaning"]
        elif aspect == "contract":
            for name, ds in sides:
                out[f"Primary key of {ds['label'] if ds else name}"] = ds and ds["primary_key"]
        else:
            for (name, ds), cols in zip(sides, (body["from_columns"], body["to_columns"])):
                label = ds["label"] if ds else name
                for c in cols:
                    f = model.field(name, c)
                    out[f"Field {label} › {f['label'] if f else c}"] = _impl(f)
                out[f"Source of {label}"] = _source(ds)
    elif kind in ("concept", "metric", "verified_query"):
        if kind == "concept" or aspect == "implementation":
            named = dependencies(model, kind, body)
            if recorded is not None and any(dep not in recorded for dep in named):
                before = set(dependencies(model, kind, body, earlier=True))
                named = [dep for dep in named if dep in before or dep in recorded]
            for dep in named:
                if not dep.startswith("domain:"):
                    out[dep] = body_of(model, dep)
    elif kind == "test":
        ds = model.dataset(body["expects"]["dataset"])
        if ds:
            out[f"Primary key and row meaning of {ds['label']}"] = [ds["primary_key"], ds["row_meaning"]]
            for dep, spec in model.expected_refs(body["expects"]):
                target = body_of(model, dep)
                if dep.startswith("relationship:") and target:
                    out[f"Relationship “{target['label']}”"] = {k: v for k, v in target.items()
                                                                if k not in REL_MEANING}
                elif target and spec.get("values"):
                    owner = parse(dep)[1]
                    out[f"Filter on {owner}.{target['name']}"] = [_impl(target),
                                                                   model.value_mapping(target.get("value_mapping"))]
    return {k: digest(v) for k, v in out.items()}


def stale_reasons(recorded: dict | None, current: dict) -> list[str]:
    recorded = recorded or {}
    return sorted(k for k in set(recorded) | set(current) if recorded.get(k) != current.get(k))
