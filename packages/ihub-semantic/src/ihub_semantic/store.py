"""Catalog persistence: published elements, change sets and proposals, certifications, and memory records.

Statements are SQLAlchemy Core over `storage.tables`, so the catalog is kept in `catalog.db` or in the
deployment's PostgreSQL or Azure SQL database (`storage`) by the same code."""

from __future__ import annotations

import base64
import binascii
import copy
import json
import marshal
import re
import secrets
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timezone

import sqlalchemy as sa

from . import refs, rename, storage
from .db import catalog_conn, catalog_database, catalog_transaction, changed, transaction_cache
from .storage import tables as T
from .studio import persistence as studio_store
from .describe import describe_change, where
from .diff import apply, diff, get_at, parse_dotted, set_at
from .model import Model
from .models import KIND_MODELS, normalize

# Revision counters in `meta`, raised by triggers on every write to the tables a model is built from, by any
# connection or process. A model read is cached under the counters it was read at (see `published_model`).
COUNTERS = T.COUNTERS
# Indexes of an earlier SQLite layout that sorted lists by creation time.
LEGACY_INDEXES = ("change_sets_status", "change_sets_created", "questions_status", "questions_created",
                  "corrections_created", "decisions_element", "decisions_created")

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
    """Create what the catalog's store lacks: its tables and indexes, the revision counters and their triggers."""
    database = catalog_database()
    database.create(T.CATALOG)
    database.create_counters(COUNTERS, T.meta)
    with catalog_conn() as c:
        if database.dialect == "sqlite":
            for index in LEGACY_INDEXES:
                c.driver(f"DROP INDEX IF EXISTS {index}")
        if c.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == "schema_version")) is None:
            # A database from before versioning holds format 1 bodies; an empty one starts current.
            existing = c.one(sa.select(T.element_history.c.kind).limit(1)) is not None
            c.insert_new(T.meta, {"key": "schema_version", "value": "1" if existing else str(SCHEMA_VERSION)})
        # The counters the triggers raise, and an identity that tells this database from one that replaces it.
        c.insert_new(T.meta, {"key": "catalog_id", "value": secrets.token_hex(8)})
        for counter in COUNTERS:
            c.insert_new(T.meta, {"key": counter, "value": "0"})


def clear() -> None:
    """Replace the catalog with an empty one of a new identity. A SQLite catalog is a file, which goes; on a
    server its tables are emptied, in one transaction."""
    database = catalog_database()
    storage.require_emptying(database, "the catalog")
    if database.path is not None:
        database.path.unlink(missing_ok=True)
    else:
        database.create(T.CATALOG)
        with catalog_transaction(), catalog_conn() as c:
            for table in reversed(T.CATALOG.sorted_tables):
                c.execute(table.delete())
    init()


def exists() -> bool:
    """Whether the configured store holds a catalog: its file on SQLite, an identity in its tables on a server."""
    database = catalog_database()
    if database.path is not None:
        return database.path.exists()
    if not database.has(T.meta):
        return False
    with catalog_conn() as c:
        return c.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == "catalog_id")) is not None


def schema_version() -> int:
    with catalog_conn() as c:
        found = c.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == "schema_version"))
    return int(found) if found else SCHEMA_VERSION


def get_layout(domain: str) -> dict:
    """Diagram positions for a domain's model view. Presentation only: not part of the semantic objects."""
    kept = T.layouts
    with catalog_conn() as c:
        row = c.one(sa.select(kept.c.positions, kept.c.updated_by, kept.c.updated_at).where(kept.c.domain == domain))
    if not row:
        return {"domain": domain, "positions": {}, "updated_by": None, "updated_at": None}
    return {"domain": domain, "positions": json.loads(row[0]), "updated_by": row[1], "updated_at": row[2]}


def put_layout(domain: str, positions: dict, author: str) -> dict:
    with catalog_conn() as c:
        c.upsert(T.layouts, {"domain": domain, "positions": json.dumps(positions, sort_keys=True),
                             "updated_by": author, "updated_at": now()})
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
        return c.scalar(sa.select(sa.func.max(T.versions.c.version))) or 0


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
    found = dict(c.execute(sa.select(T.meta.c.key, T.meta.c.value).where(
        T.meta.c.key.in_(("catalog_id", "elements_revision", "proposals_revision")))).fetchall())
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
    entry = {"value": value, "bytes": None, "revision": None}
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


def _published(c, found: tuple | None) -> dict:
    """The entry of the published model as `c` sees it. Its value is shared: read it, never change it.

    Callers read on a snapshot (`catalog_conn(snapshot=True)`), so the counters a model is kept under are the
    ones its rows were read at."""
    key = ("published", found[0], found[1]) if found else None
    entry = _cached(key)
    if entry is None:
        elements: dict[str, dict[str, dict]] = {}
        # A model lists its objects in the order they were last written, on every database.
        for kind, eid, body in c.execute(sa.select(T.elements.c.kind, T.elements.c.id, T.elements.c.body)
                                         .order_by(T.elements.c.rowid)):
            elements.setdefault(kind, {})[eid] = json.loads(body)
        version = c.scalar(sa.select(sa.func.max(T.versions.c.version))) or 0
        entry = _keep(key, {"elements": elements, "version": version})
    return entry


def published_model() -> Model:
    with catalog_conn(snapshot=True) as c:
        entry = _published(c, _revisions(c))
    kept = _own(entry)
    return Model(kept["elements"], kept["version"])


def _published_view() -> Model:
    """The published model over shared bodies, for this module's own reads. Nothing reached through it may be
    changed or returned to a caller."""
    with catalog_conn(snapshot=True) as c:
        kept = _published(c, _revisions(c))["value"]
    return Model(kept["elements"], kept["version"])


def element_revisions() -> dict[tuple[str, str], int]:
    with catalog_conn() as c:
        return {(kind, eid): revision for kind, eid, revision in c.execute(
            sa.select(T.elements.c.kind, T.elements.c.id, T.elements.c.revision))}


def model_at_version(version: int) -> Model:
    h = T.element_history
    latest = (sa.select(h.c.kind, h.c.id, sa.func.max(h.c.version).label("v")).where(h.c.version <= version)
              .group_by(h.c.kind, h.c.id).subquery())
    with catalog_conn() as c:
        rows = c.all(sa.select(h.c.kind, h.c.id, h.c.body).join(
            latest, (h.c.kind == latest.c.kind) & (h.c.id == latest.c.id) & (h.c.version == latest.c.v))
            .order_by(h.c.kind, h.c.id))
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
        position = int(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, binascii.Error):
        position = -1
    if not 0 <= position < 2 ** 63:  # what a database counts to
        raise ValueError("Unknown page cursor")
    return position


def page_rows(c, table: sa.Table, where: list, limit: int | None, cursor: str | None, *, key: str = "rowid",
          columns: list | None = None) -> tuple[list, str | None, int]:
    """One page of a table's rows that match every clause of `where`, newest first: (rows, cursor of the next
    page or None, how many match in all). Rows are read by position after the cursor, not by offset, so a page
    costs its own rows however deep it is, and rows added while someone pages never shift or repeat one. `key`
    rises with every row added: rowid, or an element's revision."""
    limit = max(1, min(int(limit or PAGE_SIZE), PAGE_MAX))
    total = c.scalar(sa.select(sa.func.count()).select_from(table).where(*where))
    position, at = _position(cursor), table.c[key]
    if position is not None:
        where = [*where, at < position]
    rows = c.all(sa.select(at.label("_position"), *(columns or T.columns(table))).where(*where)
                 .order_by(at.desc()).limit(limit + 1))
    more, rows = len(rows) > limit, rows[:limit]
    return rows, _cursor(rows[-1]["_position"]) if more else None, total


