"""Direct references from one semantic object to others.

One walker serves draft staging, validation, certification fingerprints and assistant context, so every
part of the product agrees on what an object depends on.
"""

from __future__ import annotations

from .model import Model


def dependencies(model: Model, kind: str, body: dict) -> list[str]:
    """References (kind:name or kind:name/fields/field) that `body` uses, in a stable order."""
    out: list[str] = []
    if body.get("domain"):
        out.append(f"domain:{body['domain']}")
    if kind == "domain" and (ident := body.get("identifier_default")):
        ds, _, field = ident["field"].partition(".")
        out += [model.ref(ds), model.field_ref(ds, field)]
    elif kind in ("dataset", "base_query"):
        out += [f"value_mapping:{f['value_mapping']}" for f in body.get("fields", []) if f.get("value_mapping")]
    elif kind == "relationship":
        out += [model.ref(body["from"]), model.ref(body["to"])]
        out += [model.field_ref(body["from"], f) for f in body["from_columns"]]
        out += [model.field_ref(body["to"], f) for f in body["to_columns"]]
    elif kind == "test":
        out.append(model.ref(body["expects"]["dataset"]))
        out += [ref for ref, _ in model.expected_refs(body["expects"])]
    elif kind == "concept":
        out += body["bindings"]
    elif kind == "metric":
        out += _metric_refs(model, body)
    elif kind == "verified_query":
        for table in body.get("source_assets", []):
            ds = model.dataset_for_table(table, body["domain"])
            if ds:
                out.append(f"dataset:{ds['name']}")
        if body.get("semantic_query"):
            out += query_refs(model, body["semantic_query"])
        for p in body.get("parameters", []):
            if p.get("field"):
                ds, _, field = p["field"].partition(".")
                out.append(model.field_ref(ds, field))
    return list(dict.fromkeys(out))


def dependents(model: Model, ref: str) -> list[str]:
    """Objects (kind:name) that use `ref` or one of its fields: the inverse of `dependencies`."""
    out = []
    for kind, items in model.elements.items():
        for eid, body in items.items():
            if f"{kind}:{eid}" != ref and any(d == ref or d.startswith(ref + "/")
                                              for d in dependencies(model, kind, body)):
                out.append(f"{kind}:{eid}")
    return out


def _metric_refs(model: Model, body: dict) -> list[str]:
    from . import expressions as ex
    from .compiler import PlanError, metric_home
    try:
        home = metric_home(model, body)
    except PlanError:
        return []
    out = [model.ref(home)]
    if body["expression"].get("sql"):
        try:
            for qualifier, name in ex.columns(ex.parse(body["expression"]["sql"])):
                out.append(model.field_ref(qualifier or home, name))
        except ex.ExpressionError:
            pass
    return out


def query_refs(model: Model, query: dict) -> list[str]:
    """Catalog objects a typed semantic query names."""
    out: list[str] = []
    kind = query.get("type") or ("metric" if "metrics" in query else "verified" if "query" in query else "rows")
    if kind == "verified":
        return [f"verified_query:{query['query']}"]
    if kind == "metric":
        for m in query.get("metrics", []):
            name = m if isinstance(m, str) else m["metric"]
            out.append(f"metric:{name}")
            metric = model.get("metric", name)
            if metric:
                out += _metric_refs(model, metric)
        home = None
        for ref in out:
            if ref.startswith(("dataset:", "base_query:")) and "/" not in ref:
                home = ref.split(":", 1)[1]
                break
    else:
        home = query["dataset"]
        out.append(model.ref(home))
        out += [model.field_ref(home, c) for c in query.get("columns", [])]
    for f in query.get("filters", []):
        if home:
            out.append(model.field_ref(home, f["field"]))
    for step in query.get("related", []) + query.get("include", []):
        out.append(f"relationship:{step['relationship']}")
    for d in query.get("dimensions", []):
        field = d if isinstance(d, str) else d["field"]
        owner, _, name = field.rpartition(".")
        if owner or home:
            out.append(model.field_ref(owner or home, name))
    return list(dict.fromkeys(out))
