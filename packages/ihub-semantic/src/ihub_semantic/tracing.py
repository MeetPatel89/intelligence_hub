"""A developer trace of one answer: timed steps, what retrieval ranked, and what the planner model saw.

Collection is opt-in per request and costs nothing when off: `span` and `add` do nothing unless a
`collect()` block is active in the current context. Each span is also a live progress step (see `progress`),
reported by name and duration only: its details stay in the developer trace. Nothing here is stored; the caller returns the trace
with the answer. Model prompts and outputs are capped at TEXT_LIMIT characters each.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter

from . import progress

TEXT_LIMIT = 20_000


@dataclass
class Trace:
    started: float = field(default_factory=perf_counter)
    spans: list[dict] = field(default_factory=list)
    retrieval: list[dict] = field(default_factory=list)
    planner: dict | None = None
    depth: int = 0

    def elapsed_ms(self, since: float | None = None) -> float:
        return round((perf_counter() - (self.started if since is None else since)) * 1000, 2)


_current = ContextVar[Trace | None]("answer_trace", default=None)


def active() -> Trace | None:
    return _current.get()


@contextmanager
def collect():
    """Collect a trace for the code run inside the block."""
    trace = Trace()
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


@contextmanager
def span(name: str, **detail):
    """Time one step. The yielded dict takes details learned during the step."""
    with progress.step(name):
        trace = _current.get()
        if trace is None:
            yield {}
            return
        with _timed(trace, name, detail) as record:
            yield record


@contextmanager
def _timed(trace: Trace, name: str, detail: dict):
    record = {"name": name, "start_ms": trace.elapsed_ms(), "duration_ms": None, "depth": trace.depth,
              "status": "ok", "detail": {k: v for k, v in detail.items() if v is not None}}
    trace.spans.append(record)
    trace.depth += 1
    began = perf_counter()
    try:
        yield record["detail"]
    except Exception as exc:
        record["status"] = "error"
        record["detail"]["error"] = str(exc)[:300] or type(exc).__name__
        raise
    finally:
        trace.depth -= 1
        record["duration_ms"] = trace.elapsed_ms(began)


def add_retrieval(purpose: str, result: dict, candidates: list[dict], **detail) -> None:
    """Record what one retrieval ranked: its mode, warnings and every candidate considered."""
    trace = _current.get()
    if trace is not None:
        trace.retrieval.append({"purpose": purpose, "mode": result.get("mode"), "warnings": result.get("warnings", []),
                                **detail, "candidates": candidates})


def set_planner(info: dict) -> None:
    """Record which planner ran and, for the model planner, the context and each attempt."""
    trace = _current.get()
    if trace is not None:
        def cap(text):
            return text if not isinstance(text, str) or len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + " …(truncated)"
        llm = info.get("llm")
        if llm:
            info = {**info, "llm": {**llm, "system": cap(llm.get("system")), "context": cap(llm.get("context")),
                                    "attempts": [{**a, "output": cap(a.get("output"))} for a in llm.get("attempts", [])]}}
        trace.planner = info


def export(trace: Trace, usage: dict | None) -> dict:
    """The trace as JSON for the answer."""
    return {"duration_ms": trace.elapsed_ms(), "spans": trace.spans, "retrieval": trace.retrieval,
            "planner": trace.planner, "usage": usage}
