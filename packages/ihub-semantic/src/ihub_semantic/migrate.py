"""Upgrade a catalog database from object format 1 (catalog/v1) to format 2 (Ossie-aligned catalog/v2).

The migration copies the database file first, then rewrites it in one transaction:

- every published version is upgraded and the element history rebuilt, so `model_at_version` and
  per-object history keep working for past versions;
- open change sets get their draft upgraded and re-expressed as one proposal per changed object
  (keeping the original proposal's author, channel and status where one proposal produced the change);
  closed change sets keep their proposals with upgraded before/after bodies for reading;
- certifications, decisions, owner questions, corrections, renames and Knowledge Studio records follow
  their objects to the new references. A certification stays current only when its object has not
  changed since it was certified; a decision snapshot stays current only if it matched before;
- a Studio release receipt is re-signed only when it matched its version before the migration.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import refs, rename
from .db import CATALOG_DB, catalog_conn, catalog_transaction
from .describe import describe_change
from .diff import apply as apply_changes, diff
from .model import Model
from .store import SCHEMA_VERSION, init, schema_version
from .studio.analysis import fingerprint
from .studio.contracts import dependencies as contract_dependencies
from .upgrade import relationship_names, upgrade

V1_KIND = {"vocabulary": "value_mapping", "verified_example": "test", "convention": "domain"}


def _bundle(rows) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for r in rows:
        if r["body"] is not None:
            out.setdefault(r["kind"], {})[r["id"]] = json.loads(r["body"])
    return out


def _v1_body_of(bundle: dict, ref: str):
    kind, _, rest = ref.partition(":")
    parts = rest.split("/")
    body = bundle.get(kind, {}).get(parts[0])
    if body is None or len(parts) < 3:
        return body
    return next((x for x in body.get(parts[1], []) if x.get("id") == parts[2]), None)


def _v1_signature(bundle: dict, query_id: str) -> str | None:
    """Release signature as format 1 computed it: the fingerprint of the query's dependency closure."""
    seen: dict = {}

    def visit(ref):
        if ref in seen:
            return
        doc = _v1_body_of(bundle, ref)
        if doc is None:
            raise KeyError(ref)
        seen[ref] = doc
        kind, _, rest = ref.partition(":")
        parts = rest.split("/")
        if len(parts) >= 3:
            visit(f"{kind}:{parts[0]}")
        if kind in ("rule", "concept", "reference_query"):
            for dep in contract_dependencies(kind, doc):
                visit(dep.replace("value_mapping:", "vocabulary:", 1))
    try:
        visit("reference_query:" + query_id)
    except KeyError:
        return None
    return fingerprint(seen)


def _map(ref: str | None, mapping: dict[str, str]) -> str | None:
    if not ref or ":" not in ref:
        return ref
    if ref in mapping:
        return mapping[ref]
    for old, new in mapping.items():
        mapped = rename.renamed_ref(ref, old, new)
        if mapped != ref:
            return mapped
    return ref


