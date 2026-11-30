"""Direct references from one semantic object to others.

One walker serves draft staging, validation, certification fingerprints and assistant context, so every
part of the product agrees on what an object depends on.
"""

from __future__ import annotations

from .model import Model
from .studio.contracts import dependencies as contract_dependencies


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
    elif kind in ("rule", "concept", "reference_query"):
        out += contract_dependencies(kind, body)
        if kind == "reference_query":
            if body.get("implements"):
                out.append(body["implements"])
            for p in body.get("parameters", []):
                ds, _, field = p["field"].partition(".")
                out.append(model.field_ref(ds, field))
    return list(dict.fromkeys(out))
