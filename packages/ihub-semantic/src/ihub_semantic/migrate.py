"""Upgrade a catalog database to the current object format (format 4, the Ossie-aligned catalog/v2 files).

Format 1 is catalog/v1. Format 2 had the Ossie-aligned datasets and relationships but still stored
Knowledge Studio rules and reference queries; format 3 replaced those with metrics, base queries,
verified queries and concepts. Format 4 has no base queries: a dataset reads one table or view, and a
query over several tables is a verified query (see `upgrade.retire_base_queries`).

The migration copies the database file first, then rewrites it in one transaction. From format 1 or 2:

- every published version is upgraded and the element history rebuilt, so `model_at_version` and
  per-object history keep working for past versions;
- open change sets get their draft upgraded and re-expressed as one proposal per changed object
  (keeping the original proposal's author, channel and status where one proposal produced the change);
  closed change sets keep their proposals with upgraded before/after bodies for reading;
- certifications, decisions, owner questions, corrections, renames and Knowledge Studio records follow
  their objects to the new references. A certification stays current only when its object has not
  changed since it was certified; a decision snapshot stays current only if it matched before;
- a Studio release receipt is re-signed only when it matched its version before the migration.

From format 3 the change is surgical (`_retire`): only objects that a base query conversion changes are
rewritten, in the published catalog, its history and every change set. A one-table base query becomes a
dataset with the same name; any other becomes a draft verified query and what needed it as a row source is
removed. The report lists each conversion. `dry_run` rolls everything back and only returns the report.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import refs, rename
from .db import CATALOG_DB, catalog_conn, catalog_database, catalog_transaction
from .deps import dependencies
from .describe import describe_change
from .diff import apply as apply_changes, diff, item_key
from .model import Model
from .models import KIND_MODELS
from .store import SCHEMA_VERSION, init, schema_version
from .studio.analysis import fingerprint
from .upgrade import (LEGACY_QUERY_KIND, compose_refs, relationship_names, retire_base_queries, upgrade,
                      upgrade_studio)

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
        return ("dataset", eid) if eid in converted.get("dataset", {}) else None
    if kind == "convention" and body:
        return "domain", body["domain"]
    if kind == "rule":
        return None
    return V1_KIND.get(kind, kind), eid


class _DryRun(Exception):
    pass


class NotSqlite(ValueError):
    """The configured store is a server, where there is no older format to upgrade."""


def migrate(backup: bool = True, dry_run: bool = False) -> dict:
    """Upgrade the configured catalog database in place and return a report.

    With `dry_run` nothing is written: the upgrade runs in a transaction that is rolled back.

    Older formats exist only in SQLite catalogs, and this module reads them with SQLite's SQL. A PostgreSQL or
    Azure SQL store is created at the current format, or filled from a current SQLite catalog."""
    if catalog_database().dialect != "sqlite":
        raise NotSqlite("Older object formats exist only in SQLite catalogs. Run `catalog migrate` with "
                        "CATALOG_STORE=sqlite on the data directory, then `catalog store copy --from` it.")
    path = Path(CATALOG_DB)
    init()
    found = schema_version()
    if found >= SCHEMA_VERSION:
        return {"migrated": False, "schema_version": found, "notes": ["The catalog is already current."]}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = path.with_name(f"{path.name}.format{found}-{stamp}.bak")
    backup = backup and not dry_run
    if backup:
        shutil.copy2(path, backup_path)
    report: dict = {"migrated": not dry_run, "dry_run": dry_run, "from": found, "to": SCHEMA_VERSION,
                    "backup": str(backup_path) if backup else None, "notes": [], "items": []}
    try:
        with catalog_transaction(), catalog_conn() as c:
            if found < 3:
                _to_format4(c, found, report)
            else:
                _retire(c, report)
            left = [f"{t} ({n})" for t in ("elements", "element_history", "proposals")
                    if (n := c.execute(f"SELECT COUNT(*) FROM {t} WHERE kind = ?", (LEGACY_QUERY_KIND,)).fetchone()[0])]
            if left:
                raise RuntimeError(f"Base query rows remain in {', '.join(left)}; nothing was changed")
            c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
            if dry_run:
                raise _DryRun
    except _DryRun:
        pass
    if backup:
        report["report"] = str(backup_path.with_suffix(".report.json"))
        Path(report["report"]).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return report


def _to_format4(c, found: int, report: dict) -> None:
    """Formats 1 and 2: upgrade every bundle, rebuild history and re-express open change sets."""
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
        retired: list[dict] = []
        if found == 1:
            converted, refs_map, notes = upgrade(bundle, names, lossy=True, retired=retired)
        else:
            base = {k: dict(v) for k, v in bundle.items() if k not in STUDIO_KINDS}
            studio = {k: bundle.get(k, {}) for k in STUDIO_KINDS}
            extra, refs_map, notes = upgrade_studio(base, studio)
            converted = base
            for kind, items in extra.items():
                converted.setdefault(kind, {}).update(items)
            converted, renames, more, retired = retire_base_queries(converted, lossy=True)
            refs_map, notes = compose_refs(refs_map, renames), notes + more
        for item in retired:
            if not any(i["name"] == item["name"] and i["target"] == item["target"] for i in report["items"]):
                report["items"].append({**item, "where": "catalog"})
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
    report["renamed"] = dict(sorted(mapping.items()))
    report["objects"] = sum(len(v) for v in published.values())


# ---------------------------------------------------------------- format 3 → 4

class _Format3(Model):
    """A format 3 catalog, where a name can be a dataset or a base query; for reading old signatures."""

    def dataset(self, name):
        return (self.get("dataset", name) or self.get(LEGACY_QUERY_KIND, name)) if name else None

    def ref(self, name):
        return f"{LEGACY_QUERY_KIND if self.get(LEGACY_QUERY_KIND, name) else 'dataset'}:{name}"


def _format3_signature(model: _Format3, query: dict) -> str | None:
    """A release signature as format 3 computed it (studio/provenance.py at the time)."""
    seen: dict = {}

    def visit(ref):
        if ref in seen:
            return
        doc = refs.body_of(model, ref)
        if not doc:
            raise KeyError(ref)
        seen[ref] = doc
        kind, eid, section, _ = refs.parse(ref)
        if section:
            visit(f"{kind}:{eid}")
        for dep in dependencies(model, "dataset" if kind == LEGACY_QUERY_KIND else kind, doc):
            if not dep.startswith("domain:"):
                visit(dep)
    try:
        visit("verified_query:" + query["name"])
    except KeyError:
        return None
    return fingerprint(seen)


def _elements_digest(bundle: dict, kinds) -> str:
    """refs.digest(model.elements) of a Model built from the bundle, when the model knew `kinds`."""
    return refs.digest({**{k: {} for k in kinds}, **bundle})


def _applied(published: dict, proposals: list[dict]) -> dict:
    m = Model(json.loads(json.dumps(published)))
    for p in proposals:
        if p["status"] in ("pending", "accepted"):
            m.elements.setdefault(p["kind"], {})
            doc, _ = apply_changes(m.get(p["kind"], p["element_id"]), json.loads(p["changes"] or "[]"))
            m.put(p["kind"], p["element_id"], doc)
    return m.elements


def _retire(c, report: dict) -> None:
    """Format 3: convert base queries, rewriting only what the conversion changes."""
    versions = [dict(r) for r in c.execute("SELECT * FROM versions ORDER BY version")]
    history = [dict(r) for r in c.execute("SELECT * FROM element_history ORDER BY version, revision")]
    published_old = _bundle(c.execute("SELECT kind, id, body FROM elements").fetchall())
    change_sets = {r["id"]: dict(r) for r in c.execute("SELECT * FROM change_sets")}
    proposals = [dict(r) for r in c.execute("SELECT * FROM proposals ORDER BY change_set_id, seq")]
    old_kinds = [*KIND_MODELS, LEGACY_QUERY_KIND]
    mapping: dict[str, str] = {}
    seen_items: set[str] = set()

    def up(bundle: dict, where: str) -> dict:
        converted, renames, notes, items = retire_base_queries(bundle, lossy=True)
        for k, v in renames.items():
            mapping.setdefault(k, v)  # the published outcome wins for governance records
        report["notes"] += [n for n in notes if n not in report["notes"]]
        for item in items:
            key = json.dumps({k: v for k, v in item.items()}, sort_keys=True)
            if key not in seen_items:
                seen_items.add(key)
                report["items"].append({**item, "where": where})
        return converted

    # Published catalog, every published version and every open draft, before and after.
    at_old: dict[int, dict] = {}
    for v in versions:
        latest: dict[tuple[str, str], str | None] = {}
        for h in history:
            if h["version"] <= v["version"]:
                latest[(h["kind"], h["id"])] = h["body"]
        at_old[v["version"]] = _bundle([{"kind": k, "id": i, "body": b} for (k, i), b in latest.items()])
    published = up(published_old, "published catalog")
    at_new = {v: up(b, f"version {v}") for v, b in at_old.items()}
    open_ids = [cs for cs, row in change_sets.items() if row["status"] == "open"]
    by_cs = {cs: [p for p in proposals if p["change_set_id"] == cs] for cs in change_sets}
    drafts_old = {cs: _applied(published_old, by_cs[cs]) for cs in open_ids}
    drafts_new = {cs: up(drafts_old[cs], f"change set {cs}") for cs in open_ids}

    def target(kind: str, eid: str) -> tuple[str, str]:
        if kind != LEGACY_QUERY_KIND:
            return kind, eid
        new_kind, _, new_id = mapping.get(f"{kind}:{eid}", f"dataset:{eid}").partition(":")
        return new_kind, new_id

    # Element history: rewrite the rows of objects whose published bodies change, and only those.
    def series(at: dict) -> dict[tuple[str, str], list]:
        out: dict[tuple[str, str], list] = {}
        keys = {k for b in at.values() for k in _flat(b)}
        for key in keys:
            out[key] = [_flat(at[v["version"]]).get(key) for v in versions]
        return out
    old_series, new_series = series(at_old), series(at_new)
    revision: dict[tuple[str, str], int] = {}
    changed_at: dict[tuple[str, str], dict] = {}
    touched = {k for k in set(old_series) | set(new_series) if old_series.get(k) != new_series.get(k)}
    for key in sorted(touched):
        c.execute("DELETE FROM element_history WHERE kind = ? AND id = ?", key)
        prev = None
        for v, body in zip(versions, new_series.get(key, [])):
            if body != prev:
                revision[key] = revision.get(key, 0) + 1
                changed_at[key] = v
                c.execute("INSERT INTO element_history VALUES (?,?,?,?,?,?,?,?)",
                          (key[0], key[1], revision[key], v["version"], json.dumps(body) if body is not None else None,
                           v["change_set_id"], v["published_at"], v["published_by"]))
            prev = body
    base_old, base_new = _flat(published_old), _flat(published)
    for key in sorted(set(base_old) | set(base_new)):
        if base_old.get(key) == base_new.get(key):
            continue
        c.execute("DELETE FROM elements WHERE kind = ? AND id = ?", key)
        if key in base_new:
            v = changed_at.get(key) or (versions[-1] if versions else {"version": 0, "published_at": None,
                                                                        "published_by": None})
            c.execute("INSERT INTO elements VALUES (?,?,?,?,?,?,?)",
                      (key[0], key[1], json.dumps(base_new[key]), revision.get(key, 1), v["version"],
                       v["published_at"], v["published_by"]))

    def convert(p: dict) -> tuple[str, str, dict | None, dict | None]:
        """A base query proposal's target and bodies, each side converted on its own."""
        kind, eid = target(p["kind"], p["element_id"])
        sides = []
        for side in ("before", "after"):
            body = json.loads(p[side]) if p[side] else None
            if body is not None:
                one, renames, _, _ = retire_base_queries({LEGACY_QUERY_KIND: {p["element_id"]: body}}, lossy=True)
                new_kind, _, new_id = renames[f"{LEGACY_QUERY_KIND}:{p['element_id']}"].partition(":")
                body = one[new_kind][new_id] if (new_kind, new_id) == (kind, eid) else None
            sides.append(body)
        return kind, eid, sides[0], sides[1]

    # Change sets. A closed one keeps its proposals for reading; a base query proposal is relabelled.
    for p in proposals:
        open_cs = change_sets.get(p["change_set_id"], {}).get("status") == "open"
        if p["kind"] != LEGACY_QUERY_KIND or (open_cs and p["status"] in ("pending", "accepted")):
            continue
        kind, eid, before, after = convert(p)
        c.execute("UPDATE proposals SET kind = ?, element_id = ?, before = ?, after = ?, changes = ? WHERE id = ?",
                  (kind, eid, json.dumps(before) if before is not None else None,
                   json.dumps(after) if after is not None else None, json.dumps(diff(before, after)), p["id"]))
    # An open draft that the conversion changes is re-expressed as one proposal per changed object.
    for cs in open_ids:
        live = [p for p in by_cs[cs] if p["status"] in ("pending", "accepted")]
        naive = _applied(published, [p for p in live if p["kind"] != LEGACY_QUERY_KIND])
        if _flat(naive) == _flat(drafts_new[cs]) and not any(p["kind"] == LEGACY_QUERY_KIND for p in live):
            continue
        for p in live:
            c.execute("DELETE FROM proposals WHERE id = ?", (p["id"],))
        base, new = _flat(published), _flat(drafts_new[cs])
        seq, used = 0, set()
        for key in sorted(set(base) | set(new)):
            if base.get(key) == new.get(key):
                continue
            sources = [p for p in live if target(p["kind"], p["element_id"]) == key]
            source = sources[0] if len(sources) == 1 else None
            changes = diff(base.get(key), new.get(key))
            seq += 1
            summary = "; ".join(describe_change(key[0], base.get(key), new.get(key), ch) for ch in changes[:3])
            pid = source["id"] if source and source["id"] not in used else f"P-m{fingerprint([cs, key])[:8]}"
            used.add(pid)
            c.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (pid, cs, seq, key[0], key[1], json.dumps(base[key]) if key in base else None,
                       json.dumps(new[key]) if key in new else None, json.dumps(changes), summary,
                       (source or {}).get("channel") or "migration", (source or {}).get("author") or "migration",
                       (source or {}).get("evidence") or "[]", (source or {}).get("needs_confirmation_by"),
                       (source or {}).get("status") or "pending", None, (source or {}).get("decided_by"),
                       (source or {}).get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       None))
        others = [p for p in by_cs[cs] if p not in live]
        for n, p in enumerate(others, start=seq + 1):
            c.execute("UPDATE proposals SET seq = ? WHERE id = ?", (n, p["id"]))
        report["notes"].append(f"Change set {cs}: re-expressed after converting base queries")

    # Governance records follow their objects.
    new_model = Model(published, versions[-1]["version"] if versions else 0)
    for row in [dict(r) for r in c.execute("SELECT * FROM certifications WHERE kind = ?", (LEGACY_QUERY_KIND,))]:
        c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                  (row["kind"], row["element_id"], row["aspect"]))
        new_ref = _map(f"{row['kind']}:{row['element_id']}", mapping)
        kind, _, new_eid = new_ref.partition(":")
        # A dataset converted from a base query keeps what it means and promises, not how it was implemented.
        if kind != "dataset" or row["aspect"] == "implementation" or refs.body_of(new_model, new_ref) is None or \
                row["aspect"] not in refs.aspects(new_ref):
            continue
        owner = (kind, new_eid.split("/")[0])
        c.execute("INSERT OR REPLACE INTO certifications VALUES (?,?,?,?,?,?,?)",
                  (kind, new_eid, row["aspect"], revision.get(owner, row["revision"]), row["by"], row["at"],
                   json.dumps(refs.deps(new_model, new_ref, row["aspect"]))))
    if mapping:
        for row in [dict(r) for r in c.execute("SELECT id, element, snapshot FROM decisions")]:
            new_ref = _map(row["element"], mapping)
            if new_ref == row["element"]:
                continue
            snapshot = row["snapshot"]
            if snapshot is not None and snapshot == refs.digest(_legacy_body_of(published_old, row["element"])):
                snapshot = refs.digest(refs.body_of(new_model, new_ref))
            c.execute("UPDATE decisions SET element = ?, snapshot = ? WHERE id = ?", (new_ref, snapshot, row["id"]))
        for table, column in (("questions", "about"), ("corrections", "element")):
            for row in c.execute(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
                c.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (_map(row[column], mapping), row["id"]))
        for row in [dict(r) for r in c.execute("SELECT * FROM renames")]:
            c.execute("UPDATE renames SET old_ref = ?, new_ref = ? WHERE change_set_id = ? AND old_ref = ?",
                      (_map(row["old_ref"], mapping), _map(row["new_ref"], mapping), row["change_set_id"],
                       row["old_ref"]))
        for row in [dict(r) for r in c.execute("SELECT id, findings, decisions FROM studio_sessions")]:
            c.execute("UPDATE studio_sessions SET findings = ?, decisions = ? WHERE id = ?",
                      (json.dumps(_map_all(json.loads(row["findings"]), mapping)),
                       json.dumps(_map_all(json.loads(row["decisions"]), mapping)), row["id"]))
        for row in [dict(r) for r in c.execute("SELECT * FROM studio_selections")]:
            c.execute("UPDATE studio_selections SET roots = ?, candidates = ?, staged = ? WHERE session_id = ?",
                      tuple(json.dumps(_map_all(json.loads(row[k]), mapping)) for k in ("roots", "candidates", "staged"))
                      + (row["session_id"],))

    # A Studio selection records the digest of its target draft. The digest covered the base query kind, so a
    # selection that matched its draft before the migration is carried over to the converted draft.
    sessions = {r["id"]: dict(r) for r in c.execute("SELECT id, cs_id, report FROM studio_sessions")}

    def carried(stored: str | None, cs: str | None) -> str | None:
        before = drafts_old.get(cs, published_old) if cs else published_old
        after = drafts_new.get(cs, published) if cs else published
        if stored is not None and stored == _elements_digest(before, old_kinds):
            return _elements_digest(after, KIND_MODELS)
        return None
    for row in [dict(r) for r in c.execute("SELECT session_id, draft_revision FROM studio_selections")]:
        new = carried(row["draft_revision"], (sessions.get(row["session_id"]) or {}).get("cs_id"))
        if new:
            c.execute("UPDATE studio_selections SET draft_revision = ? WHERE session_id = ?", (new, row["session_id"]))
    for sid, session in sessions.items():
        saved = json.loads(session["report"]) if session["report"] else None
        if isinstance(saved, dict) and (new := carried(saved.get("draft_revision"), session["cs_id"])):
            c.execute("UPDATE studio_sessions SET report = ? WHERE id = ?",
                      (json.dumps({**saved, "draft_revision": new}), sid))

    # Release receipts: re-signed when they matched their version before the migration.
    from .studio.provenance import signature
    for row in [dict(r) for r in c.execute("SELECT * FROM studio_releases")]:
        old_bundle = at_old.get(row["version"], published_old)
        if not old_bundle.get(LEGACY_QUERY_KIND):
            continue  # nothing in this version changed, so neither did its signatures
        old = _Format3(old_bundle, row["version"])
        query = old.get("verified_query", row["query_id"])
        if not query or _format3_signature(old, query) != row["signature"]:
            report["notes"].append(f"Release of {row['query_id']} at version {row['version']} was already "
                                   f"out of date and stays withdrawn")
            continue
        m = Model(at_new.get(row["version"], published), row["version"])
        current = m.get("verified_query", row["query_id"])
        if current:
            c.execute("UPDATE studio_releases SET signature = ? WHERE version = ? AND query_id = ?",
                      (signature(m, current), row["version"], row["query_id"]))
            if current != query:
                report["notes"].append(f"Release of {row['query_id']} at version {row['version']} was re-signed; "
                                       f"the query changed with the base queries it used")
    report["renamed"] = dict(sorted(mapping.items()))
    report["objects"] = sum(len(v) for v in published.values())
