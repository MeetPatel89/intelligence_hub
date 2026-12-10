"""The record of one run: timed steps, model calls, what retrieval ranked and the SQL that ran.

Recording costs nothing when off: `span`, `set_planner` and the `add_*` functions do nothing unless a
`collect()` block is active in the current context. Each span is also a live progress step (see `progress`),
reported by name and duration only: what a step read or wrote stays in the record.

Two readers use a record. `export` gives a developer the timings, retrieval and planner context of one answer
with the answer itself. `runlog` stores the whole record of every assistant and answering run, including the
bodies kept in each step's `data`, which `export` never returns. Model prompts and outputs in the exported
planner context are capped at TEXT_LIMIT characters each.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import RLock
from time import perf_counter

from . import progress
from .budgets import BudgetStop

TEXT_LIMIT = 20_000
_EXPORTED = ("name", "start_ms", "duration_ms", "depth", "status")


@dataclass
class Trace:
    started: float = field(default_factory=perf_counter)
    spans: list[dict] = field(default_factory=list)
    retrieval: list[dict] = field(default_factory=list)
    planner: dict | None = None
    calls: list[dict] = field(default_factory=list)
    open: list[dict] = field(default_factory=list)  # the steps running now, outermost first
    lock: RLock = field(default_factory=RLock, repr=False)

    def elapsed_ms(self, since: float | None = None) -> float:
        return round((perf_counter() - (self.started if since is None else since)) * 1000, 2)

    def step(self, name: str, kind: str, shown: str | None, detail: dict, *, live: bool = True) -> dict:
        """Add a step. `detail` holds short facts; `data` takes the bodies the step read or wrote."""
        with self.lock:
            record = {"id": len(self.spans), "name": name, "kind": kind, "start_ms": self.elapsed_ms(),
                      "duration_ms": None, "depth": len(self.open), "status": "ok", "shown": shown, "live": live,
                      "detail": {k: v for k, v in detail.items() if v is not None}, "data": {}}
            self.spans.append(record)
        return record


_current = ContextVar[Trace | None]("answer_trace", default=None)


def active() -> Trace | None:
    return _current.get()


@contextmanager
def collect():
    """Record the code run inside the block."""
    trace = Trace()
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


@contextmanager
def span(name: str, *, shown: str | None = None, kind: str = "step", **detail):
    """Time one step, which is also a live progress step with `shown` as its visible detail.

    The yielded dict takes short facts learned during the step. Setting its `error` ends the step as failed,
    live and in the record."""
    with progress.step(name, shown) as live:
        trace = _current.get()
        if trace is None:
            yield live
            return
        with _timed(trace, name, kind, shown, detail) as facts:
            yield facts
        if isinstance(facts.get("error"), str):
            live["error"] = facts["error"]


@contextmanager
def _timed(trace: Trace, name: str, kind: str, shown: str | None, detail: dict):
    record = trace.step(name, kind, shown, detail)
    trace.open.append(record)
    began = perf_counter()
    try:
        yield record["detail"]
    except BudgetStop as exc:
        record["status"] = "stopped" if exc.reason == "stopped" else "limit"
        raise
    except Exception as exc:
        record["status"] = "error"
        record["detail"]["error"] = str(exc)[:300] or type(exc).__name__
        raise
    finally:
        if record in trace.open:
            trace.open.remove(record)
        if record["status"] == "ok" and isinstance(record["detail"].get("error"), str):
            record["status"] = "error"
        record["duration_ms"] = trace.elapsed_ms(began)


def add_step(name: str, *, kind: str = "step", status: str = "ok", duration_ms: float = 0, data: dict | None = None,
             **detail) -> None:
    """Record a step that is not shown live: something the run did between the steps a person watches."""
    trace = _current.get()
    if trace is not None:
        record = trace.step(name, kind, None, detail, live=False)
        record.update(status=status, duration_ms=duration_ms)
        record["start_ms"] = max(0, round(record["start_ms"] - duration_ms, 2))
        record["data"].update(data or {})


def attach(**data) -> None:
    """Keep bodies the running step read or wrote: arguments, results, prompts. They stay in the record."""
    trace = _current.get()
    if trace is not None and trace.open:
        trace.open[-1]["data"].update(data)


def add_call(row: dict, request=None, response=None, error: BaseException | None = None) -> None:
    """Record one model or embedding call: its usage row and, for a chat call, the request as sent and the
    response or the error it ended with."""
    trace = _current.get()
    if trace is not None:
        with trace.lock:
            trace.calls.append({"span": trace.open[-1]["id"] if trace.open else None,
                                "start_ms": max(0, round(trace.elapsed_ms() - (row.get("duration_ms") or 0), 2)),
                                "row": dict(row), "request": request, "response": response, "error": error})


def add_sql(sql: str, params, *, rows: int | None = None, truncated: bool = False, duration_ms: float = 0,
            error: str | None = None) -> None:
    """Record one statement run on the source, on the step that ran it."""
    trace = _current.get()
    if trace is None:
        return
    entry = {"sql": sql, "params": list(params), "rows": rows, "truncated": truncated, "duration_ms": duration_ms}
    if error:
        entry["error"] = error
    if trace.open:
        with trace.lock:
            trace.open[-1]["data"].setdefault("statements", []).append(entry)
    else:
        add_step("Run SQL", kind="sql", status="error" if error else "ok", duration_ms=duration_ms,
                 data={"statements": [entry]})


def add_retrieval(purpose: str, result: dict, candidates: list[dict], **detail) -> None:
    """Record what one retrieval ranked: its mode, warnings and the candidates it kept. `considered` in `detail`
    says how many were in scope when that is more."""
    trace = _current.get()
    if trace is not None:
        entry = {"purpose": purpose, "mode": result.get("mode"), "warnings": result.get("warnings", []),
                 **detail, "candidates": candidates}
        with trace.lock:
            trace.retrieval.append(entry)
            if trace.open:
                trace.open[-1]["data"].setdefault("retrieval", []).append(entry)


def set_planner(info: dict) -> None:
    """Record which planner ran and, for the model planner, the context and each attempt."""
    trace = _current.get()
    if trace is not None:
        def cap(text):
            return text if not isinstance(text, str) or len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + " …(truncated)"
        attach(planner=info)
        llm = info.get("llm")
        if llm:
            info = {**info, "llm": {**llm, "system": cap(llm.get("system")), "context": cap(llm.get("context")),
                                    "attempts": [{**a, "output": cap(a.get("output"))} for a in llm.get("attempts", [])]}}
        trace.planner = info


def export(trace: Trace, usage: dict | None) -> dict:
    """The timings, retrieval and planner context as JSON for the answer. The bodies in `data` are left out."""
    spans = [{**{k: s[k] for k in _EXPORTED}, "detail": dict(s["detail"])} for s in trace.spans if s["live"]]
    return {"duration_ms": trace.elapsed_ms(), "spans": spans, "retrieval": trace.retrieval,
            "planner": trace.planner, "usage": usage}
