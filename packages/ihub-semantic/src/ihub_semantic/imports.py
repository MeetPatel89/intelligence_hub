"""What was brought into the catalog in one go, and the job a model has on it.

An import is one record: a data dictionary someone uploaded (`kind` "dictionary"), tables someone picked in
the Technical catalog to publish together (`kind` "tables"), or a request to have a model describe definitions
that have no description (`kind` "describe"). It keeps what was chosen (`options`), what came of it
(`summary`), the change set it staged and the version it published. The marks of unreviewed definitions name
the import that brought them (`store.unreviewed`).

`fill` is a model's work on an import (`ihub_semantic.gapfill`): long work that one worker does at a time. The
worker holds the record by a token it renews as it goes (`claim`, `beat`), so two servers never describe the
same datasets twice. A worker that stopped renewing (a restarted server) leaves the record `interrupted`: it is
never taken up again by itself, since that would spend a model's tokens nobody asked for. A person continues it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import secrets

import sqlalchemy as sa

from . import store
from .db import catalog_conn
from .storage.tables import imports as kept

KINDS = ("dictionary", "tables", "describe")
# A fill-in that is asked for (queued), being done (running) or asked to stop (stopping) has a worker, or had one.
WORKING = ("queued", "running", "stopping")
# What a fill-in ends as: finished, stopped by a person, stopped at its budget, or stopped by an error.
ENDED = ("done", "stopped", "budget", "failed")
STALE_S = 120.0  # a worker renews its hold at least this often; one that has not is taken to be gone
RECENT = 100


def _load(row) -> dict:
    found = dict(row)
    for key in ("options", "summary", "fill"):
        found[key] = json.loads(found[key]) if found[key] else ({} if key != "fill" else None)
    found.pop("run_token", None)
    state = found["fill_state"]
    # A record still marked as being worked on whose worker has stopped renewing it.
    if state in WORKING and (found["beat_at"] or "") < _cutoff(STALE_S):
        found["fill_state"] = "interrupted"
    return found


def _cutoff(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def create(kind: str, title: str, user: str, options: dict, summary: dict | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"An import is one of: {', '.join(KINDS)}")
    record = {"id": store.new_id("IMP"), "kind": kind, "title": title, "created_by": user, "created_at": store.now(),
              "options": json.dumps(options), "summary": json.dumps(summary or {}), "change_set_id": None,
              "version": None, "fill_state": None, "fill": None, "run_token": None, "beat_at": None}
    with catalog_conn() as c:
        c.execute(kept.insert().values(record))
    return get(record["id"])


def get(import_id: str) -> dict | None:
    with catalog_conn() as c:
        row = c.one(sa.select(kept).where(kept.c.id == import_id))
    return _load(row) if row else None


def update(import_id: str, **fields) -> dict:
    """Change what an import record says of itself: `summary`, `change_set_id`, `version`, `options`."""
    allowed = {"summary", "change_set_id", "version", "options"}
    if set(fields) - allowed:
        raise ValueError(f"Cannot set {sorted(set(fields) - allowed)}")
    values = {k: json.dumps(v) if k in ("summary", "options") else v for k, v in fields.items()}
    with catalog_conn() as c:
        if values:
            c.execute(kept.update().where(kept.c.id == import_id).values(values))
    return get(import_id)


def recent(limit: int = 20, kind: str | None = None) -> list[dict]:
    """The newest imports, newest first: at most `RECENT` of them."""
    asked = sa.select(kept).order_by(kept.c.rowid.desc()).limit(max(1, min(limit, RECENT)))
    if kind:
        asked = asked.where(kept.c.kind == kind)
    with catalog_conn() as c:
        return [_load(r) for r in c.all(asked)]


def working() -> list[dict]:
    """The imports a model is at work on, or was when its worker stopped (`interrupted`), newest first."""
    with catalog_conn() as c:
        rows = c.all(sa.select(kept).where(kept.c.fill_state.in_(WORKING)).order_by(kept.c.rowid.desc()).limit(RECENT))
    return [_load(r) for r in rows]


# ---------------------------------------------------------------- a model's job on an import

def queue(import_id: str, fill: dict) -> dict:
    """Ask for a fill-in. Refused while a worker holds the record."""
    with catalog_conn() as c:
        row = c.one(sa.select(kept.c.fill_state, kept.c.beat_at).where(kept.c.id == import_id))
        if row is None:
            raise ValueError(f"No import {import_id}")
        if row["fill_state"] in WORKING and (row["beat_at"] or "") >= _cutoff(STALE_S):
            raise ValueError("A model is already at work on this import")
        c.execute(kept.update().where(kept.c.id == import_id).values(
            fill_state="queued", fill=json.dumps(fill), run_token=None, beat_at=store.now()))
    return get(import_id)


def claim(import_id: str) -> str | None:
    """Take a queued fill-in for this worker: the token to renew it with, or None when another worker has it."""
    token = secrets.token_hex(8)
    with catalog_conn() as c:
        taken = c.execute(kept.update().where(kept.c.id == import_id, kept.c.fill_state == "queued",
                                              kept.c.run_token.is_(None))
                          .values(fill_state="running", run_token=token, beat_at=store.now())).rowcount
    return token if taken == 1 else None


def beat(import_id: str, token: str, fill: dict) -> str | None:
    """Renew a worker's hold and save how far it is. Returns the state the record is in, which is "stopping"
    once a person asked it to stop, or None when the worker no longer holds it and must write nothing more."""
    with catalog_conn() as c:
        held = c.execute(kept.update().where(kept.c.id == import_id, kept.c.run_token == token)
                         .values(fill=json.dumps(fill), beat_at=store.now())).rowcount
        if held != 1:
            return None
        return c.scalar(sa.select(kept.c.fill_state).where(kept.c.id == import_id))


def finish(import_id: str, token: str, state: str, fill: dict) -> bool:
    """End a worker's job as one of `ENDED`. False when the worker no longer held it."""
    if state not in ENDED:
        raise ValueError(f"A fill-in ends as one of: {', '.join(ENDED)}")
    with catalog_conn() as c:
        return c.execute(kept.update().where(kept.c.id == import_id, kept.c.run_token == token).values(
            fill_state=state, fill=json.dumps(fill), run_token=None, beat_at=store.now())).rowcount == 1


def stop(import_id: str) -> dict:
    """Ask a fill-in to stop. Its worker ends it after the dataset it is on; one with no worker ends here."""
    with catalog_conn() as c:
        row = c.one(sa.select(kept.c.fill_state, kept.c.beat_at).where(kept.c.id == import_id))
        if row is None:
            raise ValueError(f"No import {import_id}")
        if row["fill_state"] in WORKING:
            alive = row["fill_state"] != "queued" and (row["beat_at"] or "") >= _cutoff(STALE_S)
            values = {"fill_state": "stopping"} if alive else {"fill_state": "stopped", "run_token": None}
            c.execute(kept.update().where(kept.c.id == import_id).values(values))
    return get(import_id)
