"""Upgrade a catalog database to the current object format (format 3, the Ossie-aligned catalog/v2 files).

Format 1 is catalog/v1. Format 2 had the Ossie-aligned datasets and relationships but still stored
Knowledge Studio rules and reference queries; format 3 replaces those with metrics, base queries,
verified queries and concepts.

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
from .diff import apply as apply_changes, diff, item_key
from .model import Model
from .store import SCHEMA_VERSION, init, schema_version
from .studio.analysis import fingerprint
from .upgrade import relationship_names, upgrade, upgrade_studio

STUDIO_KINDS = ("rule", "reference_query", "concept")
V1_KIND = {"vocabulary": "value_mapping", "verified_example": "test", "convention": "domain"}


def _bundle(rows) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for r in rows:
        if r["body"] is not None:
            out.setdefault(r["kind"], {})[r["id"]] = json.loads(r["body"])
    return out


def _legacy_body_of(bundle: dict, ref: str):
    kind, _, rest = ref.partition(":")
    parts = rest.split("/")
    body = bundle.get(kind, {}).get(parts[0])
    if body is None or len(parts) < 3:
        return body
    return next((x for x in body.get(parts[1], []) if str(item_key(x)) == parts[2]), None)


def _legacy_contract_dependencies(kind: str, body: dict, found: int) -> list[str]:
    """Dependencies of a stored Studio contract, as formats 1 and 2 computed them for release receipts."""
    if kind == "reference_query":
        return (body.get("definition") or {}).get("dependencies", [])
    if kind == "concept":
        return body["bindings"]
    if kind != "rule":
        return []
    c = body["contract"]

    def field(col):
        return f"dataset:{col['dataset']}/fields/{col['field']}"
    if c["kind"] == "value_set":
        return [field(c["field"])]
    if c["kind"] == "relationship":
        columns = [col for pair in c["conditions"] for col in (pair["left"], pair["right"])]
        mapping = "vocabulary:" if found == 1 else "value_mapping:"
        return list(dict.fromkeys([*c["prerequisites"], *(field(col) for col in columns),
                                   *(mapping + col["vocabulary"] for col in columns if col.get("vocabulary"))]))
    if c["kind"] == "exists_related":
        return [c["match"]["relationship"], *c["target_filters"]]
    if c["kind"] == "count_non_null":
        return [field(c["field"]), *c["population"]]
    return [f"dataset:{c['dataset']}", *(field(col) for col in c["fields"]), *c["population"], c["eligibility"]]


def _legacy_signature(bundle: dict, query_id: str, found: int) -> str | None:
    """Release signature as the stored format computed it: the fingerprint of the dependency closure."""
    seen: dict = {}

    def visit(ref):
        if ref in seen:
            return
        doc = _legacy_body_of(bundle, ref)
        if doc is None:
            raise KeyError(ref)
        seen[ref] = doc
        kind, _, rest = ref.partition(":")
        parts = rest.split("/")
        if len(parts) >= 3:
            visit(f"{kind}:{parts[0]}")
        for dep in _legacy_contract_dependencies(kind, doc, found):
            visit(dep)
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


def _target(kind: str, eid: str, body: dict | None, converted: dict, mapping: dict) -> tuple[str, str] | None:
    """Where a stored object lives after conversion, or None when it was folded into other objects."""
    mapped = mapping.get(f"{kind}:{eid}")
    if mapped:
        new_kind, _, rest = mapped.partition(":")
        if "/" in rest:
            return None  # a filter rule became part of the objects that use it
        return new_kind, rest
    if kind == "dataset":
        return ("dataset" if eid in converted.get("dataset", {}) else "base_query"), eid
    if kind == "convention" and body:
        return "domain", body["domain"]
    if kind == "rule":
        return None
    return V1_KIND.get(kind, kind), eid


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
        published_old = _bundle(c.execute("SELECT kind, id, body FROM elements").fetchall())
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
            m = Model(json.loads(json.dumps(published_old)))
            for p in proposals:
                if p["change_set_id"] == cs["id"] and p["status"] in ("pending", "accepted"):
                    current = m.get(p["kind"], p["element_id"])
                    doc, _ = apply_changes(current, json.loads(p["changes"] or "[]"))
                    m.elements.setdefault(p["kind"], {})
                    m.put(p["kind"], p["element_id"], doc)
            drafts[cs["id"]] = m.elements

        names = relationship_names([published_old, *at.values(), *drafts.values()]) if found == 1 else {}
        mapping: dict[str, str] = {}

        def up(bundle):
            if found == 1:
                converted, refs_map, notes = upgrade(bundle, names)
            else:
                base = {k: dict(v) for k, v in bundle.items() if k not in STUDIO_KINDS}
                studio = {k: bundle.get(k, {}) for k in STUDIO_KINDS}
                extra, refs_map, notes = upgrade_studio(base, studio)
                converted = base
                for kind, items in extra.items():
                    converted.setdefault(kind, {}).update(items)
            mapping.update(refs_map)
            for n in notes:
                if n not in report["notes"]:
                    report["notes"].append(n)
            return converted

        published = up(published_old)
        at_new = {v: up(b) for v, b in at.items()}
        drafts_new = {cs: up(b) for cs, b in drafts.items()}

        # Element history and the published elements.
        c.execute("DELETE FROM element_history")
        revision: dict[tuple[str, str], int] = {}
        changed: dict[tuple[str, str], dict] = {}
        prev: dict[tuple[str, str], dict] = {}
        for v in versions:
            cur = _flat(at_new[v["version"]])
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
        new_model = Model(published, versions[-1]["version"] if versions else 0)
        old_revisions = {(r["kind"], r["id"]): r["revision"] for r in history}
        owners = {name: ds for (ds, _), name in names.items()}  # relationship -> v1 dataset that nested it

        # Proposals of closed change sets keep upgraded bodies for reading.
        for p in proposals:
            cs = next((x for x in change_sets if x["id"] == p["change_set_id"]), None)
            if cs and cs["status"] == "open":
                continue
            target = _target(p["kind"], p["element_id"], json.loads(p["after"] or p["before"] or "null"), published, mapping)
            if target is None:
                c.execute("UPDATE proposals SET before = NULL, after = NULL, changes = '[]' WHERE id = ?", (p["id"],))
                continue
            kind, eid = target
            bodies = []
            for side in ("before", "after"):
                body = json.loads(p[side]) if p[side] else None
                if body is None:
                    bodies.append(None)
                    continue
                ctx = json.loads(json.dumps(published_old))
                ctx.setdefault(p["kind"], {})[p["element_id"]] = body
                bodies.append(up(ctx).get(kind, {}).get(eid))
            before, after = bodies
            c.execute("UPDATE proposals SET kind = ?, element_id = ?, before = ?, after = ?, changes = ? WHERE id = ?",
                      (kind, eid, json.dumps(before) if before is not None else None,
                       json.dumps(after) if after is not None else None, json.dumps(diff(before, after)), p["id"]))
        # Open change sets: one proposal per changed object of the upgraded draft.
        for cs_id, draft in drafts_new.items():
            old = [p for p in proposals if p["change_set_id"] == cs_id]
            c.execute("DELETE FROM proposals WHERE change_set_id = ?", (cs_id,))
            base, new = _flat(published), _flat(draft)
            seq, used = 0, set()
            for key in sorted(set(base) | set(new)):
                if base.get(key) == new.get(key):
                    continue
                owner = owners.get(key[1]) if key[0] == "relationship" else None
                sources = [p for p in old if _target(p["kind"], p["element_id"], None, draft, mapping) == key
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
            c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                      (row["kind"], row["element_id"], row["aspect"]))
            if old_ref.startswith("convention:") or refs.body_of(new_model, new_ref) is None or \
                    row["aspect"] not in refs.aspects(new_ref):
                continue
            owner = (row["kind"], row["element_id"].split("/")[0])
            fresh = row["revision"] is not None and row["revision"] == old_revisions.get(owner)
            deps = json.dumps(refs.deps(new_model, new_ref, row["aspect"])) if fresh else row["deps"]
            new_owner = (kind, new_eid.split("/")[0])
            c.execute("INSERT OR REPLACE INTO certifications VALUES (?,?,?,?,?,?,?)",
                      (kind, new_eid, row["aspect"], revision.get(new_owner, row["revision"]) if fresh else None,
                       row["by"], row["at"], deps))
        for row in [dict(r) for r in c.execute("SELECT id, element, snapshot FROM decisions")]:
            new_ref = _map(row["element"], mapping)
            snapshot = row["snapshot"]
            if snapshot is not None and ":" in row["element"] and \
                    snapshot == refs.digest(_legacy_body_of(published_old, row["element"])):
                snapshot = refs.digest(refs.body_of(new_model, new_ref))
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
            findings = _map_all(json.loads(row["findings"]), mapping)
            for f in findings:
                kind = f.get("ref", "").partition(":")[0]
                if kind and kind not in ("technical",) and f.get("type") in ("reference_query", "rule", "value_set",
                                                                             "count_non_null", "count_distinct_tuples",
                                                                             "exists_related", "relationship"):
                    f["type"] = refs.SUB_KINDS.get(refs.parse(f["ref"])[2], kind)
            c.execute("UPDATE studio_sessions SET findings = ?, decisions = ? WHERE id = ?",
                      (json.dumps(findings), json.dumps(_map_all(json.loads(row["decisions"]), mapping)), row["id"]))
        for row in [dict(r) for r in c.execute("SELECT * FROM studio_selections")]:
            c.execute("UPDATE studio_selections SET roots = ?, candidates = ?, staged = ? WHERE session_id = ?",
                      tuple(json.dumps(_map_all(json.loads(row[k]), mapping)) for k in ("roots", "candidates", "staged"))
                      + (row["session_id"],))
        from .studio.provenance import signature
        for row in [dict(r) for r in c.execute("SELECT * FROM studio_releases")]:
            old_bundle = at.get(row["version"], published_old)
            if _legacy_signature(old_bundle, row["query_id"], found) != row["signature"]:
                report["notes"].append(f"Release of {row['query_id']} at version {row['version']} was already "
                                       f"out of date and stays withdrawn")
                continue
            m = Model(at_new.get(row["version"], published), row["version"])
            query = m.get("verified_query", row["query_id"])
            if query:
                c.execute("UPDATE studio_releases SET signature = ? WHERE version = ? AND query_id = ?",
                          (signature(m, query), row["version"], row["query_id"]))
        c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
    report["renamed"] = dict(sorted(mapping.items()))
    report["objects"] = sum(len(v) for v in published.values())
    return report
