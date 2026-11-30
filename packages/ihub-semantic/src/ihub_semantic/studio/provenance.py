"""Content-addressed artifacts and exact approvals for a dependency closure."""
from .. import refs
from ..db import catalog_conn
from .analysis import fingerprint


def schema_signature(metadata):
    return fingerprint(sorted(({k: v for k, v in t.items() if k != "row_count"} for t in metadata), key=lambda t: t["name"]))


def signature(model, query):
    """Fingerprint of a verified query and everything it depends on, as published together."""
    from ..deps import dependencies

    seen = {}

    def visit(ref):
        if ref in seen:
            return
        doc = refs.body_of(model, ref)
        if not doc:
            raise ValueError(f"Missing dependency {ref}")
        seen[ref] = doc
        kind, eid, section, _ = refs.parse(ref)
        if section:
            visit(f"{kind}:{eid}")
        for dep in dependencies(model, kind, doc):
            if not dep.startswith("domain:"):
                visit(dep)
    visit("verified_query:" + query["name"])
    return fingerprint(seen)


def receipt(model, query):
    with catalog_conn() as c:
        return c.execute("""SELECT * FROM studio_releases WHERE query_id=? AND signature=? AND version<=?
                            ORDER BY version DESC LIMIT 1""",
                         (query["name"], signature(model, query), model.version)).fetchone()
