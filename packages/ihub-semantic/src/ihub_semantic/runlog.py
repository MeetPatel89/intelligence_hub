"""Keep a record of every run of the modeling assistant and the answering agent.

`record` wraps one run. It collects the run's trace (see `tracing`), and stores it with who asked, what was
asked, how the run ended and what it cost. The record is added when the run begins and completed when it
ends, however it ends. Storing never fails a run.

A stored run has two parts:

- `meta` holds no text: identifiers, names of tools and datasets, counts, sizes, durations, statuses, scores
  and error types. It is always stored.
- `content` holds every body: prompts, messages, tool arguments and results, tool definitions, SQL and its
  parameters, the question and the reply, the rows of an answer, error messages. In `meta` each body is a
  stub naming its size and the key it is stored under, so a body repeated across model calls is stored once.

With `Services.run_content` off, or after retention pruned it, a run has no content and is otherwise the
same. A model's opaque continuation data (`Message.provider_data`) is never stored, only its size. An answer
keeps the rows the person was shown: all of them unless `Services.run_result_rows` says fewer, and never
more than `ROWS_LIMIT` characters. It keeps the summary written above them as content too.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from importlib import metadata
import json
import logging

from . import ai, progress, run_store, tracing
from .budgets import BudgetStop

logger = logging.getLogger(__name__)

TEXT_LIMIT = 200_000
# The rows of one answer, encoded. Whole rows are kept up to this size, so a kept result is still a table.
ROWS_LIMIT = 2_000_000
# Values under these keys identify or classify something. They are not what a person or a model wrote.
INLINE = frozenset({
    "name", "kind", "status", "tool", "mode", "dialect", "planner", "used", "requested", "outcome", "chosen",
    "tier", "trigger", "role", "ref", "id", "call_id", "tool_call_id", "model", "purpose", "title", "label",
    "domain", "change_set", "decision", "datasets", "type", "element", "target", "route", "verified_query",
    "columns", "names", "proposals", "questions", "suggestions", "inputs", "prompt_digest", "use", "finish_reason",
    "response_id", "served_model", "dimension_id", "task", "artifact", "carried", "turn",
})
# Kept whole as one body: their structure belongs to whoever wrote them.
BODIES = frozenset({"arguments", "result", "params", "parameters", "overrides", "query", "specs", "rows",
                    "observations"})
# Already free of text: usage rows, limits and prices.
RAW = frozenset({"usage", "window", "limits", "prices"})
_STOPS = {"completed": "ok", "stopped": "stopped", "provider_error": "error"}


class Content:
    """The bodies of one run, each stored once under a key made from its text."""

    def __init__(self, keep: bool):
        self.keep = keep
        self.bodies: dict[str, object] = {}

    def text(self, value: str) -> dict:
        size = len(value)
        if size > TEXT_LIMIT:
            value = value[:TEXT_LIMIT] + " …(truncated)"
        return {"$text": self._put(value, value), "chars": size}

    def body(self, value, limit: int = TEXT_LIMIT) -> dict:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, sort_keys=True)
        if len(encoded) > limit:
            value = encoded[:limit] + " …(truncated)"
        return {"$json": self._put(encoded, value), "bytes": len(encoded.encode("utf-8"))}

    def _put(self, encoded: str, value) -> str:
        key = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
        if self.keep:
            self.bodies[key] = value
        return key

    def seal(self, value, key: str | None = None):
        """`value` with every body replaced by its stub. What stays is safe to keep without content."""
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if key in RAW:
            return value
        if key in BODIES:
            # Result rows were already cut to whole rows that fit (see `answer_summary`).
            return self.text(value) if isinstance(value, str) else self.body(value, ROWS_LIMIT if key == "rows" else TEXT_LIMIT)
        if isinstance(value, str):
            return value if key in INLINE else self.text(value)
        if isinstance(value, dict):
            return {str(k): self.seal(v, str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.seal(v, key) for v in value]
        return self.text(str(value))


class Run:
    """One run being recorded. The code that runs it says how it ended and what it produced."""

    def __init__(self, run_id: str | None):
        self.id = run_id
        self.trace: tracing.Trace | None = None
        self.status: str | None = None
        self.error: BaseException | None = None
        self.output: dict = {}
        self.facts: dict = {}
        self.transport: str | None = None

    def fail(self, error: BaseException) -> None:
        """Keep an error the run handled itself."""
        self.error = error

    def finish(self, status: str = "ok", output: dict | None = None, **facts) -> None:
        self.status = status
        self.output = output or {}
        self.facts.update(facts)


_recording = ContextVar[Run | None]("run_record", default=None)


def fail(error: BaseException) -> None:
    """Keep, on the run being recorded, an error that the code which met it handled itself."""
    run = _recording.get()
    if run is not None:
        run.fail(error)


def status_of(stop_reason: str) -> str:
    """How a run ended, from the accountant's stop reason: any limit it reached is `limit`."""
    return _STOPS.get(stop_reason, "limit")


