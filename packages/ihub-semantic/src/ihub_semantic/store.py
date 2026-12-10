"""Catalog persistence: published elements, change sets and proposals, certifications, and memory records."""

from __future__ import annotations

import base64
import binascii
import copy
import json
import marshal
import re
import threading
import uuid
from datetime import datetime, timezone

from . import refs, rename, usage_ledger
from .db import catalog_conn, catalog_transaction, changed, transaction_cache
from .studio import persistence as studio_store
from .describe import describe_change, where
from .diff import apply, diff, get_at, parse_dotted, set_at
from .model import Model
from .models import KIND_MODELS, normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS elements (
  kind TEXT, id TEXT, body TEXT, revision INTEGER, version INTEGER, updated_at TEXT, updated_by TEXT,
  PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS element_history (
  kind TEXT, id TEXT, revision INTEGER, version INTEGER, body TEXT, change_set_id TEXT, changed_at TEXT, changed_by TEXT);
CREATE TABLE IF NOT EXISTS versions (
  version INTEGER PRIMARY KEY, change_set_id TEXT, title TEXT, published_at TEXT, published_by TEXT);
CREATE TABLE IF NOT EXISTS change_sets (
  id TEXT PRIMARY KEY, title TEXT, description TEXT, status TEXT, created_by TEXT, created_at TEXT,
  base_version INTEGER, published_version INTEGER, waiver TEXT, reviews TEXT);
CREATE TABLE IF NOT EXISTS proposals (
  id TEXT PRIMARY KEY, change_set_id TEXT, seq INTEGER, kind TEXT, element_id TEXT,
  before TEXT, after TEXT, changes TEXT, summary TEXT, channel TEXT, author TEXT, evidence TEXT,
  needs_confirmation_by TEXT, status TEXT, reason TEXT, decided_by TEXT, created_at TEXT, conflict TEXT);
CREATE TABLE IF NOT EXISTS certifications (
  kind TEXT, element_id TEXT, aspect TEXT, revision INTEGER, by TEXT, at TEXT, deps TEXT,
  PRIMARY KEY (kind, element_id, aspect));
CREATE TABLE IF NOT EXISTS questions (
  id TEXT PRIMARY KEY, about TEXT, asked_by TEXT, ask_role TEXT, text TEXT, options TEXT, evidence TEXT,
  blocking INTEGER, status TEXT, answer TEXT, answered_by TEXT, change_set_id TEXT, created_at TEXT,
  action TEXT);
CREATE TABLE IF NOT EXISTS corrections (
  id TEXT PRIMARY KEY, reported_by TEXT, question TEXT, trace TEXT, step_index INTEGER, element TEXT,
  category TEXT, observed TEXT, expected TEXT, triage TEXT, change_set_id TEXT, tests_added TEXT,
  status TEXT, created_at TEXT, resolved_version INTEGER, acknowledged INTEGER);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, element TEXT, type TEXT, text TEXT, ref TEXT, author TEXT, created_at TEXT,
  snapshot TEXT);
CREATE TABLE IF NOT EXISTS renames (
  change_set_id TEXT, old_ref TEXT, new_ref TEXT,
  PRIMARY KEY (change_set_id, old_ref));
