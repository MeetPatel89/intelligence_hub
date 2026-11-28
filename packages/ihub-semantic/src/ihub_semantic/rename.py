"""ID renames: detect a probable rename (delete + add of the same thing) and update every reference.

IDs are stable; renaming one is an explicit operation. In files a changed ID looks like delete + add, so
the review screen flags it and the reviewer chooses "rename (update references)" or "delete + add".
"""

from __future__ import annotations

import copy
import re

from . import refs
from .model import Model


def renamed_ref(ref: str, old_ref: str, new_ref: str) -> str:
    """Rewrite a reference and its children, never a similarly prefixed identifier."""
    if ref == old_ref or ref.startswith(old_ref + "/"):
        return new_ref + ref[len(old_ref):]
    return ref


def destination(ref: str, new_id: str) -> str:
    kind, eid, sub, _ = refs.parse(ref)
    return refs.make(kind, eid, sub, new_id) if sub else refs.make(kind, new_id)


def _sig(kind: str, body: dict) -> str:
    if kind == "field":
        return refs.digest([body.get("source"), body.get("calculated")])
    if kind == "relationship":
        return refs.digest([body["to"], sorted(map(tuple, body["match"]))])
    if kind == "dataset":
        return refs.digest(body["source"])
    return refs.digest(sorted(tuple(v["literals"]) for v in body["values"]))


def references(model: Model, ref: str) -> list[str]:
    """Places in the model that point at `ref` by id (readable descriptions)."""
    kind, eid, sub, sub_id = refs.parse(ref)
    out = []
    for ds in model.all("dataset"):
        here = ds["id"] == eid
        if kind == "dataset" and sub == "fields":
            if here and sub_id in ds["identity"]:
                out.append(f"identity of {ds['label']}")
            if here and sub_id in ds["settings"]["default_columns"]:
                out.append(f"default columns of {ds['label']}")
            for r in ds["relationships"]:
                if (here and any(a == sub_id for a, _ in r["match"])) or \
                        (r["to"] == eid and any(b == sub_id for _, b in r["match"])):
                    out.append(f"relationship “{r['label']}” on {ds['label']}")
        elif kind == "dataset" and not sub:
            out += [f"relationship “{r['label']}” on {ds['label']}" for r in ds["relationships"] if r["to"] == eid]
        elif kind == "vocabulary":
            out += [f"field {ds['label']} › {f['label']}" for f in ds["fields"] if f.get("values") == eid]
    for dom in model.all("domain"):
        field = (dom.get("identifier_default") or {}).get("field", "")
        if kind == "dataset" and (field == f"{eid}.{sub_id}" if sub == "fields" else
                                  not sub and field.startswith(eid + ".")):
            out.append(f"identifier default of {dom['label']}")
    for ex in model.all("verified_example"):
        if kind != "dataset":
            continue
        expects = ex["expects"]
        if (not sub and expects["dataset"] == eid) or any(
            (owner, part, spec[key]) == (eid, sub, sub_id)
            for owner, part, spec, key in model.expected_refs(expects)
        ):
            out.append(f"verified example “{ex['question']}”")
    for rq in model.all("reference_query"):
        if kind == "dataset" and any(
                p["field"] == f"{eid}.{sub_id}" if sub == "fields" else not sub and p["field"].startswith(eid + ".")
                for p in rq["parameters"]):
            out.append(f"reference query {rq['id']}")
        if kind == "dataset" and not sub and rq.get("implements") == f"dataset:{eid}":
            out.append(f"reference query {rq['id']}")
    return list(dict.fromkeys(out))


def detect(published: Model, draft: Model) -> list[dict]:
    """Probable renames in a draft: something removed and something equivalent added under another id."""
    found = []

    def pair(kind: str, removed: list[dict], added: list[dict], make_ref, container: str | None = None):
        for old in removed:
            match = next((n for n in added if _sig(kind, n) == _sig(kind, old)), None)
            if match:
                ref = make_ref(old["id"])
                found.append({"kind": kind, "ref": ref, "from": old["id"], "to": match["id"],
                              "label": old.get("label", old["id"]), "container": container,
                              "dangling": references(draft, ref)})

    for ds in published.all("dataset"):
        new = draft.dataset(ds["id"])
        if not new:
            continue
        for sub, kind in (("fields", "field"), ("relationships", "relationship")):
            old_ids, new_ids = {x["id"] for x in ds[sub]}, {x["id"] for x in new[sub]}
            pair(kind, [x for x in ds[sub] if x["id"] not in new_ids], [x for x in new[sub] if x["id"] not in old_ids],
                 lambda i, sub=sub, ds=ds: refs.make("dataset", ds["id"], sub, i), ds["label"])
    for kind in ("dataset", "vocabulary"):
        old_ids, new_ids = set(published.elements[kind]), set(draft.elements[kind])
        pair(kind, [published.get(kind, i) for i in old_ids - new_ids],
             [draft.get(kind, i) for i in new_ids - old_ids], lambda i, kind=kind: refs.make(kind, i))
    return found


