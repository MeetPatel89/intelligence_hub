"""Renames: detect a probable rename (delete + add of the same thing) and update every reference.

Names are stable; renaming one is an explicit operation. In files a changed name looks like delete + add, so
the review screen flags it and the reviewer chooses "rename (update references)" or "delete + add".
"""

from __future__ import annotations

import copy
import re

from . import lookups, refs
from .model import Model
from . import expressions as ex

RENAMEABLE = ("dataset", "value_mapping", "relationship", "metric", "verified_query")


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
        return refs.digest(body.get("expression") or body.get("lookup"))
    if kind == "relationship":
        return refs.digest([body["from"], body["to"], body["from_columns"], body["to_columns"]])
    if kind == "dataset":
        return refs.digest(body["source"])
    if kind == "metric":
        return refs.digest([body.get("dataset"), body["expression"]])
    if kind == "verified_query":
        return refs.digest([body["sql"], body["dialect"]])
    return refs.digest(sorted(str(v["value"]) for v in body["values"]))


def _semantic_refs(model: Model, ref: str) -> list[str]:
    from .deps import dependencies
    out = []
    for kind in ("concept", "metric", "verified_query"):
        for body in model.all(kind):
            if any(renamed_ref(d, ref, "\0") != d for d in dependencies(model, kind, body)):
                out.append(f"{kind.replace('_', ' ')} {body.get('label') or body.get('question') or body['name']}")
    return out


def _rewrite_query(query: dict | None, model: Model, kind: str, eid: str, sub: str | None, old: str | None,
                   new_id: str) -> dict | None:
    """A typed semantic query with one name changed, wherever the query writes it. The names are read once, by
    `deps.query_names`, against the model as it was, and nothing is added to the query."""
    if not query:
        return query
    from .deps import query_names
    q = copy.deepcopy(query)
    if kind == "metric":
        metrics = q.get("metrics") or []
        named = False
        for at, m in enumerate(metrics):
            if isinstance(m, dict) and m.get("metric") == eid:
                m["metric"], named = new_id, True
            elif m == eid:
                metrics[at], named = new_id, True
        for order in (q.get("order_by") or []) if named else []:  # a metric's column is ordered by its name
            if order.get("by") == eid:
                order["by"] = new_id
        return q
    names = list(query_names(model, q))
    if kind == "relationship":
        for step in (q.get("related") or []) + (q.get("include") or []):
            if step["relationship"] == eid:
                step["relationship"] = new_id
        for name in names:
            if name.qualifies == "relationship" and name.qualifier == eid:
                name.write(new_id, name.field)
        return q
    if kind != "dataset":
        return q
    if not sub:
        if q.get("dataset") == eid:
            q["dataset"] = new_id
        for name in names:
            if name.qualifies == "dataset" and name.qualifier == eid:
                name.write(new_id, name.field)
        return q
    for name in names:
        if name.dataset == eid and name.field == old:
            name.write(name.qualifier, new_id)
    return q


def _rewrite_metric(metric: dict, model: Model, eid: str, sub: str | None, old: str | None, new_id: str) -> dict:
    from .compiler import PlanError, metric_home
    m = copy.deepcopy(metric)
    try:
        home = metric_home(model, metric)
    except PlanError:
        return m
    if not sub:
        if m.get("dataset") == eid:
            m["dataset"] = new_id
        if m["expression"].get("sql"):
            node = ex.parse(m["expression"]["sql"])
            for qualifier, name in ex.columns(node):
                if qualifier == eid:
                    m["expression"]["sql"] = ex.rename_reference(m["expression"]["sql"], (eid, name), (new_id, name))
        return m
    if home != eid or not m["expression"].get("sql"):
        return m
    text = m["expression"]["sql"]
    text = ex.rename_reference(text, (eid, old), (eid, new_id))
    if m.get("dataset") == eid:
        text = ex.rename_reference(text, (None, old), (None, new_id))
    m["expression"]["sql"] = text
    return m


