"""Renames: detect a probable rename (delete + add of the same thing) and update every reference.

Names are stable; renaming one is an explicit operation. In files a changed name looks like delete + add, so
the review screen flags it and the reviewer chooses "rename (update references)" or "delete + add".
"""

from __future__ import annotations

import copy
import re

from . import refs
from .model import Model
from .models import TABULAR
RENAMEABLE = (*TABULAR, "value_mapping", "relationship")


def renamed_ref(ref: str, old_ref: str, new_ref: str) -> str:
    """Rewrite a reference and its children, never a similarly prefixed identifier."""
    if ref == old_ref or ref.startswith(old_ref + "/"):
        return new_ref + ref[len(old_ref):]
    return ref


def _rewrite_refs(value, old_ref: str, new_ref: str):
    if isinstance(value, str):
        return renamed_ref(value, old_ref, new_ref)
    if isinstance(value, list):
        return [_rewrite_refs(v, old_ref, new_ref) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite_refs(v, old_ref, new_ref) for k, v in value.items()}
    return value


def destination(ref: str, new_id: str) -> str:
    kind, eid, sub, _ = refs.parse(ref)
    return refs.make(kind, eid, sub, new_id) if sub else refs.make(kind, new_id)


def _sig(kind: str, body: dict) -> str:
    if kind == "field":
        return refs.digest(body.get("expression"))
    if kind == "relationship":
        return refs.digest([body["from"], body["to"], body["from_columns"], body["to_columns"]])
    if kind in TABULAR:
        return refs.digest(body["source"])
    return refs.digest(sorted(str(v["value"]) for v in body["values"]))


def _studio_refs(model: Model, ref: str) -> list[str]:
    from .deps import dependencies
    out = []
    for kind in ("rule", "concept", "reference_query"):
        for body in model.all(kind):
            if any(renamed_ref(d, ref, "\0") != d for d in dependencies(model, kind, body)):
                out.append(f"{kind.replace('_', ' ')} {body.get('label') or body['id']}")
    return out


def references(model: Model, ref: str) -> list[str]:
    """Places in the model that point at `ref` by name (readable descriptions)."""
    kind, eid, sub, sub_id = refs.parse(ref)
    out = []
    if kind in TABULAR and sub == "fields":
        ds = model.dataset(eid)
        if ds:
            if sub_id in ds["primary_key"]:
                out.append(f"primary key of {ds['label']}")
            if any(sub_id in k for k in ds["unique_keys"]):
                out.append(f"unique keys of {ds['label']}")
            if sub_id in ds["settings"]["default_columns"]:
                out.append(f"default columns of {ds['label']}")
        for r in model.all("relationship"):
            if (r["from"] == eid and sub_id in r["from_columns"]) or (r["to"] == eid and sub_id in r["to_columns"]):
                out.append(f"relationship “{r['label']}”")
    elif kind in TABULAR:
        out += [f"relationship “{r['label']}”" for r in model.all("relationship") if eid in (r["from"], r["to"])]
    elif kind == "value_mapping":
        out += [f"field {ds['label']} › {f['label']}" for ds in model.datasets() for f in ds["fields"]
                if f.get("value_mapping") == eid]
    for dom in model.all("domain"):
        field = (dom.get("identifier_default") or {}).get("field", "")
        if kind in TABULAR and (field == f"{eid}.{sub_id}" if sub == "fields" else
                                not sub and field.startswith(eid + ".")):
            out.append(f"identifier default of {dom['label']}")
    for t in model.all("test"):
        expects = t["expects"]
        if (kind in TABULAR and not sub and expects["dataset"] == eid) or any(
                d == ref for d, _ in model.expected_refs(expects)):
            out.append(f"test “{t['question']}”")
    for rq in model.all("reference_query"):
        if kind in TABULAR and any(
                p["field"] == f"{eid}.{sub_id}" if sub == "fields" else not sub and p["field"].startswith(eid + ".")
                for p in rq["parameters"]):
            out.append(f"reference query {rq['id']}")
    out += _studio_refs(model, ref)
    return list(dict.fromkeys(out))


def detect(published: Model, draft: Model) -> list[dict]:
    """Probable renames in a draft: something removed and something equivalent added under another name."""
    found = []

    def pair(kind: str, removed: list[dict], added: list[dict], make_ref, container: str | None = None):
        for old in removed:
            match = next((n for n in added if _sig(kind, n) == _sig(kind, old)), None)
            if match:
                ref = make_ref(old["name"])
                found.append({"kind": kind, "ref": ref, "from": old["name"], "to": match["name"],
                              "label": old.get("label", old["name"]), "container": container,
                              "dangling": references(draft, ref)})

    for kind in TABULAR:
        for ds in published.all(kind):
            new = draft.get(kind, ds["name"])
            if not new:
                continue
            old_ids, new_ids = {x["name"] for x in ds["fields"]}, {x["name"] for x in new["fields"]}
            pair("field", [x for x in ds["fields"] if x["name"] not in new_ids],
                 [x for x in new["fields"] if x["name"] not in old_ids],
                 lambda i, ds=ds, kind=kind: refs.make(kind, ds["name"], "fields", i), ds["label"])
    for kind in RENAMEABLE:
        old_ids, new_ids = set(published.elements[kind]), set(draft.elements[kind])
        pair(kind, [published.get(kind, i) for i in sorted(old_ids - new_ids)],
             [draft.get(kind, i) for i in sorted(new_ids - old_ids)], lambda i, kind=kind: refs.make(kind, i))
    return found


