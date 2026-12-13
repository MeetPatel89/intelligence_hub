"""Restart-safe storage for the authoring workspace, in the catalog's store (`storage.tables`)."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
from typing import Literal, TypedDict

from pydantic import Field, field_validator, model_validator
import sqlalchemy as sa

from .. import config
from ..db import catalog_conn
from ..storage import tables as T
from .contracts import Contract

_managed = ContextVar("studio_managed_write", default=None)


@contextmanager
def managed(cs_id: str):
    token = _managed.set(cs_id)
    try:
        yield
    finally:
        _managed.reset(token)


def guard(cs_id: str):
    if cs_id == _managed.get():
        return
    with catalog_conn() as c:
        owned = c.one(sa.select(T.studio_changesets.c.cs_id).where(T.studio_changesets.c.cs_id == cs_id))
    if owned:
        from ..store import PermissionDenied
        raise PermissionDenied("Review and publish this managed change set in its Knowledge Studio session")


UNFINISHED = T.studio_sessions.c.state.not_in(("cancelled", "published"))


def shared_sessions(cs_id):
    held, chosen = T.studio_sessions, T.studio_selections
    if cs_id is None:
        return []
    with catalog_conn() as c:
        return c.column(sa.select(held.c.id).join(chosen, chosen.c.session_id == held.c.id)
                        .where(held.c.cs_id == cs_id, chosen.c.roots != "[]", UNFINISHED).order_by(held.c.id))


def active_sessions(domain: str) -> list[str]:
    """Knowledge Studio sessions on a domain that have not finished: they would recreate a removed domain."""
    held = T.studio_sessions
    with catalog_conn() as c:
        return c.column(sa.select(held.c.id).where(held.c.domain == domain, UNFINISHED).order_by(held.c.id))


def guard_publish(cs_id):
    guard(cs_id)
    if cs_id != _managed.get() and shared_sessions(cs_id):
        from ..store import PermissionDenied
        raise PermissionDenied("Publish from Knowledge Studio after reviewing the selected findings and change set")


class ExpectedResult(Contract):
    columns: list[str] = Field(min_length=1, max_length=50)
    rows: list[list[str | int | float | bool | None]] = Field(max_length=200)
    ordered: bool = False

    @model_validator(mode="after")
    def shape(self):
        if any(len(row) != len(self.columns) for row in self.rows) or len(self.model_dump_json()) > 32_000:
            raise ValueError("Expected results must match the column list and fit in 32 KB")
        return self


class Holdout(Contract):
    question: str = Field(min_length=1, max_length=2000)
    expect: Literal["select", "clarify"]


class ImportItem(Contract):
    holdouts: list[Holdout] = Field(default_factory=list, max_length=12)
    expected: ExpectedResult | None = None
    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=64_000)
    dialect: Literal["tsql", "sqlite"]
    connection: str
    label: str = Field(default="", max_length=180, description="Short name for the verified query.")
    description: str = Field(default="", max_length=2000, description="What the answer means, beyond the question.")
    ai_context: str = Field(default="", max_length=4000, description="Guidance for agents that pick and explain it.")

    @field_validator("question", "sql")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("A business question and SQL are required")
        return value

    @field_validator("connection")
    @classmethod
    def active(cls, value):
        if value != config.CONNECTION:
            raise ValueError("Select the configured workspace source")
        return value


class Start(Contract):
    cs_id: str | None = None
    staging: Literal["automatic", "selective"] = "automatic"
    request_key: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=180)
    domain: str = Field(min_length=1, max_length=120, pattern=r"^[\w-]+$")
    domain_label: str = Field(default="", max_length=180)
    scope: str = Field(default="", max_length=1000)
    documentation: str = Field(default="", max_length=16_000)
    tags: list[str] = Field(default_factory=list, max_length=24)
    infer: bool = False
    queries: list[ImportItem] = Field(min_length=1, max_length=64)


class Revision(Contract):
    revision: int = Field(ge=1)


class Append(Revision):
    queries: list[ImportItem] = Field(min_length=1, max_length=64)


class DecisionInput(Revision):
    dimensions: list[str] = Field(default_factory=list, max_length=24)
    choice: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


class StageInput(Revision):
    draft_revision: str
    refs: list[str] = Field(min_length=1, max_length=512)
    after: dict | None = None


JSON_FIELDS = {"context", "findings", "decisions", "report", "approval", "questions", "analysis", "metadata",
               "inference", "data", "expected", "holdouts"}


def record(row):
    return {key: json.loads(value) if key in JSON_FIELDS and value is not None else value for key, value in dict(row).items()}


class SessionRecord(TypedDict):
    id: str
    domain: str
    state: Literal["draft", "analyzing", "awaiting_review", "validating", "repair_required", "ready",
                   "approved", "published", "paused", "cancelled", "failed"]
    title: str
    owner: str
    context: dict
    revision: int
    base_version: int
    cs_id: str | None
    run_token: str | None
    attempts: int
    findings: list[dict]
    decisions: list[dict]
    report: dict | None
    approval: dict | None
    updated_at: str
    created_at: str
    error: str | None


class MissingSession(LookupError):
    pass


def session(sid: str) -> SessionRecord:
    held = T.studio_sessions
    with catalog_conn() as c:
        row = c.one(sa.select(*T.columns(held)).where(held.c.id == sid))
    if not row:
        raise MissingSession("Modeling session not found")
    return record(row)


def items(sid: str):
    item, artifact, note = T.studio_items, T.studio_artifacts, T.studio_annotations
    held_out, expected = T.studio_holdouts, T.studio_expectations

    def of_item(other):
        return (other.c.session_id == item.c.session_id) & (other.c.artifact == item.c.artifact)

    asked = (sa.select(*T.columns(item), artifact.c.sql, artifact.c.connection, artifact.c.dialect,
                       expected.c.spec.label("expected"), held_out.c.cases.label("holdouts"),
                       sa.func.coalesce(note.c.label, "").label("label"),
                       sa.func.coalesce(note.c.description, "").label("description"),
                       sa.func.coalesce(note.c.ai_context, "").label("ai_context"))
             .select_from(item.join(artifact, artifact.c.id == item.c.artifact).outerjoin(note, of_item(note))
                          .outerjoin(held_out, of_item(held_out)).outerjoin(expected, of_item(expected)))
             .where(item.c.session_id == sid).order_by(item.c.rowid))
    with catalog_conn() as c:
        return [record(r) for r in c.all(asked)]


def events(sid: str, after=0):
    logged = T.studio_events
    with catalog_conn() as c:
        return [record(r) for r in c.all(sa.select(logged).where(logged.c.session_id == sid, logged.c.seq > after)
                                         .order_by(logged.c.seq).limit(100))]


def open_decisions(domain: str | None, limit: int, offset: int) -> tuple[int, list[dict]]:
    """How many decisions the unfinished sessions still wait for, and a page of them, sessions changed last
    first: each is the decision with its `session` and `session_title`. Counted and paged in the database."""
    with catalog_conn() as c:
        items = c.database.json_items(T.studio_sessions, "decisions")
        scope = (f"FROM {items['source']} WHERE t.state NOT IN ('cancelled', 'published') "
                 f"AND {items['text'].format('status')} <> 'resolved'" + (" AND t.domain = :domain" if domain else ""))
        binds = {"domain": domain} if domain else {}
        total = c.scalar(sa.text("SELECT count(*) " + scope), binds)
        page = sa.select(sa.text(f"t.id, t.title, {items['value']} AS value {scope}")).order_by(
            sa.text(f"t.updated_at DESC, t.id, {items['place']}")).limit(limit).offset(offset)
        rows = c.all(page, binds)
    return total, [{"session": sid, "session_title": title, **json.loads(value)} for sid, title, value in rows]


def update(sid: str, event: str, actor: str, data=None, **fields):
    from ..store import now
    from .. import ai
    stamp = now()
    fields["updated_at"] = stamp
    held, logged = T.studio_sessions, T.studio_events
    values = {k: json.dumps(v) if k in JSON_FIELDS and v is not None else v for k, v in fields.items()}
    with catalog_conn() as c:
        c.execute(held.update().where(held.c.id == sid).values(revision=held.c.revision + 1, **values))
        # The event carries the revision the session has now, and is not written for a session that is gone.
        c.execute(logged.insert().from_select(
            ["session_id", "revision", "event", "actor", "at", "data"],
            sa.select(held.c.id, held.c.revision, sa.literal(event), sa.literal(actor), sa.literal(stamp),
                      sa.literal(json.dumps(data or {}), T.Body())).where(held.c.id == sid)))
    span = ai.current().telemetry.start_call("studio." + event, "workflow", input={"session": sid})
    span.finish(output={"session": sid})