def _leading(rows: list, keep: int | None) -> list:
    """The first rows of a result: at most `keep` of them, and as many whole rows as fit in ROWS_LIMIT."""
    kept, size = [], 2
    for row in rows if keep is None else rows[:keep]:
        size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str)) + 1
        if size > ROWS_LIMIT:
            break
        kept.append(row)
    return kept


def answer_summary(result: dict, keep: int | None = None) -> dict:
    """What an answer was, with the rows the person was shown: all of them, or the first `keep`."""
    keys = ("error", "element", "unanswerable", "planner", "routing", "sql", "params", "row_count", "truncated", "grain",
            "model_version", "notes", "approved", "dimension")
    out = {k: result[k] for k in keys if result.get(k) is not None}
    out["columns"] = [str(c.get("label", c.get("key")) if isinstance(c, dict) else c) for c in result.get("columns") or []]
    out["steps"] = [{k: s.get(k) for k in ("kind", "element", "text", "use")} for s in result.get("steps") or []]
    out["suggestions"] = [s.get("name") for s in result.get("suggestions") or []]
    out["inputs"] = [p.get("name") for p in result.get("inputs") or []]
    if isinstance(result.get("rows"), list):
        rows = _leading(result["rows"], keep)
        out["rows_kept"] = len(rows)
        if keep != 0:
            out["rows"] = rows
    if isinstance(result.get("summary"), dict):
        # What was written above the rows (`insight`). Its words are content, like the rows they describe.
        out["summary"] = result["summary"]
    return out


@contextmanager
def record(agent: str, account, *, user: dict, domain: str | None = None, cs_id: str | None = None,
           session: str | None = None, input: dict | None = None, transport: str | None = None):
    """Record the run inside the block under the accountant's run ID. `transport` says how the run was
    started when no request waited on it, such as `background`.

    The yielded `Run` takes the outcome (`finish`) and errors the run handled itself (`fail`). An exception
    that leaves the block is recorded and raised again. Inside another recorded run this does nothing: the
    outer run records the work."""
    if _recording.get() is not None:
        yield Run(None)
        return
    run = Run(account.run_id)
    run.transport = transport
    capture = ai.current().run_content
    given = dict(input or {})
    text = given.get("text")
    title = " ".join(text.split())[:200] if capture and isinstance(text, str) and text.strip() else None
    _safely(run_store.start, {
        "id": run.id, "agent": agent, "status": "running", "started_at": run_store.timestamp(datetime.now(timezone.utc)),
        "author": user.get("name"), "role": user.get("role"), "domain": domain, "change_set_id": cs_id,
        "session_id": session, "title": title, "content_state": "captured" if capture else "off"})
    with ExitStack() as stack:
        token = _recording.set(run)
        stack.callback(_recording.reset, token)
        # A trace someone is already collecting takes this run's steps too.
        run.trace = tracing.active() or stack.enter_context(tracing.collect())
        # Registered last, so it runs first: while the trace and the live listener are still in place.
        stack.callback(_safely, _save, run, account, given, capture, domain, cs_id)
        try:
            yield run
        except BudgetStop as exc:
            run.status, run.error = ("stopped" if exc.reason == "stopped" else "limit"), exc
            raise
        except BaseException as exc:
            run.status, run.error = "error", exc
            raise


def _safely(work, *args) -> None:
    try:
        work(*args)
    except Exception:
        logger.exception("Could not store the run record")