def references(model: Model, ref: str) -> list[str]:
    """Places in the model that point at `ref` by name (readable descriptions)."""
    kind, eid, sub, sub_id = refs.parse(ref)
    out = []
    if kind == "dataset" and sub == "fields":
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
        out += [f"lookup field {d['label']} › {f['label']}" for d, f in _lookup_fields(model)
                if f["lookup"]["field"] == sub_id and lookups.end(model, d["name"], f["lookup"]) == eid]
    elif kind == "relationship":
        out += [f"lookup field {d['label']} › {f['label']}" for d, f in _lookup_fields(model) if eid in f["lookup"]["via"]]
    elif kind == "dataset":
        out += [f"relationship “{r['label']}”" for r in model.all("relationship") if eid in (r["from"], r["to"])]
    elif kind == "value_mapping":
        out += [f"field {ds['label']} › {f['label']}" for ds in model.datasets() for f in ds["fields"]
                if f.get("value_mapping") == eid]
    for dom in model.all("domain"):
        field = (dom.get("identifier_default") or {}).get("field", "")
        if kind == "dataset" and (field == f"{eid}.{sub_id}" if sub == "fields" else
                                not sub and field.startswith(eid + ".")):
            out.append(f"identifier default of {dom['label']}")
    for t in model.all("test"):
        expects = t["expects"]
        if (kind == "dataset" and not sub and expects["dataset"] == eid) or any(
                d == ref for d, _ in model.expected_refs(expects)):
            out.append(f"test “{t['question']}”")
    out += _semantic_refs(model, ref)
    return list(dict.fromkeys(out))


def _lookup_fields(model: Model) -> list[tuple[dict, dict]]:
    return [(d, f) for d in model.datasets() for f in d["fields"] if lookups.is_lookup(f)]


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

    for ds in published.all("dataset"):
        new = draft.get("dataset", ds["name"])
        if not new:
            continue
        old_ids, new_ids = {x["name"] for x in ds["fields"]}, {x["name"] for x in new["fields"]}
        pair("field", [x for x in ds["fields"] if x["name"] not in new_ids],
             [x for x in new["fields"] if x["name"] not in old_ids],
             lambda i, ds=ds: refs.make("dataset", ds["name"], "fields", i), ds["label"])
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
    if kind not in RENAMEABLE or (sub and kind != "dataset"):
        raise ValueError("Only datasets, fields, relationships, metrics, verified queries and value mappings can be renamed")
    new_ref = destination(ref, new_id)
    if refs.body_of(m, ref) is None and refs.body_of(m, new_ref) is None:
        raise ValueError(f"Unknown element {ref}")
    if ref == new_ref:
        return m
    for body_id, body in list(m.elements["concept"].items()):
        m.put("concept", body_id, _rewrite_refs(body, ref, new_ref))
    if kind == "dataset":
        for body_id, body in list(m.elements["metric"].items()):
            m.put("metric", body_id, _rewrite_metric(body, model, eid, sub, old, new_id))
    for body_id, body in list(m.elements["verified_query"].items()):
        body = {**body, "semantic_query": _rewrite_query(body.get("semantic_query"), model, kind, eid, sub, old, new_id)}
        for p in body["parameters"]:
            if kind == "dataset" and p.get("field"):
                ds, _, fid = p["field"].partition(".")
                if ds == eid and (not sub or fid == old):
                    p["field"] = f"{new_id if not sub else eid}.{new_id if sub else fid}"
        m.put("verified_query", body_id, body)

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
        for d, f in _lookup_fields(m):  # the lookups that read this field
            if f["lookup"]["field"] == old and lookups.end(m, d["name"], f["lookup"]) == eid:
                f["lookup"]["field"] = new_id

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
        if m.get(kind, new_id) is not None :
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
        for _, f in _lookup_fields(m):  # the lookups that follow it
            f["lookup"]["via"] = [new_id if name == eid else name for name in f["lookup"]["via"]]
        return m
    if kind in ("metric", "verified_query"):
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
    return m


def changed_elements(before: Model, after: Model) -> list[tuple[str, str, dict | None]]:
    out = []
    for kind in before.elements:
        for eid in sorted(set(before.elements[kind]) | set(after.elements[kind])):
            if before.get(kind, eid) != after.get(kind, eid):
                out.append((kind, eid, after.get(kind, eid)))
    return out