def _under(column, ref: str):
    """The rows about `ref` or anything nested under it ("ref/..."), as a range an index serves. Keys compare
    by code point on every database, so "0", the character after "/", ends the range."""
    return sa.or_(column == ref, sa.and_(column >= ref + "/", column < ref + "0"))


def page_history(kind: str, eid: str, limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of an element's published revisions, newest first, without their bodies: {items, next, total}."""
    h = T.element_history
    with catalog_conn() as c:
        rows, following, total = page_rows(
            c, h, [h.c.kind == kind, h.c.id == eid], limit, cursor, key="revision",
            columns=[h.c.kind, h.c.id, h.c.revision, h.c.version, h.c.change_set_id, h.c.changed_at, h.c.changed_by])
    items = [{k: r[k] for k in r.keys() if k != "_position"} | {"body": None} for r in rows]
    return {"items": items, "next": following, "total": total}


def element_history(kind: str, eid: str, limit: int = PAGE_SIZE) -> list[dict]:
    """An element's latest published revisions. `page_history` reads further."""
    return page_history(kind, eid, limit)["items"]


def page_versions(limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of published versions, newest first: {items, next, total}."""
    with catalog_conn() as c:
        rows, following, total = page_rows(c, T.versions, [], limit, cursor, key="version")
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
            if c.insert_new(T.change_sets, cs):
                break
        else:
            raise RuntimeError("No free change set id")
    return get_change_set(cs["id"])


def get_change_set(cs_id: str) -> dict | None:
    p = T.proposals
    with catalog_conn() as c:
        r = c.one(sa.select(*T.columns(T.change_sets)).where(T.change_sets.c.id == cs_id))
        if not r:
            return None
        counts = dict(c.execute(sa.select(p.c.status, sa.func.count()).where(p.c.change_set_id == cs_id)
                                .group_by(p.c.status)).fetchall())
    d = dict(r)
    d["reviews"] = _uj(d["reviews"]) or []
    return {**d, "counts": counts}


def page_change_sets(status: str | tuple[str, ...] | None = None, exclude: tuple[str, ...] = (),
                     limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of change sets, newest first, each with its proposal counts by status: {items, next, total}.
    `status` keeps one status or several and `exclude` leaves statuses out."""
    where, p = [], T.proposals
    if status:
        where.append(T.change_sets.c.status.in_((status,) if isinstance(status, str) else tuple(status)))
    if exclude:
        where.append(T.change_sets.c.status.not_in(tuple(exclude)))
    with catalog_conn() as c:
        rows, following, total = page_rows(c, T.change_sets, where, limit, cursor)
        counts: dict[str, dict] = {r["id"]: {} for r in rows}
        if rows:  # at most a page of ids
            for cs_id, state, n in c.execute(sa.select(p.c.change_set_id, p.c.status, sa.func.count())
                                             .where(p.c.change_set_id.in_(list(counts)))
                                             .group_by(p.c.change_set_id, p.c.status)):
                counts[cs_id][state] = n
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
    if fields:
        with catalog_conn() as c:
            c.execute(T.change_sets.update().where(T.change_sets.c.id == cs_id).values(**fields))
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
        row = c.one(sa.select(T.change_sets.c.status, T.change_sets.c.reviews).where(T.change_sets.c.id == cs_id))
        if not row:
            raise KeyError(f"Change set {cs_id} not found")
        if row["status"] != frm:
            raise ValueError(f"Change set {cs_id} is {row['status']}, not {frm}")
        log = (_uj(row["reviews"]) or []) + [{"by": user, "role": role, "decision": decision, "note": note, "at": now()}]
        c.execute(T.change_sets.update().where(T.change_sets.c.id == cs_id).values(status=to, reviews=json.dumps(log)))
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
        rows = c.all(sa.select(T.proposals).where(T.proposals.c.change_set_id == cs_id).order_by(T.proposals.c.seq))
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
    with catalog_conn(snapshot=True) as c:
        found = _revisions(c)
        key = ("draft", *found, cs_id, until) if found else None
        entry = _cached(key)
        if entry is None:
            m = Model(_published(c, found)["value"]["elements"])  # its own index over the shared bodies
            conflicts = []
            # Only what replaying needs: a proposal's before and after bodies stay in the database.
            asked = T.proposals
            for p in c.all(sa.select(asked.c.id, asked.c.status, asked.c.kind, asked.c.element_id, asked.c.changes)
                           .where(asked.c.change_set_id == cs_id).order_by(asked.c.seq)):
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


# Characters of body text one statement writes at most. `Conn.insert` bounds a statement's parameters; rows
# that hold whole objects are also bounded in size, so a statement of many wide datasets stays a few megabytes.
STATEMENT_CHARS = 2_000_000
NAMED = 400  # ids one statement names, under the 500-parameter rule
RANGES = 150  # elements one statement asks for with what is nested in each (`_under`), under the same rule


def _runs(rows: list[dict], text: tuple[str, ...]) -> Iterator[list[dict]]:
    """`rows` in order, in runs whose `text` columns hold at most `STATEMENT_CHARS` characters together."""
    run, size = [], 0
    for row in rows:
        weight = sum(len(row[name] or "") for name in text)
        if run and size + weight > STATEMENT_CHARS:
            yield run
            run, size = [], 0
        run.append(row)
        size += weight
    if run:
        yield run


def _named(by_kind: Mapping[str, Sequence[str]]) -> Iterator[tuple[str, list[str]]]:
    """(kind, ids) for each `NAMED` ids of a kind, in order: what one statement asks for or removes."""
    for kind in sorted(by_kind):
        ids = sorted(set(by_kind[kind]))
        for start in range(0, len(ids), NAMED):
            yield kind, ids[start:start + NAMED]


def get_model(cs_id: str | None) -> Model:
    return draft_model(cs_id)[0] if cs_id else published_model()


def _revision(entry: dict) -> str:
    """The digest of an entry's elements, worked out once for the entry: what `refs.digest(model.elements)`
    gives for the model read from it."""
    if entry["revision"] is None:
        entry["revision"] = refs.digest(Model(entry["value"]["elements"]).elements)
    return entry["revision"]


def draft_revision(cs_id: str | None) -> str:
    """What a change set's draft (or, with no change set, the published model) holds, as a digest of its
    elements: the value `/api/model` gives as `draft_revision`. Two equal revisions are the same model, whatever
    was written to other change sets between them, so a writer that compares them inside `catalog_transaction`
    knows that what it read is what it writes onto.

    The digest is kept with the model, which is found by the revision counters: while nothing was written this
    costs the one statement that reads them, and after a write to another change set the draft is built again
    from the store and found to be the same."""
    if cs_id:
        return _revision(_draft(cs_id)[0])
    with catalog_conn(snapshot=True) as c:
        return _revision(_published(c, _revisions(c)))


def model_at(cs_id: str | None) -> tuple[Model, str]:
    """`get_model` with the model's `draft_revision`, from one reading of the catalog."""
    if cs_id:
        entry = _draft(cs_id)[0]
        return Model(_own(entry)["elements"], None), _revision(entry)
    with catalog_conn(snapshot=True) as c:
        entry = _published(c, _revisions(c))
    kept = _own(entry)
    return Model(kept["elements"], kept["version"]), _revision(entry)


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
        seq = (c.scalar(sa.select(sa.func.max(T.proposals.c.seq)).where(T.proposals.c.change_set_id == cs_id)) or 0) + 1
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
        c.execute(T.proposals.insert().values(p))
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
        row = c.one(sa.select(T.elements.c.updated_by, T.elements.c.updated_at).where(
            T.elements.c.kind == kind, T.elements.c.id == element_id))
    return {"changed_by": row["updated_by"], "changed_at": row["updated_at"]} if row else {
        "changed_by": None, "changed_at": None}


def add_proposal(cs_id: str, kind: str, element_id: str, **kwargs) -> dict | None:
    """Like merge_proposal, but a conflict is an error (used by channels that always edit the current draft)."""
    kwargs.setdefault("allow_conflicts", False)
    return merge_proposal(cs_id, kind, element_id, **kwargs)[0]


def stage(cs_id: str, items: Sequence[Mapping], *, channel: str, author: str, accepted_by: str | None = None) -> int:
    """Add many proposals to an open change set at once, for a channel that brings a whole catalog (a data
    dictionary) or changes many objects (text a model wrote for each dataset).

    Each item is {"kind", "id"} with `after`, the object as it should be (None deletes it), or `changes`, a
    diff to apply to the draft, and optionally `summary` and `evidence`. They are the proposals
    `merge_proposal` would record one at a time: each is worked out against the draft with the items before it
    applied, and one that changes nothing is left out. The draft is read once and the proposals are written
    in statements of many rows, so staging 500 datasets is a few dozen statements and not a few thousand
    (docs/scale.md, D-31). A change that does not fit the draft stops the whole call (`ConflictError`): a bulk
    channel writes onto the draft it read.

    With `accepted_by` the proposals are recorded as accepted by that person, who chose to publish them
    without a review of each. Returns how many proposals were added."""
    with catalog_transaction():
        studio_store.guard(cs_id)
        cs = get_change_set(cs_id)
        if not cs or cs["status"] != "open":
            raise ValueError(f"Change set {cs_id} is not open")
        state, key = _draft(cs_id)
        # The draft's own index over shared bodies: read, never changed (`diff` and `apply` copy what they change).
        elements = {kind: dict(found) for kind, found in state["value"]["elements"].items()}
        rows, stamp = [], now()
        with catalog_conn() as c:
            seq = c.scalar(sa.select(sa.func.max(T.proposals.c.seq)).where(T.proposals.c.change_set_id == cs_id)) or 0
            for item in items:
                kind, eid = item["kind"], item["id"]
                if kind not in KIND_MODELS:
                    raise ValueError(f"Unknown object kind {kind!r}")
                current = elements.get(kind, {}).get(eid)
                changes = item["changes"] if item.get("changes") is not None else diff(current, item.get("after"))
                after, conflicts = apply(current, changes)
                if conflicts:
                    raise ConflictError(copy.deepcopy([cf | {"where": where(kind, current or after, cf["path"])}
                                                       for cf in conflicts]))
                if after is not None:
                    after = normalize(kind, after)
                clean = diff(current, after)
                if not clean:
                    continue
                summary = item.get("summary")
                if not summary:
                    descs = [describe_change(kind, current, after, ch) for ch in clean[:4]]
                    summary = "; ".join(descs[:3]) + (f" (+{len(clean) - 3} more)" if len(clean) > 3 else "")
                seq += 1
                rows.append({
                    "id": new_id("P"), "change_set_id": cs_id, "seq": seq, "kind": kind, "element_id": eid,
                    "before": _j(current), "after": _j(after), "changes": _j(clean), "summary": summary,
                    "channel": channel, "author": author, "evidence": _j(list(item.get("evidence") or [])),
                    "needs_confirmation_by": None, "status": "accepted" if accepted_by else "pending",
                    "reason": None, "decided_by": accepted_by, "created_at": stamp, "conflict": None})
                # The step a replay of the change set takes for this proposal, so both give the same draft.
                body, _ = apply(current, clean)
                if body is None:
                    elements.get(kind, {}).pop(eid, None)
                else:
                    elements.setdefault(kind, {})[eid] = body
            for run in _runs(rows, ("before", "after", "changes")):
                c.insert(T.proposals, run)
            found = _revisions(c)
        if rows and key is not None and found and found[:2] == key[1:3] and found[2] == key[3] + len(rows):
            _keep(("draft", *found, cs_id, None), {"elements": elements, "conflicts": state["value"]["conflicts"]})
        if rows:
            changed(change_set=cs_id)
    return len(rows)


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
            c.execute(T.proposals.update().where(T.proposals.c.id == pid).values(
                status=status, reason=reason, decided_by=user if choice == "current" else None))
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
                c.execute(T.proposals.update().where(T.proposals.c.id == pid).values(
                    before=_j(current), after=_j(new_after), changes=_j(changes)))
            else:
                c.execute(T.proposals.update().where(T.proposals.c.id == pid).values(
                    status="rejected", reason="Conflict: kept the current value", decided_by=user))
    changed(change_set=p["change_set_id"])
    for ref in p["refs"]:
        add_decision(ref, "conflict", f"Conflict resolved by {user}: "
                     + ("used the proposed value" if choice == "theirs" else "kept the current value")
                     + f" — {p['summary']}", ref=pid, author=user)
    return get_proposal(pid)


def proposal_location(pid: str) -> dict | None:
    """Locate a proposal in any change set by its primary key, without loading either object's body."""
    p = T.proposals.c
    with catalog_conn() as c:
        row = c.one(sa.select(p.id, p.change_set_id).where(p.id == pid))
    return dict(row) if row else None


def get_proposal(pid: str) -> dict | None:
    with catalog_conn() as c:
        r = c.one(sa.select(T.proposals).where(T.proposals.c.id == pid))
    if not r:
        return None
    return _describe_proposal(_load_proposal(r))


def _describe_proposal(p: dict) -> dict:
    p["descriptions"] = [describe_change(p["kind"], p["before"], p["after"], ch) for ch in p["changes"]]
    p["refs"] = sorted({element_ref(p["kind"], p["element_id"], ch["path"]) for ch in p["changes"]})
    return p


def list_proposals(cs_id: str) -> list[dict]:
    return [_describe_proposal(p) for p in _proposal_rows(cs_id)]


ABOUT_ELEMENTS = 100  # elements one `proposals_about` read names; more are left out, so its binds stay few


def proposals_about(cs_id: str, elements=None, limit: int = 20) -> dict:
    """The change set's proposals about the given elements, `(kind, id)` pairs, or about anything when
    `elements` is None: the newest `limit` of them in the order they were drafted, described as in review, and
    `more` when there are others. One statement that reads at most `limit` + 1 rows, however large the change
    set is; a proposal about a part of an element (a dataset's field) is about that element."""
    p = T.proposals.c
    where = [p.change_set_id == cs_id]
    if elements is not None:
        by_kind: dict[str, list[str]] = {}
        for kind, eid in list(dict.fromkeys(elements))[:ABOUT_ELEMENTS]:
            by_kind.setdefault(kind, []).append(eid)
        if not by_kind:
            return {"items": [], "more": False}
        where.append(sa.or_(*(sa.and_(p.kind == kind, p.element_id.in_(ids)) for kind, ids in sorted(by_kind.items()))))
    with catalog_conn() as c:
        rows = c.all(sa.select(T.proposals).where(*where).order_by(p.seq.desc()).limit(limit + 1))
    newest = [_describe_proposal(_load_proposal(r)) for r in rows[:limit]]
    return {"items": newest[::-1], "more": len(rows) > limit}


def proposal_counts(cs_id: str, elements: int = 20) -> dict:
    """How many proposals the change set has, by status, and the `elements` elements with the most of them:
    {total, by_status, elements: [{ref, proposals}]}. Two aggregate statements, no proposal body read."""
    p = T.proposals.c
    count = sa.func.count().label("n")
    with catalog_conn() as c:
        by_status = {r["status"]: r["n"] for r in c.all(
            sa.select(p.status, count).where(p.change_set_id == cs_id).group_by(p.status).order_by(p.status))}
        most = c.all(sa.select(p.kind, p.element_id, count).where(p.change_set_id == cs_id)
                     .group_by(p.kind, p.element_id).order_by(count.desc(), p.kind, p.element_id).limit(elements))
    return {"total": sum(by_status.values()), "by_status": by_status,
            "elements": [{"ref": element_ref(r["kind"], r["element_id"]), "proposals": r["n"]} for r in most]}


def _may_accept(need: str | None, role: str) -> bool:
    """Whether this role may accept a proposal that asks for confirmation by `need`."""
    return not need or role in (need, "reviewer")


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
    if decision == "accept" and not _may_accept(need, role):
        raise PermissionDenied(f"This proposal needs confirmation by a {need.replace('_', ' ')}")
    status = {"accept": "accepted", "reject": "rejected", "reopen": "pending"}[decision]
    draft = get_model(p["change_set_id"]).get(p["kind"], p["element_id"])
    edited = decision == "accept" and any(get_at(draft, ch["path"]) != ch["after"] for ch in p["changes"])
    with catalog_conn() as c:
        c.execute(T.proposals.update().where(T.proposals.c.id == pid).values(
            status=status, reason=reason or None, decided_by=user))
        c.upsert(T.proposal_outcomes, {"proposal_id": pid, "decision": decision, "edited": int(edited),
                                       "reason": reason or None, "decided_at": now()})
    changed(change_set=p["change_set_id"])
    if decision == "reject":
        for ref in p["refs"]:
            add_decision(ref, "rejected", f"Rejected proposal: {p['summary']}" + (f" — reason: {reason}" if reason else ""),
                         ref=pid, author=user)
    return get_proposal(pid)


def accept_proposals(cs_id: str, named: Iterable[str], user: str, role: str) -> dict:
    """Accept many proposals of an open change set in one step: those of `named`, the ones the person was
    shown, that are pending and that their role may accept, each as `decide_proposal` accepts one. A proposal
    drafted since is not among them, and one that somebody decided meanwhile stays as decided.

    Returns {"accepted": how many, "waiting": {role: how many of `named` need that role's confirmation}}. The
    draft is read once and the decisions are written in statements that name `NAMED` proposals, so accepting
    500 takes about twenty statements and not ten for each (docs/scale.md, D-40)."""
    wanted, stamp = set(named), now()
    with catalog_transaction():
        studio_store.guard(cs_id)
        cs = get_change_set(cs_id)
        if not cs or cs["status"] != "open":
            raise ValueError("Only proposals in an open change set can be reviewed")
        elements = _draft(cs_id)[0]["value"]["elements"]  # shared: read, never changed
        outcomes, waiting = [], {}
        p = T.proposals.c
        with catalog_conn() as c:
            for row in c.all(sa.select(p.id, p.kind, p.element_id, p.changes, p.needs_confirmation_by)
                             .where(p.change_set_id == cs_id, p.status == "pending").order_by(p.seq)):
                if row["id"] not in wanted:
                    continue
                need = row["needs_confirmation_by"]
                if not _may_accept(need, role):
                    waiting[need] = waiting.get(need, 0) + 1
                    continue
                draft = elements.get(row["kind"], {}).get(row["element_id"])
                edited = any(get_at(draft, ch["path"]) != ch["after"] for ch in _uj(row["changes"]))
                outcomes.append({"proposal_id": row["id"], "decision": "accept", "edited": int(edited),
                                 "reason": None, "decided_at": stamp})
            for start in range(0, len(outcomes), NAMED):
                ids = [outcome["proposal_id"] for outcome in outcomes[start:start + NAMED]]
                c.execute(T.proposals.update().where(p.id.in_(ids)).values(
                    status="accepted", reason=None, decided_by=user))
            c.upsert(T.proposal_outcomes, outcomes)
        if outcomes:
            changed(change_set=cs_id)
    return {"accepted": len(outcomes), "waiting": waiting}


def record_assistant_run(*, cs_id: str | None, author: str, domain: str | None, mode: str, selection: dict | None,
                         model: str, prompt_digest: str, proposals: list[str], questions: list[str], budget: dict,
                         run_id: str | None = None) -> str:
    run_id = run_id or new_id("RUN")
    with catalog_conn() as c:
        c.execute(T.assistant_runs.insert().values(
            id=run_id, change_set_id=cs_id, author=author, domain=domain, mode=mode, selection=_j(selection),
            model=model, prompt_digest=prompt_digest, proposals=_j(proposals), questions=_j(questions),
            budget=_j(budget), created_at=now()))
    return run_id


def assistant_metrics(domain: str | None = None) -> dict:
    """Current review outcomes, grouped by assistant mode and proposal kind; pending is not rejection."""
    with catalog_conn() as c:
        recorded = sa.select(T.assistant_runs).order_by(T.assistant_runs.c.created_at, T.assistant_runs.c.id)
        p = T.proposals
        runs = c.all(recorded.where(T.assistant_runs.c.domain == domain) if domain else recorded)
        outcomes = {r["proposal_id"]: dict(r) for r in c.all(sa.select(T.proposal_outcomes))}
        proposals = {r["id"]: dict(r) for r in c.all(sa.select(p.c.id, p.c.status, p.c.kind, p.c.reason))}
        questions = dict(c.execute(sa.select(T.questions.c.id, T.questions.c.status)).fetchall())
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


def publish_change_set(cs_id: str, user: str, waiver: str | None = None, *,
                       marks: Mapping[str, Mapping] | None = None, import_id: str | None = None) -> int:
    """Publish a change set's accepted proposals as the next version of the catalog.

    Without `marks`, people accepted these changes, and a reference they change is no longer unreviewed. With
    `marks` nobody did (a data dictionary published at once, text a model wrote): each reference the
    publication changes is recorded as unreviewed with what `marks` has for it, {ref: {"origin": one of
    `ORIGINS`, "written": the attributes a model wrote, "given": those a data dictionary gave}}, under
    `import_id`. A reference it changes and `marks` does not name stops the publication, so nothing is
    published unreviewed by oversight.

    Elements, history, marks and decisions are written in statements of many rows, so what a publication
    costs the store does not grow by ten statements with each object (docs/scale.md, D-31)."""
    with catalog_transaction():
        return _publish_change_set(cs_id, user, waiver, marks, import_id)


def _publish_change_set(cs_id: str, user: str, waiver: str | None, marks: Mapping[str, Mapping] | None = None,
                        import_id: str | None = None) -> int:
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
    kept, certified = T.elements, T.certifications
    ids: dict[str, list[str]] = {}
    for kind, eid in touched:
        ids.setdefault(kind, []).append(eid)
    with catalog_conn() as c:
        moved_certifications = _move_rename_records(c, before, renamed, mappings) if mappings else set()
        revisions = {(kind, r["id"]): r["revision"] for kind, named in _named(ids) for r in c.all(
            sa.select(kept.c.id, kept.c.revision).where(kept.c.kind == kind, kept.c.id.in_(named)).order_by(kept.c.id))}
        written, history = [], []
        revoked: dict[tuple[str, str], list[str]] = {}  # (kind, aspect) → the references that lose it
        inside: list[tuple[str, str]] = []  # (kind, reference): what is certified under it goes with it
        changed_refs: dict[str, bool] = {}  # reference → whether what is nested in it changed with it
        for kind, eid in touched:
            body = m.get(kind, eid)
            rev = (revisions.get((kind, eid)) or 0) + 1
            if body is not None:
                written.append({"kind": kind, "id": eid, "body": json.dumps(body), "revision": rev,
                                "version": version, "updated_at": ts, "updated_by": user})
            history.append({"kind": kind, "id": eid, "revision": rev, "version": version, "body": _j(body),
                            "change_set_id": cs_id, "changed_at": ts, "changed_by": user})
            was = renamed.get(kind, eid)
            # Compare against the same model with only the confirmed ID changes applied.
            # A rename does not revoke approval; edits made alongside it still do.
            for ch in diff(was, body):
                ref, aspects, cascade = refs.change_targets(kind, eid, ch["path"])
                target = ref.split(":", 1)[1]
                for aspect in aspects:
                    revoked.setdefault((kind, aspect), []).append(target)
                if cascade and was is not None:  # nothing is certified inside an object that was not there
                    inside.append((kind, target))
                if aspects:
                    changed_refs[ref] = changed_refs.get(ref, False) or cascade
        # A rewritten object is a new row: it comes after those written before it when a model is read.
        for kind, named in _named(ids):
            c.execute(kept.delete().where(kept.c.kind == kind, kept.c.id.in_(named)))
        for run in _runs(written, ("body",)):
            c.insert(kept, run)
        for run in _runs(history, ("body",)):
            c.insert(T.element_history, run)
        for (kind, aspect), targets in sorted(revoked.items()):
            for _, named in _named({kind: targets}):
                c.execute(certified.delete().where(certified.c.kind == kind, certified.c.aspect == aspect,
                                                   certified.c.element_id.in_(named)))
        for kind, target in inside:  # everything nested under the target, as a range of the primary key
            c.execute(certified.delete().where(certified.c.kind == kind, certified.c.element_id >= target + "/",
                                               certified.c.element_id < target + "0"))
        _mark_published(c, m, changed_refs, marks, import_id, ts)
        for ref in moved_certifications:
            kind, _, element_id = ref.partition(":")
            revision = c.scalar(sa.select(kept.c.revision).where(kept.c.kind == kind,
                                                                 kept.c.id == element_id.split("/")[0]))
            if revision is not None:
                c.execute(certified.update().where(certified.c.kind == kind, certified.c.element_id == element_id)
                          .values(revision=revision))
        c.execute(T.versions.insert().values(version=version, change_set_id=cs_id, title=cs["title"],
                                             published_at=ts, published_by=user))
        c.execute(T.change_sets.update().where(T.change_sets.c.id == cs_id).values(
            status="published", published_version=version, waiver=waiver))
    changed(published=version)
    view = _published_view()  # as this transaction left it: what each decision remembers its element looked like
    decided = []
    for p in accepted:
        text = f"v{version} ({cs['title']}): {p['summary']}"
        if cs.get("description"):
            text += f" — why: {cs['description']}"
        for ref in p["refs"]:
            element = _map_ref(ref, mappings)
            decided.append({"id": new_id("D"), "element": element, "type": "published", "text": text, "ref": cs_id,
                            "author": user, "created_at": now(), "snapshot": _snapshot(view, element)})
    with catalog_conn() as c:
        for run in _runs(decided, ("text",)):
            c.insert(T.decisions, run)
    return version


def _mark_published(c, model: Model, changed_refs: Mapping[str, bool], marks: Mapping[str, Mapping] | None,
                    import_id: str | None, stamp: str) -> None:
    """Keep the unreviewed marks true to a publication. A reference that is gone loses its mark, with what was
    nested in it. One that people accepted a change to (`marks` None) loses it too. One published without a
    review is marked with what `marks` gives for it, and a change `marks` does not account for is refused."""
    marked = T.unreviewed
    gone: dict[str, list[str]] = {}  # kind → references whose own mark goes
    emptied: dict[str, list[str]] = {}  # kind → objects whose marks all go
    rows = []
    for ref, nested in changed_refs.items():
        kind, eid, _, _ = refs.parse(ref)
        body = model.get(kind, eid)
        if refs.body_of(model, ref) is None or marks is None:
            (emptied if nested else gone).setdefault(kind, []).append(eid if nested else ref.split(":", 1)[1])
            continue
        for one in (refs.element_refs(kind, eid, body) if nested else [ref]):
            given = marks.get(one)
            if given is None:
                raise ValueError(f"{one} would be published without a review and without a record of where it "
                                 "came from")
            if given.get("origin") not in ORIGINS:
                raise ValueError(f"{given.get('origin')!r} is not where a definition can come from: "
                                 f"{', '.join(ORIGINS)}")
            rows.append({"kind": kind, "element_id": one.split(":", 1)[1], "element": eid,
                         "origin": given["origin"], "written": _j(sorted(set(given.get("written") or []))),
                         "given": _j(sorted(set(given.get("given") or []))),
                         "import_id": given.get("import_id") or import_id, "at": stamp})
    for kind, named in _named(gone):
        c.execute(marked.delete().where(marked.c.kind == kind, marked.c.element_id.in_(named)))
    for kind, named in _named(emptied):
        c.execute(marked.delete().where(marked.c.kind == kind, marked.c.element.in_(named)))
    c.upsert(marked, rows)


def record_rename(cs_id: str, old_ref: str, new_ref: str) -> None:
    studio_store.guard(cs_id)
    cs = get_change_set(cs_id)
    if not cs or cs["status"] != "open":
        raise ValueError(f"Change set {cs_id} is not open")
    moved = T.renames
    with catalog_conn() as c:
        # Recorded again, a rename goes to the end: renames are replayed in the order they were last recorded.
        c.execute(moved.delete().where(moved.c.change_set_id == cs_id, moved.c.old_ref == old_ref))
        c.execute(moved.insert().values(change_set_id=cs_id, old_ref=old_ref, new_ref=new_ref))


def _map_ref(ref: str, mappings: list[tuple[str, str]]) -> str:
    for old, new in mappings:
        ref = rename.renamed_ref(ref, old, new)
    return ref


def _published_renames(cs_id: str, before: Model, after: Model) -> tuple[Model, list[tuple[str, str]]]:
    """Only confirmed renames whose final destination survived review may move governance records."""
    with catalog_conn() as c:
        rows = c.all(sa.select(T.renames.c.old_ref, T.renames.c.new_ref).where(T.renames.c.change_set_id == cs_id)
                     .order_by(T.renames.c.rowid))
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
    certified, decided_on = T.certifications, T.decisions
    certs = c.all(sa.select(certified))
    moved = set()
    for row in certs:
        old_ref = refs.make(row["kind"], row["element_id"])
        new_ref = _map_ref(old_ref, mappings)
        if new_ref != old_ref:
            moved.add(new_ref)
        deps = _uj(row["deps"]) or {}
        if not refs.stale_reasons(deps, refs.deps(before, old_ref, row["aspect"], recorded=deps)):
            deps = refs.deps(expected, new_ref, row["aspect"])
        kind, _, element_id = new_ref.partition(":")
        c.execute(certified.delete().where(certified.c.kind == row["kind"], certified.c.element_id == row["element_id"],
                                           certified.c.aspect == row["aspect"]))
        c.upsert(certified, {"kind": kind, "element_id": element_id, "aspect": row["aspect"],
                             "revision": row["revision"], "by": row["by"], "at": row["at"], "deps": _j(deps)})
    for row in c.all(sa.select(decided_on.c.id, decided_on.c.element, decided_on.c.snapshot)):
        new_ref = _map_ref(row["element"], mappings)
        snapshot = row["snapshot"]
        if snapshot is not None and snapshot == _snapshot(before, row["element"]):
            snapshot = _snapshot(expected, new_ref)
        c.execute(decided_on.update().where(decided_on.c.id == row["id"]).values(element=new_ref, snapshot=snapshot))
    for table, column in ((T.questions, "about"), (T.corrections, "element")):
        about = table.c[column]
        for row_id, old_ref in c.all(sa.select(table.c.id, about).where(about.is_not(None))):
            new_ref = _map_ref(old_ref, mappings)
            if new_ref != old_ref:
                c.execute(table.update().where(table.c.id == row_id).values({column: new_ref}))
    # A renamed definition is as unreviewed as it was under its old name.
    marked = T.unreviewed
    left: dict[str, list[str]] = {}
    arrived = []
    for row in c.all(sa.select(marked).order_by(marked.c.kind, marked.c.element_id)):
        new_ref = _map_ref(refs.make(row["kind"], row["element_id"]), mappings)
        kind, _, element_id = new_ref.partition(":")
        if (kind, element_id) != (row["kind"], row["element_id"]):
            left.setdefault(row["kind"], []).append(row["element_id"])
            arrived.append({**dict(row), "kind": kind, "element_id": element_id, "element": element_id.split("/")[0]})
    for kind, named in _named(left):
        c.execute(marked.delete().where(marked.c.kind == kind, marked.c.element_id.in_(named)))
    c.upsert(marked, arrived)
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
        c.upsert(T.certifications, {"kind": kind, "element_id": element_id, "aspect": aspect, "revision": rev,
                                    "by": user, "at": now(), "deps": _j(refs.deps(model, ref, aspect))})
        # Whoever vouches for an aspect of a definition has accepted it: it is no longer unreviewed.
        c.execute(T.unreviewed.delete().where(T.unreviewed.c.kind == kind, T.unreviewed.c.element_id == element_id))
    add_decision(ref, "certified", f"{aspect.title()} certified by {user}", author=user)


def certifications(kind: str | None = None, eid: str | Sequence[str] | None = None) -> dict[str, dict]:
    """{ref: {aspect: {by, at, deps}}}, of everything, or of one element or several of one kind and what is nested
    in each (a range of the primary key)."""
    certified = T.certifications
    asked = sa.select(certified).order_by(certified.c.kind, certified.c.element_id, certified.c.aspect)
    with catalog_conn() as c:
        if kind is None:
            rows = c.all(asked)
        else:
            names = [eid] if isinstance(eid, str) else sorted(set(eid))
            rows = [row for start in range(0, len(names), RANGES) for row in c.all(asked.where(
                certified.c.kind == kind, sa.or_(*(_under(certified.c.element_id, name) for name in names[start:start + RANGES]))))]
    out: dict[str, dict] = {}
    for r in rows:
        out.setdefault(f"{r['kind']}:{r['element_id']}", {})[r["aspect"]] = {
            "by": r["by"], "at": r["at"], "deps": _uj(r["deps"]) or {}}
    return out


def certification_status(model: Model, kind: str | None = None, eid: str | Sequence[str] | None = None) -> dict[str, dict]:
    """Per reference: each applicable aspect (None, or who/when plus what went stale) and an overall state.
    A dataset also counts the state of its `parts`. With `kind` and `eid`: of that element, or of several of the
    kind read together, and what is nested in each, reading their certifications only.

    A reference published without a review (`unreviewed`) has the state "unreviewed", the step below
    "uncertified", and says where it came from under `unreviewed`."""
    certs = certifications(kind, eid)
    marks = unreviewed(kind, eid)
    if kind:
        listed = [ref for name in ([eid] if isinstance(eid, str) else dict.fromkeys(eid)) if (body := model.get(kind, name)) is not None
                  for ref in refs.element_refs(kind, name, body)]
    else:
        listed = refs.all_refs(model)
    out = {}
    for ref in listed:
        have = certs.get(ref, {})
        aspects, stale = {}, False
        for a in refs.aspects(ref):
            c = have.get(a)
            if c:
                changed = refs.stale_reasons(c["deps"], refs.deps(model, ref, a, recorded=c["deps"]))
                aspects[a] = {"by": c["by"], "at": c["at"], "stale": changed}
                stale = stale or bool(changed)
            else:
                aspects[a] = None
        state = "stale" if stale else "certified" if all(aspects.values()) else "uncertified"
        out[ref] = {"aspects": aspects, "state": state}
        if ref in marks:
            out[ref].update(state="unreviewed", unreviewed=marks[ref])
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
                           "stale": sum(p["state"] == "stale" for p in parts),
                           "unreviewed": sum(p["state"] == "unreviewed" for p in parts)}
    return out


# ---------------------------------------------------------------- unreviewed definitions

# Where a definition nobody has reviewed came from: a data dictionary someone uploaded, the source's own names
# (a table or column the dictionary did not describe), or a model that wrote some of its text.
ORIGINS = ("dictionary", "source", "ai")
REVIEWED_AT_ONCE = 500  # references one `mark_reviewed` call names


def _mark(row) -> dict:
    return {"origin": row["origin"], "written": _uj(row["written"]) or [], "given": _uj(row["given"]) or [],
            "import_id": row["import_id"], "at": row["at"]}


def unreviewed(kind: str | None = None, eid: str | Sequence[str] | None = None) -> dict[str, dict]:
    """The definitions published without a person accepting them, {ref: {origin, written, given, import_id,
    at}}: of everything, or of one element or several of one kind and what is nested in each. `origin` is one
    of `ORIGINS`, `written` the attributes a model wrote, `given` those a data dictionary gave and
    `import_id` what brought it in (`imports`). An attribute in neither list was made from the source's names.

    A reference is marked when an import or a model's text is published at once (`publish_change_set` with
    `marks`), and `mark_answered` adds to a mark what a model wrote that was already the text there. The
    mark goes when someone marks it reviewed (`mark_reviewed`), certifies an aspect of it, or publishes an
    accepted change to it, and it follows a rename and a deletion as certifications do."""
    marked = T.unreviewed
    asked = sa.select(marked).order_by(marked.c.kind, marked.c.element_id)
    found: dict[str, dict] = {}
    with catalog_conn() as c:
        if kind is None:
            rows = c.all(asked)
        elif isinstance(eid, str) or eid is None:
            rows = c.all(asked.where(marked.c.kind == kind, marked.c.element == eid))
        else:
            rows = [row for _, named in _named({kind: list(dict.fromkeys(eid))})
                    for row in c.all(asked.where(marked.c.kind == kind, marked.c.element.in_(named)))]
        for r in rows:
            found[f"{r['kind']}:{r['element_id']}"] = _mark(r)
    return found


def unreviewed_counts() -> list[dict]:
    """How many unreviewed definitions each object holds, by origin: [{kind, element, origin, count}], the
    object's own mark and those of what is nested in it together. One grouped statement, no body read."""
    marked = T.unreviewed
    count = sa.func.count().label("n")
    with catalog_conn() as c:
        rows = c.all(sa.select(marked.c.kind, marked.c.element, marked.c.origin, count)
                     .group_by(marked.c.kind, marked.c.element, marked.c.origin)
                     .order_by(marked.c.kind, marked.c.element, marked.c.origin))
    return [{"kind": r["kind"], "element": r["element"], "origin": r["origin"], "count": r["n"]} for r in rows]


def mark_answered(named: Mapping[str, Sequence[str]], *, import_id: str | None = None) -> int:
    """Record that a model wrote these attributes of these unreviewed definitions, {ref: attributes}, where
    what it wrote is the text already published: a label made from the source's name that is also the name a
    model gives it. Nothing changes that could be published, so only the mark can say the text is no longer
    the source's alone. Each mark gets the origin "ai" and the attributes under `written`, as a publication
    of a model's text gives it. A reference without a mark (people reviewed it) is left as it is.

    Returns how many marks changed. One read and one write for each `NAMED` references of a kind."""
    marked = T.unreviewed
    wanted: dict[str, dict[str, set[str]]] = {}  # kind → element id → attributes
    for ref, attributes in named.items():
        kind, _, element_id = ref.partition(":")
        if not element_id:
            raise ValueError(f"{ref!r} is not a reference")
        if attributes:
            wanted.setdefault(kind, {})[element_id] = set(attributes)
    rows = []
    with catalog_transaction(), catalog_conn() as c:
        for kind, ids in _named({kind: list(by_id) for kind, by_id in wanted.items()}):
            for row in c.all(sa.select(marked).where(marked.c.kind == kind, marked.c.element_id.in_(ids))
                             .order_by(marked.c.element_id)):
                mark, wrote = _mark(row), wanted[kind][row["element_id"]]
                if row["origin"] == "ai" and wrote <= set(mark["written"]):
                    continue
                rows.append({"kind": kind, "element_id": row["element_id"], "element": row["element"], "origin": "ai",
                             "written": _j(sorted(wrote | set(mark["written"]))),
                             "given": _j(sorted(set(mark["given"]) - wrote)),
                             "import_id": import_id or row["import_id"], "at": row["at"]})
        c.upsert(marked, rows)
    return len(rows)


def mark_reviewed(named: Sequence[str], user: str, *, nested: bool = False) -> dict:
    """Record that a person has read these definitions and accepts them as published: their marks go, and with
    `nested` those of what is nested in each (a dataset's fields). A reference with no mark is left as it is.
    Each object a mark was cleared in gets one decision saying who reviewed how much of it.
    Returns {"cleared": how many marks went}."""
    wanted = list(dict.fromkeys(named))
    if len(wanted) > REVIEWED_AT_ONCE:
        raise ValueError(f"Mark at most {REVIEWED_AT_ONCE} definitions reviewed at once")
    marked = T.unreviewed
    own: dict[str, list[str]] = {}
    whole: dict[str, list[str]] = {}
    for ref in wanted:
        kind, _, element_id = ref.partition(":")
        if not element_id:
            raise ValueError(f"{ref!r} is not a reference")
        if nested and "/" not in element_id:
            whole.setdefault(kind, []).append(element_id)
        else:
            own.setdefault(kind, []).append(element_id)
    cleared: dict[tuple[str, str], list[str]] = {}  # (kind, object) → the references cleared in it
    with catalog_transaction(), catalog_conn() as c:
        for by_kind, column in ((own, marked.c.element_id), (whole, marked.c.element)):
            for kind, ids in _named(by_kind):
                where_ = [marked.c.kind == kind, column.in_(ids)]
                for row in c.all(sa.select(marked.c.element, marked.c.element_id).where(*where_)
                                 .order_by(marked.c.element_id)):
                    cleared.setdefault((kind, row["element"]), []).append(row["element_id"])
                c.execute(marked.delete().where(*where_))
        view = _published_view()
        decided = []
        for (kind, element), ids in cleared.items():
            parts = sum("/" in one for one in ids)
            fields = f"{parts} field{'' if parts == 1 else 's'}"
            if element in ids:
                text = f"Marked reviewed by {user}" + (f", with {fields}" if parts else "")
            else:
                text = f"{fields} marked reviewed by {user}"
            ref = refs.make(kind, element)
            decided.append({"id": new_id("D"), "element": ref, "type": "reviewed", "text": text, "ref": None,
                            "author": user, "created_at": now(), "snapshot": _snapshot(view, ref)})
        for run in _runs(decided, ("text",)):
            c.insert(T.decisions, run)
    return {"cleared": sum(len(ids) for ids in cleared.values())}


# ---------------------------------------------------------------- questions ("needs input from")

ANSWER_TARGETS = {None: ("row_meaning", "description"), "fields": ("description",)}


LINKED_PROPOSALS = 20  # proposals named with one question; `proposal_total` says how many it has in all


def create_question(about: str, asked_by: str, ask_role: str, text: str, options=None, evidence=None,
                    blocking: bool = False, change_set_id: str | None = None, action: dict | None = None, *,
                    background: str = "", technical: str = "") -> dict:
    """`text` is the question in one sentence. Its brief is what the person asked needs to answer without having
    seen where it came from: `background` (why it is asked and what depends on it), `evidence` (what was found,
    one fact per item) and `technical` (physical names and conditions, for developers). An option is a string or
    {"label", "effect"}, the effect saying what that answer leads to.
    action says what an answer turns into: {"path": "row_meaning"} sets that attribute of the element the
    question is about; {"type": "value_mapping"} reads "CODE = Business name" pairs into a value mapping."""
    options = [_option(o) for o in options or []]
    q = {
        "id": new_id("Q"), "about": about, "asked_by": asked_by, "ask_role": ask_role, "text": text,
        "options": _j(options), "blocking": int(blocking),
        "evidence": _j({"background": background or "", "evidence": [str(e) for e in evidence or []],
                        "technical": technical or "", "proposals": [], "run": None}),
        "status": "open", "answer": None, "answered_by": None, "change_set_id": change_set_id, "created_at": now(),
        "action": _j(action),
    }
    with catalog_conn() as c:
        c.execute(T.questions.insert().values(q))
    return get_question(q["id"])


def _option(option):
    if isinstance(option, str):
        return option
    if not isinstance(option, dict) or not isinstance(option.get("label"), str) or not option["label"].strip():
        raise ValueError("An option is text or {label, effect}")
    return {"label": option["label"], "effect": str(option.get("effect") or "")}


def _question(row) -> dict:
    """The brief is kept in the `evidence` column; a question written before briefs holds a list there.
    `proposal_ids` are the first proposals drafted with the question, in its change set."""
    d = {k: row[k] for k in row.keys() if k != "_position"}
    kept = _uj(d["evidence"]) or []
    brief = kept if isinstance(kept, dict) else {"evidence": kept}
    d["options"], d["blocking"], d["action"] = _uj(d["options"]), bool(d["blocking"]), _uj(d["action"])
    d["evidence"] = brief.get("evidence") or []
    d["background"], d["technical"] = brief.get("background") or "", brief.get("technical") or ""
    drafted = brief.get("proposals") or []
    d["proposal_ids"], d["proposal_total"], d["run_id"] = drafted[:LINKED_PROPOSALS], len(drafted), brief.get("run")
    return d


def link_question(qid: str, proposals: list[str], run_id: str | None = None, change_set_id: str | None = None) -> None:
    """Record the proposals drafted with a question and the run that asked it, so whoever answers sees what
    the answer decides. A question asked before its turn had a change set joins the one the proposals are in."""
    with catalog_conn() as c:
        row = c.one(sa.select(T.questions.c.evidence, T.questions.c.change_set_id).where(T.questions.c.id == qid))
        if not row:
            return
        kept = _uj(row["evidence"]) or []
        brief = kept if isinstance(kept, dict) else {"evidence": kept}
        brief.update(proposals=list(dict.fromkeys([*(brief.get("proposals") or []), *proposals])), run=run_id)
        c.execute(T.questions.update().where(T.questions.c.id == qid).values(
            evidence=_j(brief), change_set_id=row["change_set_id"] or change_set_id))


PROPOSAL_HEAD = ("id", "change_set_id", "kind", "element_id", "status", "channel", "author", "summary", "evidence",
                 "needs_confirmation_by", "reason", "conflict", "descriptions", "refs")


def question_proposals(qid: str) -> dict | None:
    """What a question's card shows of the proposals that wait on its answer: the first LINKED_PROPOSALS of
    them in the order they were drafted, worded as in review and without their bodies, each with whether its
    change set is still open. Two statements, however large the change sets are."""
    question = get_question(qid)
    if not question:
        return None
    ids, rows, open_sets = question["proposal_ids"], [], set()
    if ids:
        with catalog_conn() as c:
            rows = c.all(sa.select(T.proposals).where(T.proposals.c.id.in_(ids)).order_by(T.proposals.c.seq))
            sets = sorted({r["change_set_id"] for r in rows})
            if sets:
                open_sets = {r["id"] for r in c.all(sa.select(T.change_sets.c.id).where(
                    T.change_sets.c.id.in_(sets), T.change_sets.c.status == "open").order_by(T.change_sets.c.id))}
    heads = [{**{k: p.get(k) for k in PROPOSAL_HEAD}, "open": p["change_set_id"] in open_sets}
             for p in (_describe_proposal(_load_proposal(r)) for r in rows)]
    return {"items": heads, "total": question["proposal_total"]}


def get_question(qid: str) -> dict | None:
    return get_questions([qid]).get(qid)


def get_questions(ids: Iterable[str]) -> dict[str, dict]:
    """Those of these questions that there are, by id."""
    with catalog_conn() as c:
        return {row["id"]: _question(row) for _, named in _named({"question": list(ids)})
                for row in c.all(sa.select(*T.columns(T.questions)).where(T.questions.c.id.in_(named)))}


def page_questions(status: str | None = None, role: str | None = None, about: str | None = None,
                   limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of questions, newest first: {items, next, total}. `about` keeps the questions about that element
    and about what is nested under it."""
    where, asked = [], T.questions
    if status:
        where.append(asked.c.status == status)
    if role:
        where.append(asked.c.ask_role == role)
    if about:
        where.append(_under(asked.c.about, about))
    with catalog_conn() as c:
        rows, following, total = page_rows(c, asked, where, limit, cursor)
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
        c.execute(T.questions.update().where(T.questions.c.id == qid).values(
            status="answered", answer=answer, answered_by=user))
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
        c.execute(T.questions.update().where(T.questions.c.id == qid).values(
            status="abandoned", answer=reason, answered_by=user))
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
        c.execute(T.corrections.insert().values(rec))
    return get_correction(rec["id"])


def get_correction(cid: str) -> dict | None:
    with catalog_conn() as c:
        r = c.one(sa.select(*T.columns(T.corrections)).where(T.corrections.c.id == cid))
    if not r:
        return None
    d = dict(r)
    d["trace"], d["tests_added"] = _uj(d["trace"]), _uj(d["tests_added"])
    d["acknowledged"] = bool(d["acknowledged"])
    return d


def corrections_for_run(run_id: str) -> list[dict]:
    """Problem reports filed against the answer a recorded run gave."""
    filed = T.corrections
    with catalog_conn() as c:
        rows = c.all(sa.select(filed.c.id, filed.c.reported_by, filed.c.category, filed.c.observed, filed.c.expected,
                               filed.c.status, filed.c.created_at)
                     .where(c.database.json_text(filed.c.trace, "run_id") == run_id).order_by(filed.c.created_at))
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
    where, filed = [], T.corrections
    if status:
        where.append(filed.c.status == status)
    if open is not None:
        where.append(filed.c.status.not_in(CLOSED_CORRECTIONS) if open else filed.c.status.in_(CLOSED_CORRECTIONS))
    if reported_by:
        where.append(filed.c.reported_by == reported_by)
    if acknowledged is not None:
        where.append(sa.func.coalesce(filed.c.acknowledged, 0) == int(acknowledged))
    with catalog_conn() as c:
        rows, following, total = page_rows(c, filed, where, limit, cursor)
    return {"items": [_listed_correction(r) for r in rows], "next": following, "total": total}


def list_corrections(limit: int = PAGE_MAX) -> list[dict]:
    """The newest problem reports as lists show them, at most a page. `page_corrections` reads further."""
    return page_corrections(limit=limit)["items"]


def update_correction(cid: str, **fields) -> dict:
    if fields:
        with catalog_conn() as c:
            c.execute(T.corrections.update().where(T.corrections.c.id == cid).values(
                {k: _j(v) if isinstance(v, (list, dict)) else v for k, v in fields.items()}))
    return get_correction(cid)


def sync_corrections_on_publish(cs_id: str) -> None:
    filed = T.corrections
    unresolved = [filed.c.change_set_id == cs_id, filed.c.status != "resolved"]
    with catalog_conn() as c:
        rows = c.all(sa.select(filed.c.id, filed.c.element).where(*unresolved).order_by(filed.c.rowid))
        c.execute(filed.update().where(*unresolved).values(status="resolved", resolved_version=published_version()))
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
        c.execute(T.decisions.insert().values(id=new_id("D"), element=element, type=type, text=text, ref=ref,
                                              author=author, created_at=now(), snapshot=snap))


def decided(element: str, type: str, ref: str) -> bool:
    """Whether a decision of `type` was recorded through `ref` (a change set, a question) for the element or for
    what is nested under it."""
    made = T.decisions
    if ref is None:
        return False
    with catalog_conn() as c:
        return c.one(sa.select(made.c.id).where(_under(made.c.element, element), made.c.type == type,
                                                made.c.ref == ref).limit(1)) is not None


def decided_about(named: Iterable[str]) -> set[str]:
    """Which of these references the decision log has an entry about: the catalog held them once, or someone
    turned them down. For a reference the catalog does not hold now, that says a person took it out or kept it
    out. Read from the index on the element, `NAMED` references a statement."""
    wanted = sorted(set(named))
    made = T.decisions
    found: set[str] = set()
    with catalog_conn() as c:
        for start in range(0, len(wanted), NAMED):
            found.update(c.column(sa.select(made.c.element).where(made.c.element.in_(wanted[start:start + NAMED]))
                                  .distinct()))
    return found


def page_decisions(element: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
    """A page of the decision log, newest first: {items, next, total}. `element` keeps the decisions about that
    element and about what is nested under it. Each says whether its element has changed since."""
    where = [_under(T.decisions.c.element, element)] if element else []
    with catalog_conn() as c:
        rows, following, total = page_rows(c, T.decisions, where, limit, cursor)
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
