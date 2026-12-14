"""Stored agent runs, apart from the catalog: in their own SQLite file beside it, or in tables of the
deployment's PostgreSQL or Azure SQL database (`storage`).

A run is a row of facts to list and filter by, a compressed `meta` document that holds no text, and one
`run_content` row with every body the run read or wrote (see `runlog`). Keeping the content apart means a list
never reads it and pruning is a delete. The catalog's tables hold none of it.

Writes are short and never wait long for a lock: a record that cannot be written is lost, not the run.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import zlib

import sqlalchemy as sa

from . import config, storage
from .storage.tables import RUNS, agent_runs as runs, run_content

VERSION = 1
COLUMNS = ("id", "agent", "status", "started_at", "duration_ms", "author", "role", "domain", "change_set_id",
           "session_id", "model", "model_calls", "tool_calls", "tool_errors", "input_tokens", "output_tokens",
           "execution_tokens", "cost_micro_usd", "error", "title", "content_state")
# A run that ended without an answer the person could use.
FAILED = ("error", "limit", "interrupted")


def timestamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _pack(value) -> bytes:
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def _unpack(blob):
    return json.loads(zlib.decompress(blob)) if blob else None


@contextmanager
def _conn():
    db = storage.database("runs", config.RUNS_DB)
    db.ready(RUNS, "runs", VERSION)
    with db.connect() as conn:
        yield conn


def start(row: dict) -> None:
    """Add a run as it begins, so one that never ends is still on record."""
    with _conn() as c:
        c.upsert(runs, row)


def finish(run_id: str, facts: dict, meta: dict, content: dict | None) -> None:
    with _conn() as c:
        c.execute(runs.update().where(runs.c.id == run_id).values(**facts, meta=_pack(meta)))
        if content is not None:
            c.upsert(run_content, {"run_id": run_id, "body": _pack(content)})


def _where(c, agent=None, status=None, author=None, q=None, session=None, since=None) -> list:
    clauses = [runs.c[column] == value
               for column, value in (("agent", agent), ("author", author), ("session_id", session)) if value]
    if status == "failed":
        clauses.append(runs.c.status.in_(FAILED))
    elif status:
        clauses.append(runs.c.status == status)
    if q:
        # Letters match whatever their case, on every database. SQL Server reads "[" as a pattern too.
        special = "\\%_[" if c.database.dialect == "mssql" else "\\%_"
        pattern = "".join("\\" + ch if ch in special else ch for ch in q.lower())
        clauses.append(sa.func.lower(runs.c.title).like(f"%{pattern}%", escape="\\"))
    if since:
        clauses.append(runs.c.started_at >= since)
    return clauses


def _count(condition):
    return sa.func.sum(sa.case((condition, 1), else_=0))


def list_runs(*, offset: int = 0, limit: int = 50, **filters) -> dict:
    """Runs matching the filters, newest first, with the total and the figures for all of them."""
    with _conn() as c:
        where = _where(c, **filters)
        rows = c.all(sa.select(*(runs.c[name] for name in COLUMNS)).where(*where)
                     .order_by(runs.c.started_at.desc(), runs.c.id).limit(limit).offset(offset))
        totals = c.one(sa.select(
            sa.func.count().label("runs"), _count(runs.c.status.in_(FAILED)).label("failed"),
            sa.func.sum(runs.c.execution_tokens).label("tokens"), sa.func.sum(runs.c.cost_micro_usd).label("cost_micro_usd"),
            _count(runs.c.cost_micro_usd.is_(None) & (runs.c.model_calls > 0)).label("unpriced")).where(*where))
        durations = c.column(sa.select(runs.c.duration_ms).where(*where, runs.c.duration_ms.is_not(None))
                             .order_by(runs.c.duration_ms))
        authors = c.column(sa.select(runs.c.author).where(runs.c.author.is_not(None)).distinct().order_by(runs.c.author))

    def at(share):
        return durations[min(len(durations) - 1, int(len(durations) * share))] if durations else None
    stats = {"runs": totals["runs"], "failed": totals["failed"] or 0, "tokens": totals["tokens"] or 0,
             "cost_micro_usd": totals["cost_micro_usd"], "unpriced": totals["unpriced"] or 0,
             "median_ms": at(.5), "p95_ms": at(.95)}
    return {"runs": [dict(r) for r in rows], "total": totals["runs"], "stats": stats, "authors": authors}


def get(run_id: str) -> dict | None:
    """One run with its document and, when it was captured and not yet pruned, its content."""
    with _conn() as c:
        row = c.one(sa.select(runs).where(runs.c.id == run_id))
        if row is None:
            return None
        body = c.scalar(sa.select(run_content.c.body).where(run_content.c.run_id == run_id))
        run = {k: row[k] for k in COLUMNS}
        run.update(meta=_unpack(row["meta"]), content=_unpack(body) if body else None)
        siblings = c.all(sa.select(runs.c.id, runs.c.status, runs.c.started_at, runs.c.title)
                         .where(runs.c.session_id == row["session_id"])
                         .order_by(runs.c.started_at, runs.c.id)) if row["session_id"] else []
        run["session"] = [dict(s) for s in siblings]
    return run


def prune(days: int) -> int:
    """Drop the content of runs older than `days`. The run stays, as it would have been stored without
    content. Returns how many runs were pruned."""
    cutoff = timestamp(datetime.now(timezone.utc) - timedelta(days=days))
    with _conn() as c:
        c.execute(run_content.delete().where(run_content.c.run_id.in_(
            sa.select(runs.c.id).where(runs.c.started_at < cutoff))))
        return c.execute(runs.update().where(runs.c.started_at < cutoff, runs.c.content_state == "captured")
                         .values(content_state="pruned", title=None)).rowcount


def interrupt() -> int:
    """Mark runs that were still running when the server last stopped. Call once at startup."""
    with _conn() as c:
        return c.execute(runs.update().where(runs.c.status == "running").values(status="interrupted")).rowcount


def clear() -> None:
    storage.require_emptying(storage.database("runs", config.RUNS_DB), "recorded runs")
    with _conn() as c:
        c.execute(run_content.delete())
        c.execute(runs.delete())
