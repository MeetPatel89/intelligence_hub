"""Read the recorded runs of the modeling assistant, the answering agent, Knowledge Studio, the fill-in that
describes datasets, and investigations.

Runs are written by `ihub_semantic.runlog` and read here by developers and reviewers, who see everyone's runs.
Nothing here changes a run. Content leaves a run only through retention (`IHUB_RUN_RETENTION_DAYS`).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from ihub_semantic import conversation_store, run_store, store
from ihub_semantic.assistant_context import proposal_title
from ihub_semantic.investigation import history

from .auth import observer

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/runs", tags=["Agent runs"], dependencies=[Depends(observer)])

PERIODS = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}
Status = Literal["running", "ok", "unanswered", "error", "stopped", "limit", "interrupted", "failed"]


@router.get("")
def list_runs(agent: Literal["assistant", "answering", "studio", "describing", "investigation"] | None = None,
              status: Status | None = Query(default=None, description="`failed` is error, limit or interrupted."),
              author: str | None = Query(default=None, max_length=180),
              q: str | None = Query(default=None, max_length=200, description="Text in the question or message."),
              session: str | None = Query(default=None, max_length=64),
              period: Literal["1h", "24h", "7d", "30d"] | None = None,
              offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=200)):
    """Runs newest first, with the total and the figures (runs, failed, median and 95th-percentile duration,
    tokens, cost) for everything the filters match, and the users who have runs."""
    since = run_store.timestamp(datetime.now(timezone.utc) - PERIODS[period]) if period else None
    return run_store.list_runs(agent=agent, status=status, author=author, q=q and q.strip(), session=session,
                               since=since, offset=offset, limit=limit)


@router.get("/{run_id}")
def get_run(run_id: str):
    """One run: its facts, its document (`meta`), its content when captured and not yet pruned, the other runs
    of its conversation, and what people did about it."""
    run = run_store.get(run_id)
    if run is None:
        raise HTTPException(404, "No such run")
    run["feedback"] = feedback(run)
    return run


@router.get("/{run_id}/context/proposals/{pid}")
def proposal_context(run_id: str, pid: str, cs: str | None = None):
    """The proposal section of the first recorded assistant request, independent of later review decisions."""
    run = run_store.get(run_id, include_session=False)
    if not run or run["agent"] != "assistant" or (cs is not None and run["change_set_id"] != cs):
        raise HTTPException(404, "No matching assistant run")
    title = proposal_title(pid)
    meta = run["meta"] or {}
    part = next((p for step in meta.get("steps", []) if step["kind"] == "context"
                 for p in step["data"].get("parts", []) if p["title"] == title), None)
    if part is None:
        raise HTTPException(404, "This proposal was not in the run's context sections")
    if not part["kept"]:
        return {"state": "omitted"}
    if run["content_state"] != "captured":
        return {"state": run["content_state"]}
    call = next((c for c in meta.get("calls", []) if c["operation"] == "chat" and c.get("messages")), None)
    if not call:
        return {"state": "no_request"}
    system = next((m for m in call["messages"] if m["role"] == "system"), {})
    text = (run["content"] or {}).get(system.get("text", {}).get("$text"))
    if isinstance(text, str):
        # The builder writes one heading and one compact JSON line. Never return a partial body, a
        # neighbouring section, or text from another call when optional context was removed before sending.
        heading = f"## {title}\n"
        _, match, rest = ("\n\n" + text).partition("\n\n" + heading)
        body = rest.partition("\n")[0]
        if match and len(heading) + len(body) == part["chars"]:
            with suppress(ValueError):
                if isinstance(json.loads(body), dict):
                    return {"state": "available", "excerpt": heading + body}
    return {"state": "unavailable"}


def feedback(run: dict) -> dict:
    """Problem reports filed against the run, and the proposals and owner questions it created, as they
    stand now."""
    output = (run.get("meta") or {}).get("output") or {}
    proposals = [{k: p.get(k) for k in ("id", "kind", "element_id", "summary", "status", "change_set_id")}
                 for p in map(store.get_proposal, output.get("proposals") or []) if p]
    questions = [{k: q.get(k) for k in ("id", "about", "text", "ask_role", "status", "blocking")}
                 for q in map(store.get_question, output.get("questions") or []) if q]
    return {"corrections": store.corrections_for_run(run["id"]), "proposals": proposals, "questions": questions}


def _quietly(work, *args):
    try:
        return work(*args)
    except Exception:
        logger.exception("Run housekeeping failed")


async def _prune_hourly(days: int | None, conversation_days: int | None) -> None:
    while True:
        if days:
            pruned = await asyncio.to_thread(_quietly, run_store.prune, days)
            if pruned:
                logger.info("Pruned the content of %s runs older than %s days", pruned, days)
        if conversation_days:
            dropped = await asyncio.to_thread(_quietly, conversation_store.current().prune, conversation_days)
            if dropped:
                logger.info("Deleted %s conversations idle for %s days", dropped, conversation_days)
            dropped = await asyncio.to_thread(_quietly, history.prune, conversation_days)
            if dropped:
                logger.info("Deleted %s investigations older than %s days", dropped, conversation_days)
        await asyncio.sleep(3600)


@asynccontextmanager
async def housekeeping(retention_days: int | None, conversation_days: int | None = None):
    """While the server runs: mark the runs it was stopped under, and every hour drop run content past its
    retention, and conversations nobody has added to and investigations older than `conversation_days`."""
    await asyncio.to_thread(_quietly, run_store.interrupt)
    task = (asyncio.create_task(_prune_hourly(retention_days, conversation_days))
            if retention_days or conversation_days else None)
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
