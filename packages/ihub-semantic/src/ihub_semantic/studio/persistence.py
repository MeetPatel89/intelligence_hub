"""Additive, restart-safe migration and storage for the authoring workspace."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
from typing import Literal, TypedDict

from pydantic import Field, field_validator, model_validator

from .. import config
from ..db import catalog_conn
from .contracts import Contract

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_sessions (
 id TEXT PRIMARY KEY, domain TEXT NOT NULL, title TEXT NOT NULL, owner TEXT NOT NULL,
 request_key TEXT NOT NULL, request_hash TEXT NOT NULL, context TEXT NOT NULL,
 state TEXT NOT NULL, revision INTEGER NOT NULL, base_version INTEGER NOT NULL,
 cs_id TEXT, run_token TEXT, attempts INTEGER NOT NULL DEFAULT 0,
 findings TEXT NOT NULL DEFAULT '[]', decisions TEXT NOT NULL DEFAULT '[]', report TEXT,
 approval TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT,
 UNIQUE(owner,request_key));
CREATE TABLE IF NOT EXISTS studio_artifacts (
 id TEXT PRIMARY KEY, connection TEXT NOT NULL, dialect TEXT NOT NULL, sql TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_items (
 session_id TEXT NOT NULL, artifact TEXT NOT NULL, questions TEXT NOT NULL,
 analysis TEXT, metadata TEXT, inference TEXT, PRIMARY KEY(session_id,artifact));
CREATE TABLE IF NOT EXISTS studio_holdouts (
 session_id TEXT NOT NULL, artifact TEXT NOT NULL, cases TEXT NOT NULL, PRIMARY KEY(session_id,artifact));
CREATE TABLE IF NOT EXISTS studio_annotations (
 session_id TEXT NOT NULL, artifact TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
 ai_context TEXT NOT NULL DEFAULT '', PRIMARY KEY(session_id,artifact));
CREATE TABLE IF NOT EXISTS studio_expectations (
 session_id TEXT NOT NULL, artifact TEXT NOT NULL, spec TEXT NOT NULL, PRIMARY KEY(session_id,artifact));
CREATE TABLE IF NOT EXISTS studio_changesets (cs_id TEXT PRIMARY KEY, session_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_selections (
 session_id TEXT PRIMARY KEY, draft_revision TEXT NOT NULL, roots TEXT NOT NULL,
 candidates TEXT NOT NULL, staged TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_selected_proposals (proposal_id TEXT PRIMARY KEY, session_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, revision INTEGER NOT NULL,
 event TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS studio_events_session ON studio_events(session_id,seq);
CREATE TABLE IF NOT EXISTS studio_releases (
 version INTEGER NOT NULL, query_id TEXT NOT NULL, signature TEXT NOT NULL, schema_hash TEXT NOT NULL,
 session_id TEXT NOT NULL, PRIMARY KEY(version,query_id));
CREATE INDEX IF NOT EXISTS studio_releases_query ON studio_releases(query_id,signature);
"""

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
        owned = c.execute("SELECT 1 FROM studio_changesets WHERE cs_id=?", (cs_id,)).fetchone()
    if owned:
        from ..store import PermissionDenied
        raise PermissionDenied("Review and publish this managed change set in its Knowledge Studio session")


def shared_sessions(cs_id):
    with catalog_conn() as c:
        return [r[0] for r in c.execute("""SELECT s.id FROM studio_sessions s JOIN studio_selections d
                ON d.session_id=s.id WHERE s.cs_id=? AND d.roots!='[]' AND s.state NOT IN ('cancelled','published')
                ORDER BY s.id""", (cs_id,))]


def active_sessions(domain: str) -> list[str]:
    """Knowledge Studio sessions on a domain that have not finished: they would recreate a removed domain."""
    with catalog_conn() as c:
        return [r[0] for r in c.execute("SELECT id FROM studio_sessions WHERE domain=? AND state NOT IN "
                                        "('cancelled','published') ORDER BY id", (domain,))]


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
    with catalog_conn() as c:
        row = c.execute("SELECT * FROM studio_sessions WHERE id=?", (sid,)).fetchone()
    if not row:
        raise MissingSession("Modeling session not found")
    return record(row)


def items(sid: str):
    with catalog_conn() as c:
        return [record(r) for r in c.execute("""
          SELECT i.*,a.sql,a.connection,a.dialect,e.spec AS expected,h.cases AS holdouts,
                 COALESCE(n.label,'') AS label,COALESCE(n.description,'') AS description,COALESCE(n.ai_context,'') AS ai_context
          FROM studio_items i JOIN studio_artifacts a ON a.id=i.artifact
          LEFT JOIN studio_annotations n ON n.session_id=i.session_id AND n.artifact=i.artifact
          LEFT JOIN studio_holdouts h ON h.session_id=i.session_id AND h.artifact=i.artifact
          LEFT JOIN studio_expectations e ON e.session_id=i.session_id AND e.artifact=i.artifact WHERE i.session_id=? ORDER BY i.rowid""", (sid,))]


def events(sid: str, after=0):
    with catalog_conn() as c:
        return [record(r) for r in c.execute("SELECT * FROM studio_events WHERE session_id=? AND seq>? ORDER BY seq LIMIT 100",
                                             (sid, after))]


def update(sid: str, event: str, actor: str, data=None, **fields):
    from ..store import now
    from .. import ai
    stamp = now()
    fields["updated_at"] = stamp
    with catalog_conn() as c:
        c.execute("UPDATE studio_sessions SET revision=revision+1," + ",".join(f"{k}=?" for k in fields) + " WHERE id=?",
                  [*(json.dumps(v) if k in JSON_FIELDS and v is not None else v for k, v in fields.items()), sid])
        c.execute("""INSERT INTO studio_events(session_id,revision,event,actor,at,data)
                     SELECT id,revision,?,?,?,? FROM studio_sessions WHERE id=?""",
                  (event, actor, stamp, json.dumps(data or {}), sid))
    span = ai.current().telemetry.start_call("studio." + event, "workflow", input={"session": sid})
    span.finish(output={"session": sid})