def rewrite(model: Model, ref: str, new_id: str) -> Model:
    """A copy of the model where `ref` is called `new_id` everywhere: the element itself (if it still has the
    old id) and every reference to it."""
    kind, eid, sub, old = refs.parse(ref)
    m = Model(copy.deepcopy(model.elements), model.version)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", new_id):
        raise ValueError("An id is lowercase letters, digits and underscores, starting with a letter")
    if kind not in ("dataset", "vocabulary") or (sub and kind != "dataset"):
        raise ValueError("Only datasets, value sets, fields and relationships can be renamed")
    new_ref = destination(ref, new_id)
    if refs.body_of(m, ref) is None and refs.body_of(m, new_ref) is None:
        raise ValueError(f"Unknown element {ref}")
    if ref == new_ref:
        return m
    for rq in m.all("reference_query"):
        if rq.get("implements"):
            rq["implements"] = renamed_ref(rq["implements"], ref, new_ref)
    if kind == "dataset" and sub:
        ds = m.dataset(eid)
        if not ds:
            raise ValueError(f"Unknown dataset {eid}")
        items = ds[sub]
        has_old, has_new = any(x["id"] == old for x in items), any(x["id"] == new_id for x in items)
        if has_old and has_new:
            raise ValueError(f"{new_id} already exists in {ds['label']}")
        for x in items:
            if x["id"] == old:
                x["id"] = new_id
        if sub == "fields":
            ds["identity"] = [new_id if i == old else i for i in ds["identity"]]
            ds["settings"]["default_columns"] = [new_id if i == old else i for i in ds["settings"]["default_columns"]]
            for other in m.all("dataset"):
                for r in other["relationships"]:
                    r["match"] = [[new_id if other["id"] == eid and a == old else a,
                                   new_id if r["to"] == eid and b == old else b] for a, b in r["match"]]
                    side = [s for s, on in (("b", other["id"] == eid), ("r", r["to"] == eid)) if on]
                    for s in side:
                        r["conditions"] = [re.sub(rf"\b{s}\.{re.escape(old)}\b", f"{s}.{new_id}", c)
                                           for c in r["conditions"]]
            for dom in m.all("domain"):
                ident = dom.get("identifier_default")
                if ident and ident["field"] == f"{eid}.{old}":
                    ident["field"] = f"{eid}.{new_id}"
            for rq in m.all("reference_query"):
                for p in rq["parameters"]:
                    if p["field"] == f"{eid}.{old}":
                        p["field"] = f"{eid}.{new_id}"
        for ex in m.all("verified_example"):
            for owner, part, spec, key in m.expected_refs(ex["expects"]):
                if (owner, part, spec[key]) == (eid, sub, old):
                    spec[key] = new_id
        return m
    if kind not in ("dataset", "vocabulary"):
        raise ValueError("Only datasets, value sets, fields and relationships can be renamed")
    old = eid
    body = m.get(kind, old)
    if body is not None:
        if m.get(kind, new_id) is not None:
            raise ValueError(f"{kind} {new_id} already exists")
        m.put(kind, old, None)
        m.put(kind, new_id, {**body, "id": new_id})
    if kind == "vocabulary":
        for ds in m.all("dataset"):
            for f in ds["fields"]:
                if f.get("values") == old:
                    f["values"] = new_id
        return m
    for ds in m.all("dataset"):
        for r in ds["relationships"]:
            if r["to"] == old:
                r["to"] = new_id
    for dom in m.all("domain"):
        ident = dom.get("identifier_default")
        if ident and ident["field"].startswith(old + "."):
            ident["field"] = new_id + ident["field"][len(old):]
    for ex in m.all("verified_example"):
        if ex["expects"]["dataset"] == old:
            ex["expects"]["dataset"] = new_id
    for rq in m.all("reference_query"):
        for p in rq["parameters"]:
            if p["field"].startswith(old + "."):
                p["field"] = new_id + p["field"][len(old):]
        if rq.get("implements") == f"dataset:{old}":
            rq["implements"] = f"dataset:{new_id}"
    return m


def changed_elements(before: Model, after: Model) -> list[tuple[str, str, dict | None]]:
    out = []
    for kind in before.elements:
        for eid in sorted(set(before.elements[kind]) | set(after.elements[kind])):
            if before.get(kind, eid) != after.get(kind, eid):
                out.append((kind, eid, after.get(kind, eid)))
    return out
