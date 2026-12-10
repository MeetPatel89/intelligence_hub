"""What deleting an object takes with it, what still uses it, and how to bring deleted objects back.

A deletion is an ordinary proposal with no body. Publishing it removes the object from the published model, and
`element_history` keeps every version, so nothing is lost: `deleted` lists what is gone and `restore` gives the bodies
to propose again.
"""

from __future__ import annotations

import json

from .db import catalog_conn
from .deps import dependents
from .model import Model

# A domain's objects, removed in this order (users first), then the domain itself.
DOMAIN_ORDER = ("test", "verified_query", "concept", "metric", "relationship", "dataset", "value_mapping")


def label(body: dict | None, ref: str) -> str:
    body = body or {}
    return body.get("label") or body.get("question") or ref.split(":", 1)[1]


def plan(model: Model, kind: str, eid: str) -> dict:
    """{"remove": refs deleted together, "used_by": refs left behind that point at one of them}.

    A domain goes with everything in it. A dataset goes with the relationships that join it, which
    mean nothing without it. Anything else goes alone."""
    if not model.get(kind, eid):
        raise KeyError(f"{kind} {eid} does not exist")
    if kind == "domain":
        remove = [f"{k}:{b['name']}" for k in DOMAIN_ORDER for b in model.all(k) if b.get("domain") == eid]
    elif kind == "dataset":
        remove = [f"relationship:{r['name']}" for r in model.all("relationship") if eid in (r["from"], r["to"])]
    else:
        remove = []
    remove.append(f"{kind}:{eid}")
    gone = set(remove)
    used_by = [d for ref in remove for d in dependents(model, ref) if d not in gone]
    return {"remove": remove, "used_by": list(dict.fromkeys(used_by))}


DELETED_LISTED = 200
_NEWEST = "h.revision = (SELECT MAX(revision) FROM element_history x WHERE x.kind = h.kind AND x.id = h.id)"


def _deletions(kind: str | None = None, eid: str | None = None) -> list[dict]:
    """The history rows that are a deletion and the newest row of their object: for every object, newest
    deletion first, or for one. Read through the index of deletions, so no body is loaded."""
    one, args = (" AND h.kind = ? AND h.id = ?", [kind, eid]) if kind else ("", [])
    with catalog_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT h.kind, h.id, h.version, h.change_set_id, h.changed_at, h.changed_by FROM element_history h "
            f"WHERE h.body IS NULL{one} AND {_NEWEST} ORDER BY h.changed_at DESC", args)]


def _body_before(kind: str, eid: str, version: int) -> dict | None:
    with catalog_conn() as c:
        row = c.execute("SELECT body FROM element_history WHERE kind = ? AND id = ? AND version < ? AND body IS NOT NULL "
                        "ORDER BY version DESC LIMIT 1", (kind, eid, version)).fetchone()
    return json.loads(row["body"]) if row else None


def _went_with(row: dict, gone: dict[tuple[str, str], int], body: dict | None) -> bool:
    """Deleted in the same version as the domain or dataset it belongs to: it comes back with that one."""
    owners = [("domain", (body or {}).get("domain", ""))]
    if row["kind"] == "relationship" and body:
        owners += [("dataset", body[end]) for end in ("from", "to")]
    return any(gone.get(o) == row["version"] for o in owners if o != (row["kind"], row["id"]))


def deleted(published: Model) -> list[dict]:
    """Published deletions that can be restored. An object deleted together with its domain, or a relationship
    deleted together with a dataset it joins, comes back with that one and is not listed on its own."""
    rows = [r for r in _deletions() if not published.get(r["kind"], r["id"])]
    gone = {(r["kind"], r["id"]): r["version"] for r in rows}
    out = []
    for row in rows:
        if len(out) == DELETED_LISTED:  # the newest; the rest are restored through their domain or by name
            break
        body = _body_before(row["kind"], row["id"], row["version"])
        domain = row["id"] if row["kind"] == "domain" else (body or {}).get("domain")
        if _went_with(row, gone, body) or (row["kind"] != "domain" and not published.get("domain", domain or "")):
            continue
        out.append({"kind": row["kind"], "id": row["id"], "label": label(body, f"{row['kind']}:{row['id']}"),
                    "domain": domain, "version": row["version"], "change_set_id": row["change_set_id"],
                    "deleted_at": row["changed_at"], "deleted_by": row["changed_by"]})
    return sorted(out, key=lambda d: d["deleted_at"], reverse=True)


def restore(published: Model, kind: str, eid: str) -> list[tuple[str, str, dict]]:
    """(kind, id, body) to propose for bringing a deleted object back as it was just before it was deleted, with
    what went with it (a domain's objects, a dataset's relationships) that is still gone."""
    row = next(iter(_deletions(kind, eid)), None)
    if not row or published.get(kind, eid):
        raise KeyError(f"{kind} {eid} is not deleted")
    from .store import model_at_version
    before = model_at_version(row["version"] - 1)
    body = before.get(kind, eid) or _body_before(kind, eid, row["version"])
    if body is None:
        raise KeyError(f"No earlier version of {kind} {eid}")
    out = [(kind, eid, body)]
    if kind == "domain":
        companions = [(k, b) for k in reversed(DOMAIN_ORDER) for b in before.all(k) if b.get("domain") == eid]
    elif kind == "dataset":
        companions = [("relationship", r) for r in before.all("relationship") if eid in (r["from"], r["to"])]
    else:
        companions = []
    return out + [(k, b["name"], b) for k, b in companions if not published.get(k, b["name"])]
