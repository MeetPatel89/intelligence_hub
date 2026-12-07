"""Stored agent runs, in their own SQLite file beside the catalog.

A run is a row of facts to list and filter by, a compressed `meta` document that holds no text, and one
`run_content` row with every body the run read or wrote (see `runlog`). Keeping the content apart means a list
never reads it and pruning is a delete. The catalog database holds none of it.

Writes are short and never wait long for a lock: a record that cannot be written is lost, not the run.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import zlib

from . import config

VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
 id TEXT PRIMARY KEY, agent TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, duration_ms REAL,
 author TEXT, role TEXT, domain TEXT, change_set_id TEXT, session_id TEXT, model TEXT,
 model_calls INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0, tool_errors INTEGER NOT NULL DEFAULT 0,
 input_tokens INTEGER, output_tokens INTEGER, execution_tokens INTEGER NOT NULL DEFAULT 0, cost_micro_usd INTEGER,
 error TEXT, title TEXT, content_state TEXT NOT NULL, meta BLOB
);
CREATE INDEX IF NOT EXISTS agent_runs_started ON agent_runs(started_at DESC);
CREATE INDEX IF NOT EXISTS agent_runs_agent ON agent_runs(agent, started_at DESC);
CREATE INDEX IF NOT EXISTS agent_runs_session ON agent_runs(session_id, started_at);
CREATE TABLE IF NOT EXISTS run_content (run_id TEXT PRIMARY KEY, body BLOB NOT NULL);
"""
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
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.RUNS_DB, timeout=1)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA + f"PRAGMA user_version={VERSION};")
        conn.execute("PRAGMA synchronous=NORMAL")
        yield conn
        conn.commit()
    finally:
        conn.close()


def start(row: dict) -> None:
    """Add a run as it begins, so one that never ends is still on record."""
    with _conn() as c:
        c.execute(f"INSERT OR REPLACE INTO agent_runs ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                  tuple(row.values()))


def finish(run_id: str, facts: dict, meta: dict, content: dict | None) -> None:
    with _conn() as c:
        c.execute(f"UPDATE agent_runs SET {', '.join(f'{k}=?' for k in facts)}, meta=? WHERE id=?",
                  (*facts.values(), _pack(meta), run_id))
        if content is not None:
            c.execute("INSERT OR REPLACE INTO run_content (run_id, body) VALUES (?, ?)", (run_id, _pack(content)))


def _where(agent=None, status=None, author=None, q=None, session=None, since=None):
    clauses, args = [], []
    for column, value in (("agent", agent), ("author", author), ("session_id", session)):
        if value:
            clauses.append(f"{column}=?")
            args.append(value)
    if status == "failed":
        clauses.append(f"status IN ({', '.join('?' for _ in FAILED)})")
        args.extend(FAILED)
    elif status:
        clauses.append("status=?")
        args.append(status)
    if q:
        clauses.append("title LIKE ? ESCAPE '\\'")
        args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if since:
        clauses.append("started_at>=?")
        args.append(since)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), args


def list_runs(*, offset: int = 0, limit: int = 50, **filters) -> dict:
    """Runs matching the filters, newest first, with the total and the figures for all of them."""
    where, args = _where(**filters)
    with _conn() as c:
        rows = c.execute(f"SELECT {', '.join(COLUMNS)} FROM agent_runs{where} ORDER BY started_at DESC, id LIMIT ? OFFSET ?",
                         (*args, limit, offset)).fetchall()
        totals = c.execute(f"""SELECT count(*) AS runs, sum(status IN ({', '.join(repr(s) for s in FAILED)})) AS failed,
            sum(execution_tokens) AS tokens, sum(cost_micro_usd) AS cost_micro_usd,
            sum(cost_micro_usd IS NULL AND model_calls > 0) AS unpriced FROM agent_runs{where}""", args).fetchone()
        durations = [r[0] for r in c.execute(
            f"SELECT duration_ms FROM agent_runs{where}{' AND' if where else ' WHERE'} duration_ms IS NOT NULL ORDER BY duration_ms",
            args)]
        authors = [r[0] for r in c.execute("SELECT DISTINCT author FROM agent_runs WHERE author IS NOT NULL ORDER BY author")]

    def at(share):
        return durations[min(len(durations) - 1, int(len(durations) * share))] if durations else None
    stats = {"runs": totals["runs"], "failed": totals["failed"] or 0, "tokens": totals["tokens"] or 0,
             "cost_micro_usd": totals["cost_micro_usd"], "unpriced": totals["unpriced"] or 0,
             "median_ms": at(.5), "p95_ms": at(.95)}
    return {"runs": [dict(r) for r in rows], "total": totals["runs"], "stats": stats, "authors": authors}


def get(run_id: str) -> dict | None:
    """One run with its document and, when it was captured and not yet pruned, its content."""
    with _conn() as c:
        row = c.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        body = c.execute("SELECT body FROM run_content WHERE run_id=?", (run_id,)).fetchone()
        run = {k: row[k] for k in COLUMNS}
        run.update(meta=_unpack(row["meta"]), content=_unpack(body[0]) if body else None)
        siblings = c.execute("SELECT id, status, started_at, title FROM agent_runs WHERE session_id=? ORDER BY started_at, id",
                             (row["session_id"],)).fetchall() if row["session_id"] else []
        run["session"] = [dict(s) for s in siblings]
    return run


def prune(days: int) -> int:
    """Drop the content of runs older than `days`. The run stays, as it would have been stored without
    content. Returns how many runs were pruned."""
    cutoff = timestamp(datetime.now(timezone.utc) - timedelta(days=days))
    with _conn() as c:
        c.execute("DELETE FROM run_content WHERE run_id IN (SELECT id FROM agent_runs WHERE started_at<?)", (cutoff,))
        return c.execute("UPDATE agent_runs SET content_state='pruned', title=NULL "
                         "WHERE started_at<? AND content_state='captured'", (cutoff,)).rowcount


def interrupt() -> int:
    """Mark runs that were still running when the server last stopped. Call once at startup."""
    with _conn() as c:
        return c.execute("UPDATE agent_runs SET status='interrupted' WHERE status='running'").rowcount


def clear() -> None:
    with _conn() as c:
        c.execute("DELETE FROM run_content")
        c.execute("DELETE FROM agent_runs")
