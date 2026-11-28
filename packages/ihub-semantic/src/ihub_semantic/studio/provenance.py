"""Content-addressed artifacts and exact approvals for a dependency closure."""
from .. import refs
from ..db import catalog_conn
from .analysis import fingerprint
from .contracts import dependencies


def schema_signature(metadata):
    return fingerprint(sorted(({k: v for k, v in t.items() if k != "row_count"} for t in metadata), key=lambda t: t["name"]))


def signature(model, query):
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
        for dep in dependencies(kind, doc):
            visit(dep)
    visit("reference_query:" + query["id"])
    return fingerprint(seen)


def receipt(model, query):
    with catalog_conn() as c:
        return c.execute("""SELECT * FROM studio_releases WHERE query_id=? AND signature=? AND version<=?
                            ORDER BY version DESC LIMIT 1""",
                         (query["id"], signature(model, query), model.version)).fetchone()