def _rename_in_tests(m: Model, fn) -> None:
    for t in m.all("test"):
        expects = t["expects"]
        for op in expects.get("operations", []):
            (op_kind, spec), = op.items()
            fn(expects, op_kind, spec)


def rewrite(model: Model, ref: str, new_id: str) -> Model:
    """A copy of the model where `ref` is called `new_id` everywhere: the element itself (if it still has the
    old name) and every reference to it."""
    kind, eid, sub, old = refs.parse(ref)
    m = Model(copy.deepcopy(model.elements), model.version)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", new_id):
        raise ValueError("A name is lowercase letters, digits and underscores, starting with a letter")
    if kind not in RENAMEABLE or (sub and kind not in TABULAR):
        raise ValueError("Only datasets, base queries, fields, relationships and value mappings can be renamed")
    new_ref = destination(ref, new_id)
    if refs.body_of(m, ref) is None and refs.body_of(m, new_ref) is None:
        raise ValueError(f"Unknown element {ref}")
    if ref == new_ref:
        return m
    for k in ("rule", "concept", "reference_query"):
        for body_id, body in list(m.elements[k].items()):
            m.put(k, body_id, _rewrite_refs(body, ref, new_ref))

    if sub:
        ds = m.dataset(eid)
        if not ds:
            raise ValueError(f"Unknown dataset {eid}")
        has_old, has_new = any(x["name"] == old for x in ds["fields"]), any(x["name"] == new_id for x in ds["fields"])
        if has_old and has_new:
            raise ValueError(f"{new_id} already exists in {ds['label']}")
        for x in ds["fields"]:
            if x["name"] == old:
                x["name"] = new_id
        swap = lambda names: [new_id if i == old else i for i in names]  # noqa: E731
        ds["primary_key"] = swap(ds["primary_key"])
        ds["unique_keys"] = [swap(k) for k in ds["unique_keys"]]
        ds["settings"]["default_columns"] = swap(ds["settings"]["default_columns"])
        for r in m.all("relationship"):
            if r["from"] == eid:
                r["from_columns"] = swap(r["from_columns"])
            if r["to"] == eid:
                r["to_columns"] = swap(r["to_columns"])
        for dom in m.all("domain"):
            ident = dom.get("identifier_default")
            if ident and ident["field"] == f"{eid}.{old}":
                ident["field"] = f"{eid}.{new_id}"
        for rq in m.all("reference_query"):
            for p in rq["parameters"]:
                if p["field"] == f"{eid}.{old}":
                    p["field"] = f"{eid}.{new_id}"

        def in_test(expects, op_kind, spec):
            if op_kind == "filter":
                if expects["dataset"] == eid and spec["field"] == old:
                    spec["field"] = new_id
                return
            rel = m.relationship(spec["relationship"])
            other = rel and (rel["to"] if rel["from"] == expects["dataset"] else rel["from"])
            for f in spec.get("where", []):
                if other == eid and f["field"] == old:
                    f["field"] = new_id
        _rename_in_tests(m, in_test)
        return m

    body = m.get(kind, eid)
    if body is not None:
        if m.get(kind, new_id) is not None or (kind in TABULAR and m.dataset(new_id)):
            raise ValueError(f"{kind} {new_id} already exists")
        m.put(kind, eid, None)
        m.put(kind, new_id, {**body, "name": new_id})
    if kind == "value_mapping":
        for ds in m.datasets():
            for f in ds["fields"]:
                if f.get("value_mapping") == eid:
                    f["value_mapping"] = new_id
        return m
    if kind == "relationship":
        def in_test(expects, op_kind, spec):
            if op_kind != "filter" and spec["relationship"] == eid:
                spec["relationship"] = new_id
        _rename_in_tests(m, in_test)
        return m
    for r in m.all("relationship"):
        for side in ("from", "to"):
            if r[side] == eid:
                r[side] = new_id
    for dom in m.all("domain"):
        ident = dom.get("identifier_default")
        if ident and ident["field"].startswith(eid + "."):
            ident["field"] = new_id + ident["field"][len(eid):]
    for t in m.all("test"):
        if t["expects"]["dataset"] == eid:
            t["expects"]["dataset"] = new_id
    for rq in m.all("reference_query"):
        for p in rq["parameters"]:
            if p["field"].startswith(eid + "."):
                p["field"] = new_id + p["field"][len(eid):]
    return m


def changed_elements(before: Model, after: Model) -> list[tuple[str, str, dict | None]]:
    out = []
    for kind in before.elements:
        for eid in sorted(set(before.elements[kind]) | set(after.elements[kind])):
            if before.get(kind, eid) != after.get(kind, eid):
                out.append((kind, eid, after.get(kind, eid)))
    return out
