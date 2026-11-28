"""Element references ("dataset:licenses/fields/status"), certification aspects, and dependency fingerprints.

Certification is tracked per reference and aspect. Each certification stores a fingerprint of what the
certified thing depends on; when a dependency changes later, the certification is shown as Stale.
"""

from __future__ import annotations

import hashlib
import json

from .diff import ORDER
from .model import Model
from .studio.contracts import dependencies

ALL = ("meaning", "contract", "implementation")
SUB_KINDS = {"fields": "field", "relationships": "relationship"}

FIELD_MEANING = {"label", "description", "aliases", "values"}
REL_MEANING = {"label", "description"}
REL_CONTRACT = {"uses", "cardinality", "keep_unmatched"}
DS_MEANING = {"label", "description", "row_meaning", "settings", "domain"}
DS_CONTRACT = {"identity", "population"}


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
    return next((x for x in body.get(sub, []) if x["id"] == sub_id), None)


def aspects(ref: str) -> tuple[str, ...]:
    kind, _, sub, _ = parse(ref)
    if kind != "dataset":
        return ("meaning",)
    if sub == "fields":
        return ("meaning", "implementation")
    return ALL


def all_refs(model: Model) -> list[str]:
    out = []
    for kind, items in model.elements.items():
        for eid, body in items.items():
            out.append(make(kind, eid))
            if kind == "dataset":
                out += [make(kind, eid, "fields", f["id"]) for f in body["fields"]]
                out += [make(kind, eid, "relationships", r["id"]) for r in body["relationships"]]
    return out


def change_targets(kind: str, element_id: str, path: list) -> tuple[str, tuple[str, ...], bool]:
    """Which certification a change invalidates: (ref, aspects, cascade to sub-elements)."""
    if not path:
        return make(kind, element_id), ALL, True
    if kind != "dataset":
        return make(kind, element_id), ("meaning",), False
    head = path[0]
    if head in SUB_KINDS:
        if len(path) < 2 or path[1] == ORDER:
            return make(kind, element_id), (), False
        ref = make(kind, element_id, head, path[1]["id"])
        if len(path) == 2:
            return ref, ALL, False
        attr = path[2]
        if head == "fields":
            return ref, (("meaning",) if attr in FIELD_MEANING else ("implementation",)), False
        if attr in REL_MEANING:
            return ref, ("meaning",), False
        if attr in REL_CONTRACT:
            return ref, ("contract",), False
        return ref, ("implementation",), False
    ref = make(kind, element_id)
    if head in DS_MEANING:
        return ref, ("meaning",), False
    if head in DS_CONTRACT:
        return ref, ("contract",), False
    return ref, ("implementation",), False


def digest(value) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _impl(field: dict | None) -> dict | None:
    return {"source": field.get("source"), "calculated": field.get("calculated")} if field else None


def deps(model: Model, ref: str, aspect: str) -> dict[str, str]:
    """What a certified aspect relies on outside itself: {readable dependency name: fingerprint}."""
    kind, eid, sub, sub_id = parse(ref)
    body = body_of(model, ref)
    out: dict[str, object] = {}
    if body is None:
        return {}
    if kind == "dataset":
        ds = model.dataset(eid)
        if sub == "fields":
            if aspect == "meaning" and body.get("values"):
                vocab = model.vocab(body["values"])
                out[f"Value set “{vocab['label'] if vocab else body['values']}”"] = vocab
            if aspect == "implementation":
                out[f"Source of {ds['label']}"] = ds["source"]
        elif sub == "relationships":
            target = model.dataset(body["to"])
            tlabel = target["label"] if target else body["to"]
            if aspect == "meaning":
                out[f"Row meaning of {tlabel}"] = target and target["row_meaning"]
            elif aspect == "contract":
                out[f"Identity of {ds['label']}"] = ds["identity"]
                out[f"Identity of {tlabel}"] = target and target["identity"]
            else:
                for a, b in body["match"]:
                    fa, fb = model.field(eid, a), model.field(body["to"], b)
                    out[f"Field {ds['label']} › {fa['label'] if fa else a}"] = _impl(fa)
                    out[f"Field {tlabel} › {fb['label'] if fb else b}"] = _impl(fb)
                out[f"Source of {tlabel}"] = target and [target["source"], target.get("population")]
        elif aspect == "contract":
            for i in body["identity"]:
                f = model.field(eid, i)
                out[f"Field {body['label']} › {f['label'] if f else i}"] = _impl(f)
    elif kind in ("rule", "concept", "reference_query"):
        for dep in dependencies(kind, body):
            out[dep] = body_of(model, dep)
    elif kind == "verified_example":
        ds = model.dataset(body["expects"]["dataset"])
        if ds:
            out[f"Identity and row meaning of {ds['label']}"] = [ds["identity"], ds["row_meaning"]]
            for owner, part, spec, key in model.expected_refs(body["expects"]):
                if part == "relationships" and (rel := model.relationship(owner, spec[key])):
                    out[f"Relationship “{rel['label']}”"] = {k: rel[k] for k in (
                        "to", "match", "conditions", "uses", "cardinality", "keep_unmatched")}
                elif part == "fields" and "values" in spec and (field := model.field(owner, spec[key])):
                    out[f"Filter on {owner}.{field['id']}"] = [_impl(field), model.vocab(field.get("values"))]
    return {k: digest(v) for k, v in out.items()}


def stale_reasons(recorded: dict | None, current: dict) -> list[str]:
    recorded = recorded or {}
    return sorted(k for k in set(recorded) | set(current) if recorded.get(k) != current.get(k))