CREATE TABLE IF NOT EXISTS assistant_runs (
  id TEXT PRIMARY KEY, change_set_id TEXT, author TEXT, domain TEXT, mode TEXT,
  selection TEXT, model TEXT, prompt_digest TEXT, proposals TEXT, questions TEXT, budget TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS proposal_outcomes (
  proposal_id TEXT PRIMARY KEY, decision TEXT, edited INTEGER, reason TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS layouts (
  domain TEXT PRIMARY KEY, positions TEXT NOT NULL, updated_by TEXT, updated_at TEXT);

-- Every lookup by something other than a primary key has an index, so none scans a table that grows with use.
-- Lists are read newest first by rowid, the order rows were added in, which an index on the filtered column
-- keeps within each value. So a page costs its own rows, with or without a filter.
CREATE INDEX IF NOT EXISTS element_history_element ON element_history(kind, id, revision DESC);
CREATE INDEX IF NOT EXISTS element_history_version ON element_history(version, kind, id);
CREATE INDEX IF NOT EXISTS element_history_deleted ON element_history(kind, id, revision) WHERE body IS NULL;
CREATE INDEX IF NOT EXISTS change_sets_by_status ON change_sets(status);
CREATE INDEX IF NOT EXISTS proposals_change_set ON proposals(change_set_id, seq);
CREATE INDEX IF NOT EXISTS questions_by_status ON questions(status);
CREATE INDEX IF NOT EXISTS questions_change_set ON questions(change_set_id);
CREATE INDEX IF NOT EXISTS questions_about ON questions(about);
CREATE INDEX IF NOT EXISTS corrections_by_status ON corrections(status);
CREATE INDEX IF NOT EXISTS corrections_by_reporter ON corrections(reported_by);
CREATE INDEX IF NOT EXISTS corrections_change_set ON corrections(change_set_id, status);
CREATE INDEX IF NOT EXISTS decisions_by_element ON decisions(element);
CREATE INDEX IF NOT EXISTS assistant_runs_domain ON assistant_runs(domain, created_at);
-- Indexes of an earlier layout that sorted by creation time.
DROP INDEX IF EXISTS change_sets_status; DROP INDEX IF EXISTS change_sets_created;
DROP INDEX IF EXISTS questions_status; DROP INDEX IF EXISTS questions_created;
DROP INDEX IF EXISTS corrections_created; DROP INDEX IF EXISTS decisions_element;
DROP INDEX IF EXISTS decisions_created;
"""

# Revision counters in `meta`, raised by triggers on every write to the tables a model is built from, by any
# connection or process. A model read is cached under the counters it was read at (see `published_model`).
COUNTERS = {"elements_revision": ("elements", "versions"), "proposals_revision": ("proposals",)}
SCHEMA += "".join(
    f"CREATE TRIGGER IF NOT EXISTS {table}_{event.lower()}_revision AFTER {event} ON {table} BEGIN "
    f"UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = '{counter}'; END;\n"
    for counter, tables in COUNTERS.items() for table in tables for event in ("INSERT", "UPDATE", "DELETE"))

ROLES = ("business_owner", "developer", "reviewer")
SCHEMA_VERSION = 4  # format of the element bodies stored in this database; migrate.py upgrades older ones


class ConflictError(Exception):
    """A change made from an older version of an object than the draft holds now.

    Each conflict has the path, the value the editor started from (`before`), their value (`after`) and the value
    in the draft (`current`). When `merge_proposal` raised it, a conflict also says where in words (`where`) and
    who made the newer change and when (`changed_by`, `changed_at`), and the message says the same."""

    def __init__(self, conflicts):
        super().__init__(_conflict_message(conflicts))
        self.conflicts = conflicts


def _when(stamp: str | None) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return ""


def _conflict_message(conflicts: list[dict]) -> str:
    if not conflicts or "where" not in conflicts[0]:
        return "Change conflicts with the current draft"
    latest = max(conflicts, key=lambda cf: cf.get("changed_at") or "")
    by = f" by {latest['changed_by']}" if latest.get("changed_by") else ""
    at = f" at {_when(latest.get('changed_at'))}" if _when(latest.get("changed_at")) else ""
    if len(conflicts) == 1:
        head = f"{latest['where']} was changed{by}{at} after you opened it."
    else:
        head = (f"{len(conflicts)} parts of this object were changed after you opened it "
                f"({'; '.join(cf['where'] for cf in conflicts)}), most recently{by}{at}.")
    return head + " Reload to see the current version, then make your edit again."


class PermissionDenied(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"  # 48 bits: a table of millions of rows before two ids meet


def init() -> None:
    with catalog_conn() as c:
        c.executescript(SCHEMA + studio_store.SCHEMA + usage_ledger.SCHEMA)
        if c.execute("SELECT 1 FROM meta WHERE key = 'schema_version'").fetchone() is None:
            # A database from before versioning holds format 1 bodies; an empty one starts current.
            existing = c.execute("SELECT 1 FROM element_history LIMIT 1").fetchone() is not None
            c.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                      ("1" if existing else str(SCHEMA_VERSION),))
        # The counters the triggers raise, and an identity that tells this database from one that replaces it.
        c.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('catalog_id', lower(hex(randomblob(8))))")
        c.executemany("INSERT OR IGNORE INTO meta (key, value) VALUES (?, '0')", [(k,) for k in COUNTERS])


def schema_version() -> int:
    with catalog_conn() as c:
        row = c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row[0]) if row else SCHEMA_VERSION


def get_layout(domain: str) -> dict:
    """Diagram positions for a domain's model view. Presentation only: not part of the semantic objects."""
    with catalog_conn() as c:
        row = c.execute("SELECT positions, updated_by, updated_at FROM layouts WHERE domain = ?", (domain,)).fetchone()
    if not row:
        return {"domain": domain, "positions": {}, "updated_by": None, "updated_at": None}
    return {"domain": domain, "positions": json.loads(row[0]), "updated_by": row[1], "updated_at": row[2]}


def put_layout(domain: str, positions: dict, author: str) -> dict:
    with catalog_conn() as c:
        c.execute("""INSERT INTO layouts (domain, positions, updated_by, updated_at) VALUES (?, ?, ?, ?)
                     ON CONFLICT(domain) DO UPDATE SET positions = excluded.positions,
                     updated_by = excluded.updated_by, updated_at = excluded.updated_at""",
                  (domain, json.dumps(positions, sort_keys=True), author, now()))
    return get_layout(domain)


class OutdatedCatalog(RuntimeError):
    pass


def require_current() -> None:
    """Refuse to serve a catalog stored in an older format; `catalog migrate` upgrades it."""
    found = schema_version()
    if found < SCHEMA_VERSION:
        raise OutdatedCatalog(f"The catalog database uses object format {found}; this version needs format "
                              f"{SCHEMA_VERSION}. Back up the data directory and run `catalog migrate`.")


def _j(v):
    return json.dumps(v) if v is not None else None


def _uj(v):
    return json.loads(v) if v is not None else None


# ---------------------------------------------------------------- published model

def published_version() -> int:
    with catalog_conn() as c:
        row = c.execute("SELECT MAX(version) FROM versions").fetchone()
    return row[0] or 0


# Models as last read, by the revision counters they were read at. Reading one costs a query and a parse of every
# body, and most requests ask for the same model several times, so a read at unchanged counters is served from
# here. An entry holds the parsed model, which only this module reads and never changes or hands out, and its
# bytes, from which each caller gets a model of its own to change as it likes.
MODEL_CACHE_SIZE = 8
_models: dict[tuple, dict] = {}
_models_lock = threading.Lock()


def _revisions(c) -> tuple[str, int, int] | None:
    """(catalog identity, elements revision, proposals revision) as this connection sees them, or None for a
    database `init` has not prepared."""
    found = dict(c.execute("SELECT key, value FROM meta WHERE key IN ('catalog_id', 'elements_revision', "
                           "'proposals_revision')").fetchall())
    if len(found) < 3:
        return None
    return found["catalog_id"], int(found["elements_revision"]), int(found["proposals_revision"])


def _slot(key: tuple) -> tuple:
    """What a key is a reading of, without the counters: the published model, or one change set's draft."""
    return (key[0], *key[4:]) if key[0] == "draft" else (key[0],)


def _cached(key: tuple | None) -> dict | None:
    """The entry kept for `key`: from this transaction's own cache first, then from committed reads."""
    if key is None:
        return None
    held = (transaction_cache() or {}).get(_slot(key))
    if held is not None and held[0] == key:
        return held[1]
    with _models_lock:
        entry = _models.pop(key, None)
        if entry is not None:
            _models[key] = entry  # most recently used last
    return entry


def _keep(key: tuple | None, value: dict) -> dict:
    """Remember `value` for `key`. Inside a transaction it stays with the transaction, which keeps one reading
    of each model: its counters may be rolled back and reached again by a different change."""
    entry = {"value": value, "bytes": None}
    if key is None:
        return entry
    local = transaction_cache()
    if local is not None:
        local[_slot(key)] = (key, entry)
        return entry
    with _models_lock:
        _models[key] = entry
        while len(_models) > MODEL_CACHE_SIZE:
            _models.pop(next(iter(_models)))
    return entry


def _own(entry: dict) -> dict:
    """A copy of an entry's model that belongs to the caller. Unmarshalling kept bytes costs a fifth of a deep
    copy, and the bytes cannot be changed by anyone."""
    if entry["bytes"] is None:
        try:
            entry["bytes"] = marshal.dumps(entry["value"])
        except ValueError:  # a value JSON would not have produced
            return copy.deepcopy(entry["value"])
    return marshal.loads(entry["bytes"])


def _one_snapshot(c) -> None:
    """Make the statements that follow on this connection read one committed state, so the counters a model is
    kept under are the ones its rows were read at. Inside `catalog_transaction` that already holds."""
    if not c.in_transaction:
        c.execute("BEGIN")


def _published(c, found: tuple | None) -> dict:
    """The entry of the published model as `c` sees it. Its value is shared: read it, never change it."""
    key = ("published", found[0], found[1]) if found else None
    entry = _cached(key)
    if entry is None:
        elements: dict[str, dict[str, dict]] = {}
        for r in c.execute("SELECT kind, id, body FROM elements"):
            elements.setdefault(r["kind"], {})[r["id"]] = json.loads(r["body"])
        version = c.execute("SELECT MAX(version) FROM versions").fetchone()[0] or 0
        entry = _keep(key, {"elements": elements, "version": version})
    return entry


def published_model() -> Model:
    with catalog_conn() as c:
        _one_snapshot(c)
        entry = _published(c, _revisions(c))
    kept = _own(entry)
    return Model(kept["elements"], kept["version"])


def _published_view() -> Model:
    """The published model over shared bodies, for this module's own reads. Nothing reached through it may be
    changed or returned to a caller."""
    with catalog_conn() as c:
        _one_snapshot(c)
        kept = _published(c, _revisions(c))["value"]
    return Model(kept["elements"], kept["version"])


def element_revisions() -> dict[tuple[str, str], int]:
    with catalog_conn() as c:
        return {(r["kind"], r["id"]): r["revision"] for r in c.execute("SELECT kind, id, revision FROM elements")}


def model_at_version(version: int) -> Model:
    with catalog_conn() as c:
        rows = c.execute(
            """SELECT h.kind, h.id, h.body FROM element_history h
               JOIN (SELECT kind, id, MAX(version) v FROM element_history WHERE version <= ? GROUP BY kind, id) x
               ON h.kind = x.kind AND h.id = x.id AND h.version = x.v""",
            (version,),
        ).fetchall()
    m = Model(version=version)
    for r in rows:
        if r["body"] is not None:
            m.put(r["kind"], r["id"], json.loads(r["body"]))
    return m


# ---------------------------------------------------------------- pages of the lists that grow with use

PAGE_SIZE, PAGE_MAX = 50, 200


def _cursor(position: int) -> str:
    """Where a page ended, for the caller to hand back. Callers treat it as opaque."""
    return base64.urlsafe_b64encode(str(position).encode()).decode().rstrip("=")


def _position(cursor: str | None) -> int | None:
    if not cursor:
        return None
    try:
        return int(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, binascii.Error):
        raise ValueError("Unknown page cursor") from None


def _page(c, table: str, where: list[str], args: list, limit: int | None, cursor: str | None, *,
          key: str = "rowid", columns: str = "*") -> tuple[list, str | None, int]:
    """One page of a table's rows that match `where`, newest first: (rows, cursor of the next page or None, how
    many match in all). Rows are read by position after the cursor, not by offset, so a page costs its own rows
    however deep it is, and rows added while someone pages never shift or repeat one. `key` rises with every
    row added: rowid, or an element's revision."""
    limit = max(1, min(int(limit or PAGE_SIZE), PAGE_MAX))
    matching = " AND ".join(f"({w})" for w in where) or "1=1"
    total = c.execute(f"SELECT COUNT(*) FROM {table} WHERE {matching}", args).fetchone()[0]
    position = _position(cursor)
    if position is not None:
        matching, args = f"{matching} AND {key} < ?", [*args, position]
    rows = c.execute(f"SELECT {key} AS _position, {columns} FROM {table} WHERE {matching} "
                     f"ORDER BY {key} DESC LIMIT ?", [*args, limit + 1]).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    return rows, _cursor(rows[-1]["_position"]) if more else None, total


def _under(column: str, ref: str) -> tuple[str, list]:
    """SQL and binds for rows about `ref` or anything nested under it ("ref/..."), as a range an index serves."""
    return f"{column} = ? OR ({column} >= ? AND {column} < ?)", [ref, ref + "/", ref + "0"]


def page_history(kind: str, eid: str, limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of an element's published revisions, newest first, without their bodies: {items, next, total}."""
    with catalog_conn() as c:
        rows, following, total = _page(
            c, "element_history", ["kind = ? AND id = ?"], [kind, eid], limit, cursor, key="revision",
            columns="kind, id, revision, version, change_set_id, changed_at, changed_by")
    items = [{k: r[k] for k in r.keys() if k != "_position"} | {"body": None} for r in rows]
    return {"items": items, "next": following, "total": total}


def element_history(kind: str, eid: str, limit: int = PAGE_SIZE) -> list[dict]:
    """An element's latest published revisions. `page_history` reads further."""
    return page_history(kind, eid, limit)["items"]


def page_versions(limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of published versions, newest first: {items, next, total}."""
    with catalog_conn() as c:
        rows, following, total = _page(c, "versions", [], [], limit, cursor, key="version")
    return {"items": [{k: r[k] for k in r.keys() if k != "_position"} for r in rows], "next": following,
            "total": total}


def versions(limit: int = PAGE_MAX) -> list[dict]:
    """The newest published versions, at most a page of them. `page_versions` reads further."""
    return page_versions(limit)["items"]


# ---------------------------------------------------------------- change sets

# A change set's id is read and typed by people, so it stays short while a short one is free. Five characters
# meet an id already taken about once in ten at 100,000 change sets; the next attempts are longer.
CHANGE_SET_ID_CHARS = (5, 8, 12, 16)


def create_change_set(title: str, user: str, description: str = "") -> dict:
    cs = {
        "id": None,
        "title": title or "Untitled change",
        "description": description,
        "status": "open",
        "created_by": user,
        "created_at": now(),
        "base_version": published_version(),
        "published_version": None,
        "waiver": None,
        "reviews": "[]",
    }
    with catalog_conn() as c:
        for chars in CHANGE_SET_ID_CHARS:
            cs["id"] = f"CS-{uuid.uuid4().hex[:chars].upper()}"
            taken = c.execute(
                "INSERT INTO change_sets VALUES (:id,:title,:description,:status,:created_by,:created_at,"
                ":base_version,:published_version,:waiver,:reviews) ON CONFLICT (id) DO NOTHING",
                cs,
            ).rowcount == 0
            if not taken:
                break
        else:
            raise RuntimeError("No free change set id")
    return get_change_set(cs["id"])


def get_change_set(cs_id: str) -> dict | None:
    with catalog_conn() as c:
        r = c.execute("SELECT * FROM change_sets WHERE id = ?", (cs_id,)).fetchone()
        if not r:
            return None
        counts = {
            row["status"]: row["n"]
            for row in c.execute(
                "SELECT status, COUNT(*) n FROM proposals WHERE change_set_id = ? GROUP BY status", (cs_id,)
            )
        }
    d = dict(r)
    d["reviews"] = _uj(d["reviews"]) or []
    return {**d, "counts": counts}


def page_change_sets(status: str | tuple[str, ...] | None = None, exclude: tuple[str, ...] = (),
                     limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of change sets, newest first, each with its proposal counts by status: {items, next, total}.
    `status` keeps one status or several and `exclude` leaves statuses out."""
    where, args = [], []
    if status:
        keep = (status,) if isinstance(status, str) else tuple(status)
        where.append(f"status IN ({','.join('?' * len(keep))})")
        args.extend(keep)
    if exclude:
        where.append(f"status NOT IN ({','.join('?' * len(exclude))})")
        args.extend(exclude)
    with catalog_conn() as c:
        rows, following, total = _page(c, "change_sets", where, args, limit, cursor)
        counts: dict[str, dict] = {r["id"]: {} for r in rows}
        if rows:
            for r in c.execute(f"SELECT change_set_id, status, COUNT(*) n FROM proposals WHERE change_set_id IN "
                               f"({','.join('?' * len(rows))}) GROUP BY change_set_id, status", list(counts)):
                counts[r["change_set_id"]][r["status"]] = r["n"]
    items = []
    for r in rows:
        d = dict(r)
        d.pop("_position")
        d["reviews"] = _uj(d["reviews"]) or []
        items.append({**d, "counts": counts[d["id"]]})
    return {"items": items, "next": following, "total": total}


def list_change_sets(status: str | None = None, limit: int = PAGE_MAX) -> list[dict]:
    """The newest change sets, at most a page of them. `page_change_sets` reads further."""
    return page_change_sets(status, limit=limit)["items"]


def update_change_set(cs_id: str, **fields) -> None:
    studio_store.guard(cs_id)
    with catalog_conn() as c:
        for k, v in fields.items():
            c.execute(f"UPDATE change_sets SET {k} = ? WHERE id = ?", (v, cs_id))
    if fields.keys() - {"reviews", "title", "description"}:
        changed(change_set=cs_id)


def review_change_set(cs_id: str, user: str, role: str, decision: str, note: str = "") -> dict:
    """Record an approval or a request for changes; the latest review per person counts."""
    if decision not in ("approve", "request_changes"):
        raise ValueError("decision must be approve or request_changes")
    studio_store.guard(cs_id)
    cs = get_change_set(cs_id)
    if not cs or cs["status"] != "open":
        raise ValueError(f"Change set {cs_id} is not open")
    # The latest review per person counts; abandon and reopen entries stay as the change set's own log.
    reviews = [r for r in cs["reviews"] if r["by"] != user or r["decision"] not in ("approve", "request_changes")]
    reviews.append({"by": user, "role": role, "decision": decision, "note": note, "at": now()})
    update_change_set(cs_id, reviews=json.dumps(reviews))
    return get_change_set(cs_id)


def _move_change_set(cs_id: str, user: str, role: str, frm: str, to: str, decision: str, note: str) -> dict:
    studio_store.guard(cs_id)
    with catalog_transaction(), catalog_conn() as c:
        row = c.execute("SELECT status, reviews FROM change_sets WHERE id = ?", (cs_id,)).fetchone()
        if not row:
            raise KeyError(f"Change set {cs_id} not found")
        if row["status"] != frm:
            raise ValueError(f"Change set {cs_id} is {row['status']}, not {frm}")
        log = (_uj(row["reviews"]) or []) + [{"by": user, "role": role, "decision": decision, "note": note, "at": now()}]
        c.execute("UPDATE change_sets SET status = ?, reviews = ? WHERE id = ?", (to, json.dumps(log), cs_id))
        changed(change_set=cs_id)
    return get_change_set(cs_id)


def abandon_change_set(cs_id: str, user: str, role: str, reason: str = "") -> dict:
    """Set an open change set aside. Nothing is removed: it can be reopened, and its proposals stay readable."""
    return _move_change_set(cs_id, user, role, "open", "abandoned", "abandon", reason.strip())


def reopen_change_set(cs_id: str, user: str, role: str) -> dict:
    return _move_change_set(cs_id, user, role, "abandoned", "open", "reopen", "")


def _load_proposal(row) -> dict:
    d = dict(row)
    for k in ("before", "after", "changes", "evidence", "conflict"):
        d[k] = _uj(d[k])
    return d


def _proposal_rows(cs_id: str) -> list[dict]:
    with catalog_conn() as c:
        rows = c.execute("SELECT * FROM proposals WHERE change_set_id = ? ORDER BY seq", (cs_id,)).fetchall()
    return [_load_proposal(r) for r in rows]


def draft_model(cs_id: str | None, until: str | None = None) -> tuple[Model, list[dict]]:
    """Published model with every live proposal of the change set applied in order (optionally only those
    before proposal `until`). Rejected proposals and unresolved conflicts are not part of the draft."""
    if not cs_id:
        return published_model(), []
    kept = _own(_draft(cs_id, until)[0])
    return Model(kept["elements"], None), kept["conflicts"]


def _draft(cs_id: str, until: str | None = None) -> tuple[dict, tuple | None]:
    """The entry of a change set's draft (its elements and replay conflicts) and the key it was read at. Its
    value is shared: read it, never change it."""
    with catalog_conn() as c:
        _one_snapshot(c)
        found = _revisions(c)
        key = ("draft", *found, cs_id, until) if found else None
        entry = _cached(key)
        if entry is None:
            m = Model(_published(c, found)["value"]["elements"])  # its own index over the shared bodies
            conflicts = []
            # Only what replaying needs: a proposal's before and after bodies stay in the database.
            for p in c.execute("SELECT id, status, kind, element_id, changes FROM proposals "
                               "WHERE change_set_id = ? ORDER BY seq", (cs_id,)):
                if p["id"] == until:
                    break
                if p["status"] in ("rejected", "conflict"):
                    continue
                new, conf = apply(m.get(p["kind"], p["element_id"]), _uj(p["changes"]))
                if conf:
                    conflicts.append({"proposal": p["id"], "conflicts": conf})
                m.put(p["kind"], p["element_id"], new)
            entry = _keep(key, {"elements": m.elements, "conflicts": conflicts})
    return entry, key


def _extend_draft(cs_id: str, entry: dict, key: tuple | None, inserted: int, kind: str, element_id: str,
                  changes: list[dict] | None) -> None:
    """Keep the draft that follows `before` once this caller has added `inserted` proposals to it, so the next
    read does not replay the change set again: a bulk of N proposals then costs N steps, not N squared. Only when
    the counters show nothing but those inserts happened since `before` was read."""
    if key is None or not inserted:
        return
    with catalog_conn() as c:
        found = _revisions(c)
    if not found or found[:2] != key[1:3] or found[2] != key[3] + inserted:
        return
    before = entry["value"]
    elements = {k: dict(v) for k, v in before["elements"].items()}
    if changes:  # the step a replay of the change set would take for this proposal, so both give the same draft
        body, conflicts = apply(elements.get(kind, {}).get(element_id), changes)
        if conflicts:
            return
        if body is None:
            elements.get(kind, {}).pop(element_id, None)
        else:
            elements.setdefault(kind, {})[element_id] = body
    _keep(("draft", *found, cs_id, None), {"elements": elements, "conflicts": before["conflicts"]})


def get_model(cs_id: str | None) -> Model:
    return draft_model(cs_id)[0] if cs_id else published_model()


def element_ref(kind: str, element_id: str, path: list | None = None) -> str:
    ref = f"{kind}:{element_id}"
    if path and len(path) >= 2 and path[0] in refs.SUB_KINDS and isinstance(path[1], dict):
        ref += f"/{path[0]}/{path[1]['id']}"
    return ref


def _insert_proposal(cs_id: str, kind: str, element_id: str, current: dict | None, new_after: dict | None,
                     changes: list[dict], *, summary: str | None, channel: str, author: str, evidence: list | None,
                     needs_confirmation_by: str | None, status: str = "pending", conflict: dict | None = None) -> dict:
    if not summary:
        descs = [describe_change(kind, current, new_after, ch) for ch in changes]
        summary = "; ".join(descs[:3]) + (f" (+{len(descs) - 3} more)" if len(descs) > 3 else "")
    with catalog_conn() as c:
        seq = (c.execute("SELECT MAX(seq) FROM proposals WHERE change_set_id = ?", (cs_id,)).fetchone()[0] or 0) + 1
        p = {
            "id": new_id("P"),
            "change_set_id": cs_id,
            "seq": seq,
            "kind": kind,
            "element_id": element_id,
            "before": _j(current),
            "after": _j(new_after),
            "changes": _j(changes),
            "summary": summary,
            "channel": channel,
            "author": author,
            "evidence": _j(evidence or []),
            "needs_confirmation_by": needs_confirmation_by,
            "status": status,
            "reason": None,
            "decided_by": None,
            "created_at": now(),
            "conflict": _j(conflict),
        }
        c.execute(
            "INSERT INTO proposals VALUES (:id,:change_set_id,:seq,:kind,:element_id,:before,:after,:changes,"
            ":summary,:channel,:author,:evidence,:needs_confirmation_by,:status,:reason,:decided_by,:created_at,"
            ":conflict)",
            p,
        )
    changed(change_set=cs_id)
    return get_proposal(p["id"])


def merge_proposal(
    cs_id: str,
    kind: str,
    element_id: str,
    *,
    after: dict | None = None,
    base: dict | None = None,
    use_base: bool = False,
    changes: list[dict] | None = None,
    summary: str | None = None,
    channel: str = "ui",
    author: str = "unknown",
    evidence: list | None = None,
    needs_confirmation_by: str | None = None,
    allow_conflicts: bool = True,
) -> tuple[dict | None, list[dict]]:
    """Record a proposal. The change is expressed relative to `base` (if use_base) or the current draft,
    then re-applied onto the current draft so unrelated concurrent edits are preserved (three-way merge).

    Changes whose base value differs from the current draft are conflicts: each becomes its own proposal
    with status "conflict", kept out of the draft until someone chooses between theirs and current.
    Returns (proposal for the clean changes or None, conflict proposals)."""
    if kind not in KIND_MODELS:
        raise ValueError(f"Unknown object kind {kind!r}")
    studio_store.guard(cs_id)
    cs = get_change_set(cs_id)
    if not cs or cs["status"] != "open":
        raise ValueError(f"Change set {cs_id} is not open")
    state, state_key = _draft(cs_id)
    current = state["value"]["elements"].get(kind, {}).get(element_id)  # shared: read only, as diff and apply do
    if changes is None:
        changes = diff(base if use_base else current, after)
    new_after, conflicts = apply(current, changes)
    if conflicts and not allow_conflicts:
        raise ConflictError(copy.deepcopy([cf | {"where": where(kind, current or after, cf["path"])}
                                           | _who_changed(cs_id, kind, element_id, cf["path"]) for cf in conflicts]))
    if new_after is not None:
        new_after = normalize(kind, new_after)
    clean = diff(current, new_after)
    common = dict(channel=channel, author=author, evidence=evidence, needs_confirmation_by=needs_confirmation_by)
    proposal = None
    if clean:
        proposal = _insert_proposal(cs_id, kind, element_id, current, new_after, clean, summary=summary, **common)
    conflict_proposals = []
    for cf in conflicts:
        rebased = {"path": cf["path"], "before": cf["current"], "after": cf["after"]}
        try:
            theirs_doc = set_at(new_after, cf["path"], cf["after"]) if cf["path"] else cf["after"]
            resolvable = True
        except KeyError:
            theirs_doc, resolvable = new_after, False
        desc = describe_change(kind, new_after, theirs_doc, rebased)
        conflict_proposals.append(_insert_proposal(
            cs_id, kind, element_id, new_after, theirs_doc, [rebased], summary=f"Conflict — {desc}",
            status="conflict", **common,
            conflict={"path": cf["path"], "base": cf["before"], "theirs": cf["after"], "current": cf["current"],
                      "base_version": cs["base_version"], "resolvable": resolvable}))
    _extend_draft(cs_id, state, state_key, bool(proposal) + len(conflict_proposals), kind, element_id,
                  clean if proposal else None)
    return proposal, conflict_proposals


def _who_changed(cs_id: str, kind: str, element_id: str, path: list) -> dict:
    """Who last changed `path` of an element: the latest live proposal of the change set that touches it,
    otherwise whoever published the element's current revision."""
    def touches(other: list) -> bool:
        n = min(len(other), len(path))
        return other[:n] == path[:n]
    for p in reversed(_proposal_rows(cs_id)):
        if (p["kind"], p["element_id"]) == (kind, element_id) and p["status"] not in ("rejected", "conflict") \
                and any(touches(ch["path"]) for ch in p["changes"]):
            return {"changed_by": p["author"], "changed_at": p["created_at"]}
    with catalog_conn() as c:
        row = c.execute("SELECT updated_by, updated_at FROM elements WHERE kind = ? AND id = ?",
                        (kind, element_id)).fetchone()
    return {"changed_by": row["updated_by"], "changed_at": row["updated_at"]} if row else {
        "changed_by": None, "changed_at": None}


def add_proposal(cs_id: str, kind: str, element_id: str, **kwargs) -> dict | None:
    """Like merge_proposal, but a conflict is an error (used by channels that always edit the current draft)."""
    kwargs.setdefault("allow_conflicts", False)
    return merge_proposal(cs_id, kind, element_id, **kwargs)[0]


def resolve_conflict(pid: str, choice: str, user: str) -> dict:
    """Choose between the proposed value ("theirs") and the value the model has now ("current")."""
    if choice not in ("theirs", "current"):
        raise ValueError("choice must be theirs or current")
    p = get_proposal(pid)
    if not p:
        raise ValueError("Proposal not found")
    studio_store.guard(p["change_set_id"])
    if p["status"] == "conflict":
        if choice == "theirs" and not p["conflict"].get("resolvable", True):
            raise ValueError("The element this change applies to no longer exists; keep the current state")
        status, reason = ("pending", None) if choice == "theirs" else ("rejected", "Conflict: kept the current value")
        with catalog_conn() as c:
            c.execute("UPDATE proposals SET status = ?, reason = ?, decided_by = ? WHERE id = ?",
                      (status, reason, user if choice == "current" else None, pid))
    else:
        # a live proposal whose base moved underneath it (e.g. another change set was published meanwhile)
        before_model, _ = draft_model(p["change_set_id"], until=pid)
        current = before_model.get(p["kind"], p["element_id"])
        _, conflicts = apply(current, p["changes"])
        keys = [json.dumps(c["path"]) for c in conflicts]
        changes = []
        for ch in p["changes"]:
            if json.dumps(ch["path"]) in keys:
                if choice == "current":
                    continue
                ch = {**ch, "before": get_at(current, ch["path"]) if ch["path"] else current}
            changes.append(ch)
        new_after, left = apply(current, changes)
        if left:
            raise ConflictError(left)
        changes = diff(current, new_after)
        with catalog_conn() as c:
            if changes:
                c.execute("UPDATE proposals SET before = ?, after = ?, changes = ? WHERE id = ?",
                          (_j(current), _j(new_after), _j(changes), pid))
            else:
                c.execute("UPDATE proposals SET status = 'rejected', reason = ?, decided_by = ? WHERE id = ?",
                          ("Conflict: kept the current value", user, pid))
    changed(change_set=p["change_set_id"])
    for ref in p["refs"]:
        add_decision(ref, "conflict", f"Conflict resolved by {user}: "
                     + ("used the proposed value" if choice == "theirs" else "kept the current value")
                     + f" — {p['summary']}", ref=pid, author=user)
    return get_proposal(pid)


def get_proposal(pid: str) -> dict | None:
    with catalog_conn() as c:
        r = c.execute("SELECT * FROM proposals WHERE id = ?", (pid,)).fetchone()
    if not r:
        return None
    return _describe_proposal(_load_proposal(r))


def _describe_proposal(p: dict) -> dict:
    p["descriptions"] = [describe_change(p["kind"], p["before"], p["after"], ch) for ch in p["changes"]]
    p["refs"] = sorted({element_ref(p["kind"], p["element_id"], ch["path"]) for ch in p["changes"]})
    return p


def list_proposals(cs_id: str) -> list[dict]:
    return [_describe_proposal(p) for p in _proposal_rows(cs_id)]


def decide_proposal(pid: str, decision: str, user: str, role: str, reason: str = "") -> dict:
    p = get_proposal(pid)
    if not p:
        raise ValueError("Proposal not found")
    studio_store.guard(p["change_set_id"])
    cs = get_change_set(p["change_set_id"])
    if not cs or cs["status"] != "open":
        raise ValueError("Only proposals in an open change set can be reviewed")
    if decision not in ("accept", "reject", "reopen"):
        raise ValueError("Decision must be accept, reject or reopen")
    if p["status"] == "conflict":
        raise ValueError("Resolve the conflict first (use the proposed value or keep the current one)")
    need = p["needs_confirmation_by"]
    if decision == "accept" and need and role not in (need, "reviewer"):
        raise PermissionDenied(f"This proposal needs confirmation by a {need.replace('_', ' ')}")
    status = {"accept": "accepted", "reject": "rejected", "reopen": "pending"}[decision]
    draft = get_model(p["change_set_id"]).get(p["kind"], p["element_id"])
    edited = decision == "accept" and any(get_at(draft, ch["path"]) != ch["after"] for ch in p["changes"])
    with catalog_conn() as c:
        c.execute(
            "UPDATE proposals SET status = ?, reason = ?, decided_by = ? WHERE id = ?",
            (status, reason or None, user, pid),
        )
        c.execute("INSERT OR REPLACE INTO proposal_outcomes VALUES (?,?,?,?,?)",
                  (pid, decision, int(edited), reason or None, now()))
    changed(change_set=p["change_set_id"])
    if decision == "reject":
        for ref in p["refs"]:
            add_decision(ref, "rejected", f"Rejected proposal: {p['summary']}" + (f" — reason: {reason}" if reason else ""),
                         ref=pid, author=user)
    return get_proposal(pid)


def record_assistant_run(*, cs_id: str | None, author: str, domain: str | None, mode: str, selection: dict | None,
                         model: str, prompt_digest: str, proposals: list[str], questions: list[str], budget: dict,
                         run_id: str | None = None) -> str:
    run_id = run_id or new_id("RUN")
    with catalog_conn() as c:
        c.execute("INSERT INTO assistant_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, cs_id, author, domain, mode, _j(selection), model, prompt_digest,
                   _j(proposals), _j(questions), _j(budget), now()))
    return run_id


def assistant_metrics(domain: str | None = None) -> dict:
    """Current review outcomes, grouped by assistant mode and proposal kind; pending is not rejection."""
    with catalog_conn() as c:
        runs = c.execute("SELECT * FROM assistant_runs" + (" WHERE domain = ?" if domain else ""),
                         (domain,) if domain else ()).fetchall()
        outcomes = {r["proposal_id"]: dict(r) for r in c.execute("SELECT * FROM proposal_outcomes")}
        proposals = {r["id"]: dict(r) for r in c.execute("SELECT id, status, kind, reason FROM proposals")}
        questions = {r["id"]: r["status"] for r in c.execute("SELECT id, status FROM questions")}
    groups = {}
    question_counts = {"open": 0, "answered": 0, "abandoned": 0}
    seen_proposals, seen_questions = set(), set()
    for run in runs:
        for pid in _uj(run["proposals"]) or []:
            if pid in seen_proposals or pid not in proposals:
                continue
            seen_proposals.add(pid)
            p = proposals[pid]
            group = groups.setdefault((run["mode"], p["kind"]), {
                "mode": run["mode"], "kind": p["kind"], "total": 0, "accepted": 0, "rejected": 0,
                "pending": 0, "conflict": 0, "edited_before_accept": 0, "rejection_reasons": []})
            group["total"] += 1
            group[p["status"]] += 1
            if p["status"] == "accepted" and outcomes.get(pid, {}).get("edited"):
                group["edited_before_accept"] += 1
            if p["status"] == "rejected" and p["reason"]:
                group["rejection_reasons"].append(p["reason"])
        for qid in _uj(run["questions"]) or []:
            if qid not in seen_questions and qid in questions:
                seen_questions.add(qid)
                question_counts[questions[qid]] = question_counts.get(questions[qid], 0) + 1
    for group in groups.values():
        reviewed = group["accepted"] + group["rejected"]
        group["acceptance_rate"] = group["accepted"] / reviewed if reviewed else None
        group["edit_before_accept_rate"] = group["edited_before_accept"] / group["accepted"] if group["accepted"] else None
    return {"runs": len(runs), "proposals": sorted(groups.values(), key=lambda g: (g["mode"], g["kind"])),
            "questions": question_counts, "blocked_context_runs": sum(bool((_uj(r["budget"]) or {}).get("blocked")) for r in runs)}


def publish_change_set(cs_id: str, user: str, waiver: str | None = None) -> int:
    with catalog_transaction():
        return _publish_change_set(cs_id, user, waiver)


def _publish_change_set(cs_id: str, user: str, waiver: str | None) -> int:
    studio_store.guard_publish(cs_id)
    cs = get_change_set(cs_id)
    if not cs or cs["status"] != "open":
        raise ValueError(f"Change set {cs_id} is not open")
    proposals = list_proposals(cs_id)
    pending = [p for p in proposals if p["status"] in ("pending", "conflict")]
    if pending:
        raise ValueError(f"{len(pending)} proposal(s) are still pending or in conflict")
    accepted = [p for p in proposals if p["status"] == "accepted"]
    if not accepted:
        raise ValueError("Nothing accepted to publish")
    m = published_model()
    before = m.copy()
    touched: dict[tuple[str, str], list[dict]] = {}
    for p in accepted:
        current = m.get(p["kind"], p["element_id"])
        new, conflicts = apply(current, p["changes"])
        if conflicts:
            raise ConflictError(conflicts)
        m.put(p["kind"], p["element_id"], new)
        touched.setdefault((p["kind"], p["element_id"]), []).extend(p["changes"])
    renamed, mappings = _published_renames(cs_id, before, m)
    version = published_version() + 1
    ts = now()
    with catalog_conn() as c:
        moved_certifications = _move_rename_records(c, before, renamed, mappings) if mappings else set()
        for (kind, eid), changes in touched.items():
            body = m.get(kind, eid)
            row = c.execute("SELECT revision FROM elements WHERE kind = ? AND id = ?", (kind, eid)).fetchone()
            rev = (row["revision"] if row else 0) + 1
            if body is None:
                c.execute("DELETE FROM elements WHERE kind = ? AND id = ?", (kind, eid))
            else:
                c.execute(
                    "INSERT OR REPLACE INTO elements VALUES (?,?,?,?,?,?,?)",
                    (kind, eid, json.dumps(body), rev, version, ts, user),
                )
            c.execute(
                "INSERT INTO element_history VALUES (?,?,?,?,?,?,?,?)",
                (kind, eid, rev, version, _j(body), cs_id, ts, user),
            )
            # Compare against the same model with only the confirmed ID changes applied.
            # A rename does not revoke approval; edits made alongside it still do.
            for ch in diff(renamed.get(kind, eid), body):
                ref, aspects, cascade = refs.change_targets(kind, eid, ch["path"])
                target = ref.split(":", 1)[1]
                for aspect in aspects:
                    c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                              (kind, target, aspect))
                if cascade:
                    c.execute("DELETE FROM certifications WHERE kind = ? AND element_id LIKE ?",
                              (kind, target + "/%"))
        for ref in moved_certifications:
            kind, _, element_id = ref.partition(":")
            row = c.execute("SELECT revision FROM elements WHERE kind = ? AND id = ?",
                            (kind, element_id.split("/")[0])).fetchone()
            if row:
                c.execute("UPDATE certifications SET revision = ? WHERE kind = ? AND element_id = ?",
                          (row["revision"], kind, element_id))
        c.execute("INSERT INTO versions VALUES (?,?,?,?,?)", (version, cs_id, cs["title"], ts, user))
        c.execute(
            "UPDATE change_sets SET status = 'published', published_version = ?, waiver = ? WHERE id = ?",
            (version, waiver, cs_id),
        )
    changed(published=version)
    for p in accepted:
        for ref in p["refs"]:
            text = f"v{version} ({cs['title']}): {p['summary']}"
            if cs.get("description"):
                text += f" — why: {cs['description']}"
            add_decision(_map_ref(ref, mappings), "published", text, ref=cs_id, author=user)
    return version


def record_rename(cs_id: str, old_ref: str, new_ref: str) -> None:
    studio_store.guard(cs_id)
    cs = get_change_set(cs_id)
    if not cs or cs["status"] != "open":
        raise ValueError(f"Change set {cs_id} is not open")
    with catalog_conn() as c:
        c.execute("INSERT OR REPLACE INTO renames VALUES (?,?,?)", (cs_id, old_ref, new_ref))


def _map_ref(ref: str, mappings: list[tuple[str, str]]) -> str:
    for old, new in mappings:
        ref = rename.renamed_ref(ref, old, new)
    return ref


def _published_renames(cs_id: str, before: Model, after: Model) -> tuple[Model, list[tuple[str, str]]]:
    """Only confirmed renames whose final destination survived review may move governance records."""
    with catalog_conn() as c:
        rows = c.execute("SELECT old_ref, new_ref FROM renames WHERE change_set_id = ? ORDER BY rowid",
                         (cs_id,)).fetchall()
    candidates = [(r["old_ref"], r["new_ref"]) for r in rows]
    expected = before.copy()
    applied = []
    for index, (old, new) in enumerate(candidates):
        final = _map_ref(new, candidates[index + 1:])
        if (refs.body_of(expected, old) is None or refs.body_of(after, old) is not None
                or refs.body_of(after, final) is None):
            continue
        new_id = refs.parse(new)[3] or refs.parse(new)[1]
        expected = rename.rewrite(expected, old, new_id)
        applied.append((old, new))
    return expected, applied


def _move_rename_records(c, before: Model, expected: Model, mappings: list[tuple[str, str]]) -> set[str]:
    """Move current pointers atomically with publication; retain authors, dates and historical text.

    Fingerprints are translated only when they matched before the rename, so already stale
    certifications and decisions cannot silently become current again.
    """
    certs = c.execute("SELECT * FROM certifications").fetchall()
    moved = set()
    for row in certs:
        old_ref = refs.make(row["kind"], row["element_id"])
        new_ref = _map_ref(old_ref, mappings)
        if new_ref != old_ref:
            moved.add(new_ref)
        deps = _uj(row["deps"]) or {}
        if not refs.stale_reasons(deps, refs.deps(before, old_ref, row["aspect"])):
            deps = refs.deps(expected, new_ref, row["aspect"])
        kind, _, element_id = new_ref.partition(":")
        c.execute("DELETE FROM certifications WHERE kind = ? AND element_id = ? AND aspect = ?",
                  (row["kind"], row["element_id"], row["aspect"]))
        c.execute("INSERT OR REPLACE INTO certifications VALUES (?,?,?,?,?,?,?)",
                  (kind, element_id, row["aspect"], row["revision"], row["by"], row["at"], _j(deps)))
    for row in c.execute("SELECT id, element, snapshot FROM decisions").fetchall():
        new_ref = _map_ref(row["element"], mappings)
        snapshot = row["snapshot"]
        if snapshot is not None and snapshot == _snapshot(before, row["element"]):
            snapshot = _snapshot(expected, new_ref)
        c.execute("UPDATE decisions SET element = ?, snapshot = ? WHERE id = ?",
                  (new_ref, snapshot, row["id"]))
    for table, column in (("questions", "about"), ("corrections", "element")):
        for row in c.execute(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall():
            new_ref = _map_ref(row[column], mappings)
            if new_ref != row[column]:
                c.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (new_ref, row["id"]))
    return moved


# ---------------------------------------------------------------- certification

ASPECT_ROLE = {"meaning": "business_owner", "contract": "reviewer", "implementation": "developer"}


def certify(kind: str, element_id: str, aspect: str, user: str, role: str) -> None:
    """element_id may address a field or relationship: 'licenses/fields/status'."""
    ref = f"{kind}:{element_id}"
    if aspect not in refs.aspects(ref):
        raise ValueError(f"{aspect} does not apply to {ref}")
    if role not in (ASPECT_ROLE[aspect], "reviewer"):
        raise PermissionDenied(f"{aspect} is certified by a {ASPECT_ROLE[aspect].replace('_', ' ')}")
    model = published_model()
    if refs.body_of(model, ref) is None:
        raise ValueError("Only published elements can be certified")
    rev = element_revisions().get((kind, element_id.split("/")[0]))
    with catalog_conn() as c:
        c.execute("INSERT OR REPLACE INTO certifications VALUES (?,?,?,?,?,?,?)",
                  (kind, element_id, aspect, rev, user, now(), _j(refs.deps(model, ref, aspect))))
    add_decision(ref, "certified", f"{aspect.title()} certified by {user}", author=user)


def certifications(kind: str | None = None, eid: str | None = None) -> dict[str, dict]:
    """{ref: {aspect: {by, at, deps}}}, of everything or of one element and what is nested in it (a range of
    the primary key)."""
    where, args = "", []
    if kind:
        within, args = _under("element_id", eid)
        where, args = f" WHERE kind = ? AND ({within})", [kind, *args]
    with catalog_conn() as c:
        rows = c.execute("SELECT * FROM certifications" + where, args).fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        out.setdefault(f"{r['kind']}:{r['element_id']}", {})[r["aspect"]] = {
            "by": r["by"], "at": r["at"], "deps": _uj(r["deps"]) or {}}
    return out


def certification_status(model: Model, kind: str | None = None, eid: str | None = None) -> dict[str, dict]:
    """Per reference: each applicable aspect (None, or who/when plus what went stale) and an overall state.
    A dataset also counts the state of its `parts`. With `kind` and `eid`: of that element and what is nested
    in it, reading its certifications only."""
    certs = certifications(kind, eid)
    if kind:
        body = model.get(kind, eid)
        listed = refs.element_refs(kind, eid, body) if body is not None else []
    else:
        listed = refs.all_refs(model)
    out = {}
    for ref in listed:
        have = certs.get(ref, {})
        aspects, stale = {}, False
        for a in refs.aspects(ref):
            c = have.get(a)
            if c:
                changed = refs.stale_reasons(c["deps"], refs.deps(model, ref, a))
                aspects[a] = {"by": c["by"], "at": c["at"], "stale": changed}
                stale = stale or bool(changed)
            else:
                aspects[a] = None
        state = "stale" if stale else "certified" if all(aspects.values()) else "uncertified"
        out[ref] = {"aspects": aspects, "state": state}
    parts_of: dict[str, list[dict]] = {}
    for ref, status in out.items():  # one pass, not one scan of every reference per dataset
        base, nested, _ = ref.partition("/")
        if nested:
            parts_of.setdefault(base, []).append(status)
    for base, status in out.items():
        if "/" in base or not base.startswith("dataset:"):
            continue
        parts = parts_of.get(base, [])
        status["parts"] = {"total": len(parts),
                           "certified": sum(p["state"] == "certified" for p in parts),
                           "stale": sum(p["state"] == "stale" for p in parts)}
    return out


# ---------------------------------------------------------------- questions ("needs input from")

ANSWER_TARGETS = {None: ("row_meaning", "description"), "fields": ("description",)}


def create_question(about: str, asked_by: str, ask_role: str, text: str, options=None, evidence=None,
                    blocking: bool = False, change_set_id: str | None = None, action: dict | None = None) -> dict:
    """action says what an answer turns into: {"path": "row_meaning"} sets that attribute of the element the
    question is about; {"type": "value_mapping"} reads "CODE = Business name" pairs into a value mapping."""
    q = {
        "id": new_id("Q"), "about": about, "asked_by": asked_by, "ask_role": ask_role, "text": text,
        "options": _j(options or []), "evidence": _j(evidence or []), "blocking": int(blocking),
        "status": "open", "answer": None, "answered_by": None, "change_set_id": change_set_id, "created_at": now(),
        "action": _j(action),
    }
    with catalog_conn() as c:
        c.execute("INSERT INTO questions VALUES (:id,:about,:asked_by,:ask_role,:text,:options,:evidence,"
                  ":blocking,:status,:answer,:answered_by,:change_set_id,:created_at,:action)", q)
    return get_question(q["id"])


def _question(row) -> dict:
    d = {k: row[k] for k in row.keys() if k != "_position"}
    d["options"], d["evidence"], d["blocking"] = _uj(d["options"]), _uj(d["evidence"]), bool(d["blocking"])
    d["action"] = _uj(d["action"])
    return d


def get_question(qid: str) -> dict | None:
    with catalog_conn() as c:
        r = c.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
    return _question(r) if r else None


def page_questions(status: str | None = None, role: str | None = None, about: str | None = None,
                   limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of questions, newest first: {items, next, total}. `about` keeps the questions about that element
    and about what is nested under it."""
    where, args = [], []
    if status:
        where.append("status = ?")
        args.append(status)
    if role:
        where.append("ask_role = ?")
        args.append(role)
    if about:
        sql, binds = _under("about", about)
        where.append(sql)
        args.extend(binds)
    with catalog_conn() as c:
        rows, following, total = _page(c, "questions", where, args, limit, cursor)
    return {"items": [_question(r) for r in rows], "next": following, "total": total}


def list_questions(status: str | None = None, role: str | None = None, about_prefix: str | None = None,
                   limit: int = PAGE_MAX) -> list[dict]:
    """The newest matching questions, at most a page of them. `page_questions` reads further."""
    return page_questions(status, role, about_prefix, limit)["items"]


def _parse_value_pairs(answer: str) -> list[tuple[str, str]]:
    """'A = Active, T: Terminated' -> [('A', 'Active'), ('T', 'Terminated')]"""
    pairs = []
    for part in re.split(r"[,;\n]+", answer):
        m = re.match(r"\s*([\w&\-/.]+)\s*(?:=|:|->|→|means)\s*(.+?)\s*$", part)
        if m:
            pairs.append((m.group(1), m.group(2)))
    return pairs


def answer_question(qid: str, answer: str, user: str, apply_as: str | None = None) -> dict:
    """Record the answer in the decision log and, when the question says what the answer is for (or the
    answerer chooses via apply_as), turn it into a proposal in the question's change set."""
    q = get_question(qid)
    if not q:
        raise ValueError("Question not found")
    if q["status"] != "open":
        raise ValueError("This question is already closed")
    with catalog_conn() as c:
        c.execute("UPDATE questions SET status = 'answered', answer = ?, answered_by = ? WHERE id = ?",
                  (answer, user, qid))
    add_decision(q["about"], "answer", f"Q: {q['text']} — A ({user}): {answer}", ref=qid, author=user)
    action = q["action"] or ({"path": apply_as} if apply_as else None)
    out = {**get_question(qid), "proposals": [], "change_set_id": None}
    if not action or ":" not in q["about"]:
        return out
    kind, eid, sub, sub_id = refs.parse(q["about"])
    cs = get_change_set(q["change_set_id"]) if q["change_set_id"] else None
    cs_id = cs["id"] if cs and cs["status"] == "open" else create_change_set(f"Answer: {q['text'][:50]}", user)["id"]
    doc = draft_model(cs_id)[0].get(kind, eid)
    if doc is None or (sub and not any(x["name"] == sub_id for x in doc.get(sub, []))):
        return out
    evidence = [f"Question from {q['asked_by']}: {q['text']}", f"Answer by {user}: {answer}"]
    common = dict(channel="answer", author=user, evidence=evidence)
    prefix = f"{sub}.{sub_id}." if sub else ""
    pairs = _parse_value_pairs(answer) if action.get("type") in ("value_set", "value_mapping") else []
    if action.get("type") in ("value_set", "value_mapping") and pairs and sub == "fields":
        vid = f"{eid}_{sub_id}"
        field = next(x for x in doc["fields"] if x["name"] == sub_id)
        mapping = {"name": vid, "domain": doc["domain"], "label": f"{doc['label']} {field['label'].lower()}",
                   "values": [{"value": code, "label": name} for code, name in pairs]}
        out["proposals"].append(add_proposal(cs_id, "value_mapping", vid, after=mapping, **common))
        after = set_at(doc, parse_dotted(doc, f"fields.{sub_id}.value_mapping"), vid)
        out["proposals"].append(add_proposal(cs_id, kind, eid, after=after, **common))
    else:
        path = action.get("path") or "description"
        if path not in ANSWER_TARGETS.get(sub, ("description",)) and not q["action"]:
            raise ValueError(f"An answer cannot be used as {path} here")
        value = (action.get("values") or {}).get(answer, answer)
        after = set_at(doc, parse_dotted(doc, prefix + path), value)
        out["proposals"].append(add_proposal(cs_id, kind, eid, after=after, **common))
    out["proposals"] = [p for p in out["proposals"] if p]
    out["change_set_id"] = cs_id if out["proposals"] else None
    return out


def abandon_question(qid: str, reason: str, user: str) -> dict:
    question = get_question(qid)
    if not question or question["status"] != "open":
        raise ValueError("Only open questions can be closed")
    if not reason.strip():
        raise ValueError("A reason is required to close a question without an answer")
    if question["blocking"]:
        raise ValueError("Answer blocking questions or resolve the underlying definition before closing them")
    with catalog_conn() as c:
        c.execute("UPDATE questions SET status = 'abandoned', answer = ?, answered_by = ? WHERE id = ?",
                  (reason, user, qid))
    add_decision(question["about"], "question_closed", f"Closed without an answer: {question['text']} — {reason}",
                 ref=qid, author=user)
    return get_question(qid)


# ---------------------------------------------------------------- corrections

def create_correction(reported_by: str, question: str, trace: dict, step_index: int | None, element: str | None,
                      category: str, observed: str, expected: str) -> dict:
    rec = {
        "id": new_id("ISSUE").upper(), "reported_by": reported_by, "question": question,
        "trace": _j(trace), "step_index": step_index, "element": element, "category": category,
        "observed": observed, "expected": expected, "triage": None, "change_set_id": None,
        "tests_added": _j([]), "status": "new", "created_at": now(), "resolved_version": None, "acknowledged": 0,
    }
    with catalog_conn() as c:
        c.execute("INSERT INTO corrections VALUES (:id,:reported_by,:question,:trace,:step_index,:element,"
                  ":category,:observed,:expected,:triage,:change_set_id,:tests_added,:status,:created_at,"
                  ":resolved_version,:acknowledged)", rec)
    return get_correction(rec["id"])


def get_correction(cid: str) -> dict | None:
    with catalog_conn() as c:
        r = c.execute("SELECT * FROM corrections WHERE id = ?", (cid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["trace"], d["tests_added"] = _uj(d["trace"]), _uj(d["tests_added"])
    d["acknowledged"] = bool(d["acknowledged"])
    return d


def corrections_for_run(run_id: str) -> list[dict]:
    """Problem reports filed against the answer a recorded run gave."""
    with catalog_conn() as c:
        rows = c.execute("SELECT id, reported_by, category, observed, expected, status, created_at FROM corrections "
                         "WHERE json_valid(trace) AND json_extract(trace, '$.run_id') = ? ORDER BY created_at", (run_id,))
        return [dict(r) for r in rows]


CLOSED_CORRECTIONS = ("resolved", "wont_fix")
LISTED_STEPS, LISTED_STEP_CHARS = 40, 400


def _listed_correction(row) -> dict:
    """A problem report as lists show it: the steps' wording and what the answer was built on, not the whole
    recorded answer, which `get_correction` returns."""
    d = {k: row[k] for k in row.keys() if k != "_position"}
    trace = _uj(d["trace"]) or {}
    steps = [{"text": str(s.get("text") or "")[:LISTED_STEP_CHARS], "element": s.get("element")}
             for s in (trace.get("steps") or [])[:LISTED_STEPS] if isinstance(s, dict)]
    d["trace"] = {"steps": steps, **{k: trace.get(k) for k in ("row_count", "model_version", "run_id")}}
    d["tests_added"], d["acknowledged"] = _uj(d["tests_added"]), bool(d["acknowledged"])
    return d


def page_corrections(status: str | None = None, open: bool | None = None, reported_by: str | None = None,
                     acknowledged: bool | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of problem reports, newest first: {items, next, total}. `open` keeps those still to be dealt with
    (True) or those closed (False)."""
    where, args = [], []
    if status:
        where.append("status = ?")
        args.append(status)
    if open is not None:
        where.append(f"status {'NOT IN' if open else 'IN'} ({','.join('?' * len(CLOSED_CORRECTIONS))})")
        args.extend(CLOSED_CORRECTIONS)
    if reported_by:
        where.append("reported_by = ?")
        args.append(reported_by)
    if acknowledged is not None:
        where.append("COALESCE(acknowledged, 0) = ?")
        args.append(int(acknowledged))
    with catalog_conn() as c:
        rows, following, total = _page(c, "corrections", where, args, limit, cursor)
    return {"items": [_listed_correction(r) for r in rows], "next": following, "total": total}


def list_corrections(limit: int = PAGE_MAX) -> list[dict]:
    """The newest problem reports as lists show them, at most a page. `page_corrections` reads further."""
    return page_corrections(limit=limit)["items"]


def update_correction(cid: str, **fields) -> dict:
    with catalog_conn() as c:
        for k, v in fields.items():
            c.execute(f"UPDATE corrections SET {k} = ? WHERE id = ?",
                      (_j(v) if isinstance(v, (list, dict)) else v, cid))
    return get_correction(cid)


def sync_corrections_on_publish(cs_id: str) -> None:
    with catalog_conn() as c:
        rows = c.execute("SELECT id, element FROM corrections WHERE change_set_id = ? AND status != 'resolved'",
                         (cs_id,)).fetchall()
        c.execute("UPDATE corrections SET status = 'resolved', resolved_version = ? WHERE change_set_id = ? "
                  "AND status != 'resolved'", (published_version(), cs_id))
    for r in rows:
        if r["element"]:
            add_decision(r["element"], "correction", f"Resolved {r['id']} via {cs_id}", ref=r["id"])


# ---------------------------------------------------------------- decision log (element memory)

STALE_CHECKED = {"rejected", "answer", "conflict", "rename", "compare", "correction"}


def _snapshot(model: Model, element: str) -> str | None:
    return refs.digest(refs.body_of(model, element)) if ":" in element else None


def add_decision(element: str, type: str, text: str, ref: str | None = None, author: str = "system") -> None:
    """Decisions remember what the element looked like, so readers can tell when one may be out of date."""
    snap = _snapshot(_published_view(), element)
    with catalog_conn() as c:
        c.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?)",
                  (new_id("D"), element, type, text, ref, author, now(), snap))


def decided(element: str, type: str, ref: str) -> bool:
    """Whether a decision of `type` was recorded through `ref` (a change set, a question) for the element or for
    what is nested under it."""
    sql, binds = _under("element", element)
    with catalog_conn() as c:
        return c.execute(f"SELECT 1 FROM decisions WHERE ({sql}) AND type = ? AND ref = ? LIMIT 1",
                         [*binds, type, ref]).fetchone() is not None


def page_decisions(element: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of the decision log, newest first: {items, next, total}. `element` keeps the decisions about that
    element and about what is nested under it. Each says whether its element has changed since."""
    where, args = [], []
    if element:
        sql, binds = _under("element", element)
        where.append(sql)
        args.extend(binds)
    with catalog_conn() as c:
        rows, following, total = _page(c, "decisions", where, args, limit, cursor)
    model = _published_view()
    items = []
    for r in rows:
        d = {k: r[k] for k in r.keys() if k != "_position"}
        snap = d.pop("snapshot")
        d["element_changed"] = (d["type"] in STALE_CHECKED and snap is not None
                                and snap != _snapshot(model, d["element"]))
        items.append(d)
    return {"items": items, "next": following, "total": total}


def list_decisions(element_prefix: str | None = None, limit: int = PAGE_SIZE) -> list[dict]:
    """The newest decisions, about an element and what is nested under it when one is given."""
    return page_decisions(element_prefix, limit)["items"]