def _map_all(value, mapping):
    if isinstance(value, str):
        return _map(value, mapping)
    if isinstance(value, list):
        return [_map_all(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _map_all(v, mapping) for k, v in value.items()}
    return value


def _flat(bundle: dict) -> dict[tuple[str, str], dict]:
    return {(k, n): b for k, items in bundle.items() for n, b in items.items()}


def _new_kind(v1_kind: str, body: dict | None, v2_bundle: dict, eid: str) -> tuple[str, str]:
    if v1_kind == "dataset":
        return ("dataset" if eid in v2_bundle.get("dataset", {}) else "base_query"), eid
    if v1_kind == "convention" and body:
        return "domain", body["domain"]
    return V1_KIND.get(v1_kind, v1_kind), eid


def migrate(backup: bool = True) -> dict:
    """Upgrade the configured catalog database in place and return a report."""
    path = Path(CATALOG_DB)
    init()
    found = schema_version()
    if found >= SCHEMA_VERSION:
        return {"migrated": False, "schema_version": found, "notes": ["The catalog is already current."]}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = path.with_name(f"{path.name}.format{found}-{stamp}.bak")
    if backup:
        shutil.copy2(path, backup_path)
    report: dict = {"migrated": True, "from": found, "to": SCHEMA_VERSION,
                    "backup": str(backup_path) if backup else None, "notes": []}
    with catalog_transaction(), catalog_conn() as c:
        versions = [dict(r) for r in c.execute("SELECT * FROM versions ORDER BY version")]
        history = [dict(r) for r in c.execute("SELECT * FROM element_history ORDER BY version, revision")]
        published_v1 = _bundle(c.execute("SELECT kind, id, body FROM elements").fetchall())
        change_sets = [dict(r) for r in c.execute("SELECT * FROM change_sets")]
        proposals = [dict(r) for r in c.execute("SELECT * FROM proposals ORDER BY change_set_id, seq")]

        at: dict[int, dict] = {}
        for v in versions:
            latest: dict[tuple[str, str], str | None] = {}
            for h in history:
                if h["version"] <= v["version"]:
                    latest[(h["kind"], h["id"])] = h["body"]
            at[v["version"]] = _bundle([{"kind": k, "id": i, "body": b} for (k, i), b in latest.items()])

        drafts: dict[str, dict] = {}
        for cs in change_sets:
            if cs["status"] != "open":
                continue
            m = Model(json.loads(json.dumps(published_v1)))
            for p in proposals:
                if p["change_set_id"] == cs["id"] and p["status"] in ("pending", "accepted"):
                    current = m.get(p["kind"], p["element_id"])
                    doc, _ = apply_changes(current, json.loads(p["changes"] or "[]"))
                    m.elements.setdefault(p["kind"], {})
                    m.put(p["kind"], p["element_id"], doc)
            drafts[cs["id"]] = m.elements

        names = relationship_names([published_v1, *at.values(), *drafts.values()])
        owners = {name: ds for (ds, _), name in names.items()}  # relationship -> v1 dataset that nested it
        mapping: dict[str, str] = {}

        def up(bundle):
            out, refs_map, notes = upgrade(bundle, names)
            mapping.update(refs_map)
            for n in notes:
                if n not in report["notes"]:
                    report["notes"].append(n)
            return out

        published = up(published_v1)
        at2 = {v: up(b) for v, b in at.items()}
        drafts2 = {cs: up(b) for cs, b in drafts.items()}

        # Element history and the published elements.
        c.execute("DELETE FROM element_history")
        revision: dict[tuple[str, str], int] = {}
        changed: dict[tuple[str, str], dict] = {}
        prev: dict[tuple[str, str], dict] = {}
        for v in versions:
            cur = _flat(at2[v["version"]])
            for key in sorted(set(cur) | set(prev)):
                if cur.get(key) != prev.get(key):
                    revision[key] = revision.get(key, 0) + 1
                    changed[key] = v
                    c.execute("INSERT INTO element_history VALUES (?,?,?,?,?,?,?,?)",
                              (key[0], key[1], revision[key], v["version"],
                               json.dumps(cur[key]) if key in cur else None, v["change_set_id"],
                               v["published_at"], v["published_by"]))
            prev = cur
        c.execute("DELETE FROM elements")
        for key, body in sorted(_flat(published).items()):
            v = changed.get(key) or (versions[-1] if versions else {"version": 0, "published_at": None,
                                                                    "published_by": None})
            c.execute("INSERT INTO elements VALUES (?,?,?,?,?,?,?)",
                      (key[0], key[1], json.dumps(body), revision.get(key, 1), v["version"], v["published_at"],
                       v["published_by"]))
        v2_model = Model(published, versions[-1]["version"] if versions else 0)
        v1_revisions = {(r["kind"], r["id"]): r["revision"] for r in history}

        # Proposals.
        for p in proposals:
            cs = next((x for x in change_sets if x["id"] == p["change_set_id"]), None)
            if cs and cs["status"] == "open":
                continue
            kind, eid = _new_kind(p["kind"], json.loads(p["after"] or p["before"] or "null"), published, p["element_id"])
            bodies = []
            for side in ("before", "after"):
                body = json.loads(p[side]) if p[side] else None
                if body is None:
                    bodies.append(body)
                    continue
                ctx = json.loads(json.dumps(published_v1))
                ctx.setdefault(p["kind"], {})[p["element_id"]] = body
                bodies.append(up(ctx).get(kind, {}).get(eid))
            before, after = bodies
            c.execute("UPDATE proposals SET kind = ?, element_id = ?, before = ?, after = ?, changes = ? WHERE id = ?",
                      (kind, eid, json.dumps(before) if before is not None else None,
                       json.dumps(after) if after is not None else None, json.dumps(diff(before, after)), p["id"]))
        for cs_id, draft in drafts2.items():
            old = [p for p in proposals if p["change_set_id"] == cs_id]
            c.execute("DELETE FROM proposals WHERE change_set_id = ?", (cs_id,))
            base, new = _flat(published), _flat(draft)
            seq, used = 0, set()
            for key in sorted(set(base) | set(new)):
                if base.get(key) == new.get(key):
                    continue
                owner = owners.get(key[1]) if key[0] == "relationship" else None
                sources = [p for p in old if _new_kind(p["kind"], None, draft, p["element_id"]) == key
                           or (owner and p["kind"] == "dataset" and p["element_id"] == owner)]
                source = sources[0] if len(sources) == 1 else None
                changes = diff(base.get(key), new.get(key))
                seq += 1
                summary = "; ".join(describe_change(key[0], base.get(key), new.get(key), ch) for ch in changes[:3])
                pid = source["id"] if source and source["id"] not in used else f"P-m{fingerprint([cs_id, key])[:8]}"
                used.add(pid)
                c.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (pid, cs_id, seq, key[0], key[1],
                           json.dumps(base[key]) if key in base else None,
                           json.dumps(new[key]) if key in new else None, json.dumps(changes), summary,
                           (source or {}).get("channel") or "migration", (source or {}).get("author") or "migration",
                           (source or {}).get("evidence") or "[]", (source or {}).get("needs_confirmation_by"),
                           (source or {}).get("status") or "pending", None, (source or {}).get("decided_by"),
                           (source or {}).get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           None))
            if any(p["status"] == "conflict" for p in old):
                report["notes"].append(f"Change set {cs_id}: unresolved conflicts were dropped; re-check its draft")

        # Governance records follow their objects.
        for row in [dict(r) for r in c.execute("SELECT * FROM certifications")]:
            old_ref = f"{row['kind']}:{row['element_id']}"
            new_ref = _map(old_ref, mapping)
            kind, _, new_eid = new_ref.partition(":")
            if kind == "domain" and old_ref.startswith("convention:"):
                c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                          (row["kind"], row["element_id"], row["aspect"]))
                continue
            owner = (row["kind"], row["element_id"].split("/")[0])
            fresh = row["revision"] is not None and row["revision"] == v1_revisions.get(owner) and \
                refs.body_of(v2_model, new_ref) is not None and row["aspect"] in refs.aspects(new_ref)
            deps = json.dumps(refs.deps(v2_model, new_ref, row["aspect"])) if fresh else row["deps"]
            c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                      (row["kind"], row["element_id"], row["aspect"]))
            if row["aspect"] in refs.aspects(new_ref):
                new_owner = (kind, new_eid.split("/")[0])
                c.execute("INSERT OR REPLACE INTO certifications VALUES (?,?,?,?,?,?,?)",
                          (kind, new_eid, row["aspect"], revision.get(new_owner, row["revision"]) if fresh else None,
                           row["by"], row["at"], deps))
        for row in [dict(r) for r in c.execute("SELECT id, element, snapshot FROM decisions")]:
            new_ref = _map(row["element"], mapping)
            snapshot = row["snapshot"]
            if snapshot is not None and ":" in row["element"] and \
                    snapshot == refs.digest(_v1_body_of(published_v1, row["element"])):
                snapshot = refs.digest(refs.body_of(v2_model, new_ref))
            c.execute("UPDATE decisions SET element = ?, snapshot = ? WHERE id = ?", (new_ref, snapshot, row["id"]))
        for table, column in (("questions", "about"), ("corrections", "element")):
            for row in c.execute(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
                c.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (_map(row[column], mapping), row["id"]))
        for row in [dict(r) for r in c.execute("SELECT * FROM renames")]:
            c.execute("UPDATE renames SET old_ref = ?, new_ref = ? WHERE change_set_id = ? AND old_ref = ?",
                      (_map(row["old_ref"], mapping), _map(row["new_ref"], mapping), row["change_set_id"],
                       row["old_ref"]))

        # Knowledge Studio records.
        for row in [dict(r) for r in c.execute("SELECT id, findings, decisions FROM studio_sessions")]:
            c.execute("UPDATE studio_sessions SET findings = ?, decisions = ? WHERE id = ?",
                      (json.dumps(_map_all(json.loads(row["findings"]), mapping)),
                       json.dumps(_map_all(json.loads(row["decisions"]), mapping)), row["id"]))
        for row in [dict(r) for r in c.execute("SELECT * FROM studio_selections")]:
            c.execute("UPDATE studio_selections SET roots = ?, candidates = ?, staged = ? WHERE session_id = ?",
                      tuple(json.dumps(_map_all(json.loads(row[k]), mapping)) for k in ("roots", "candidates", "staged"))
                      + (row["session_id"],))
        from .studio.provenance import signature
        for row in [dict(r) for r in c.execute("SELECT * FROM studio_releases")]:
            v1_bundle = at.get(row["version"], published_v1)
            if _v1_signature(v1_bundle, row["query_id"]) != row["signature"]:
                report["notes"].append(f"Release of {row['query_id']} at version {row['version']} was already "
                                       f"out of date and stays withdrawn")
                continue
            m = Model(at2.get(row["version"], published), row["version"])
            query = m.get("reference_query", row["query_id"])
            if query:
                c.execute("UPDATE studio_releases SET signature = ? WHERE version = ? AND query_id = ?",
                          (signature(m, query), row["version"], row["query_id"]))
        c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
    report["renamed"] = dict(sorted(mapping.items()))
    report["objects"] = sum(len(v) for v in published.values())
    return report