def _message(message, content: Content) -> dict:
    out: dict = {"role": message.role}
    if message.text:
        out["text"] = content.text(message.text)
    if message.tool_calls:
        out["tool_calls"] = [{"id": c.id, "name": c.name, "arguments": content.text(c.arguments)} for c in message.tool_calls]
    if message.tool_call_id:
        out["tool_call_id"] = message.tool_call_id
    if message.reasoning:
        out["reasoning"] = [content.text(summary) for summary in message.reasoning]
    if message.provider_data:
        # Opaque continuation state is replayed to the provider and never kept here.
        out["opaque_bytes"] = len(json.dumps(message.provider_data, default=str).encode("utf-8"))
    return out


def _error(error: BaseException, content: Content) -> dict:
    out = {"type": type(error).__name__, "message": content.text(str(error)[:2000])}
    if isinstance(error, BudgetStop):
        out["reason"] = error.reason
    return out


def _call(call: dict, content: Content) -> dict:
    row = {k: v for k, v in call["row"].items() if k != "run_id"}
    out = {"span": call["span"], "start_ms": call["start_ms"], "operation": row.get("operation"), "usage": row}
    request, response, error = call["request"], call["response"], call["error"]
    if request is not None:
        out.update(max_output_tokens=request.max_output_tokens, json_output=request.json_output,
                   messages=[_message(m, content) for m in request.messages])
        if request.tools:
            out["tools"] = {"names": [t.name for t in request.tools],
                            "specs": content.body([asdict(t) for t in request.tools])}
    if response is not None and request is not None:
        out["reply"] = _message(response.message, content)
        out.update({k: getattr(response, k, None) for k in ("finish_reason", "response_id", "served_model")})
    if error is not None:
        out["error"] = _error(error, content)
    return out


def _step(span: dict, content: Content) -> dict:
    out = {k: span[k] for k in ("id", "name", "kind", "start_ms", "duration_ms", "depth", "status", "live")}
    if span["shown"]:
        out["shown"] = content.text(span["shown"])
    out["detail"] = content.seal(span["detail"])
    out["data"] = content.seal(span["data"])
    return out


def _environment(account, transport: str | None = None) -> dict:
    try:
        version = metadata.version("ihub-semantic")
    except metadata.PackageNotFoundError:
        version = None
    profile = account.profile
    return {"version": version, "transport": transport or ("stream" if progress.listening() else "json"),
            "abandoned": progress.cancelled(), "context_window": profile.context_window,
            "limits": json.loads(json.dumps(asdict(account.limits), default=str)),
            "prices": json.loads(json.dumps(asdict(profile.prices), default=str)) if profile.prices else None}


def _save(run: Run, account, given: dict, capture: bool, domain: str | None, cs_id: str | None) -> None:
    trace = run.trace
    content = Content(capture)
    summary = account.summary()
    calls = [_call(c, content) for c in trace.calls]
    steps = [_step(s, content) for s in trace.spans]
    tools = [s for s in trace.spans if s["kind"] == "tool"]
    facts = dict(run.facts)
    status = run.status or "ok"
    usage = {k: v for k, v in summary.items() if k != "calls"}
    meta = {"v": run_store.VERSION, "input": content.seal(given), "output": content.seal(run.output),
            "facts": content.seal(facts), "error": _error(run.error, content) if run.error is not None else None,
            "steps": steps, "calls": calls, "usage": usage, "environment": _environment(account, run.transport)}
    chat = next((c["usage"].get("model") for c in calls if c["operation"] == "chat"), None)
    provider = summary["provider_usage"]
    run_store.finish(run.id, {
        "status": status, "duration_ms": trace.elapsed_ms(), "domain": facts.get("domain", domain),
        "change_set_id": facts.get("change_set", cs_id), "model": chat,
        "model_calls": summary["model_calls"], "tool_calls": len(tools),
        "tool_errors": sum(s["status"] == "error" for s in tools),
        "input_tokens": provider.get("input_tokens"), "output_tokens": provider.get("output_tokens"),
        "execution_tokens": summary["execution_tokens"], "cost_micro_usd": summary["cost_micro_usd"],
        "error": type(run.error).__name__ if run.error is not None else None,
    }, meta, content.bodies if capture else None)
