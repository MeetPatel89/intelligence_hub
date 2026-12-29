"""Content-addressed artifacts and exact approvals for a dependency closure.

An approval covers what a verified query computes, not how it is introduced. The query's label,
description and AI context, and the AI context of the datasets and fields it reads, are left out of the
signature, so improving guidance for people and agents keeps the approval. Its SQL, wordings, scope,
parameters and every dependency's definition stay inside."""
import sqlalchemy as sa

from .. import refs
from ..db import catalog_conn
from ..storage.tables import studio_releases as releases
from .analysis import fingerprint

# Values a verified query's guidance takes in the signature; they match the model defaults.
UNSIGNED = {"label": "", "description": "", "ai_context": None}


def schema_signature(metadata):
    return fingerprint(sorted(({k: v for k, v in t.items() if k != "row_count"} for t in metadata), key=lambda t: t["name"]))


def signed_body(kind, doc, *, root=False):
    """The part of a body an approval covers."""
    if root:
        return {**doc, **UNSIGNED}
    if kind != "dataset":
        return doc
    # A dataset body, or one of its fields reached by a dataset:x/fields/y reference.
    signed = {k: v for k, v in doc.items() if k != "ai_context"}
    if "fields" in signed:
        signed["fields"] = [{k: v for k, v in f.items() if k != "ai_context"} for f in signed["fields"]]
    return signed


def signature(model, query, *, legacy=False, earlier=False):
    """Fingerprint of a verified query and everything it depends on, as published together.

    `legacy` reproduces the signature before guidance was left out, and `earlier` the one before every field a
    typed query writes was a dependency (`deps.dependencies`), to accept receipts written then."""
    from ..deps import dependencies

    root = "verified_query:" + query["name"]
    seen = {}

    def visit(ref):
        if ref in seen:
            return
        doc = refs.body_of(model, ref)
        if not doc:
            raise ValueError(f"Missing dependency {ref}")
        kind, eid, section, _ = refs.parse(ref)
        seen[ref] = doc if legacy else signed_body(kind, doc, root=ref == root)
        if section:
            visit(f"{kind}:{eid}")
        for dep in dependencies(model, kind, doc, earlier=earlier):
            if not dep.startswith("domain:"):
                visit(dep)
    visit(root)
    return fingerprint(seen)


def receipt(model, query, version=None):
    """The newest release receipt that still covers this query, up to `version` (the model's by default;
    a draft passes the published version it builds on).

    A receipt signed before guidance was left out, or before a step's filters, a count's groups and an order
    were dependencies, is accepted once and re-signed: the fields those name belong to datasets the receipt
    already covered whole, so what was approved is what runs."""
    bound = model.version if version is None else version
    if bound is None:
        return None
    current = signature(model, query)
    with catalog_conn() as c:
        def newest(signed):
            return c.one(sa.select(releases).where(releases.c.query_id == query["name"], releases.c.signature == signed,
                                                   releases.c.version <= bound)
                         .order_by(releases.c.version.desc()).limit(1))

        row = newest(current)
        if row:
            return row
        for before in ({"earlier": True}, {"legacy": True, "earlier": True}):
            try:
                row = newest(signature(model, query, **before))
            except ValueError:  # a dependency the earlier walk named is gone
                row = None
            if row:
                break
        if row:
            c.execute(releases.update().where(releases.c.version == row["version"], releases.c.query_id == row["query_id"],
                                              releases.c.signature == row["signature"]).values(signature=current))
            row = newest(current)
        return row
