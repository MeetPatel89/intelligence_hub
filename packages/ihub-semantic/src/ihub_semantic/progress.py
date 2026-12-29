"""Live progress of one run: the steps it takes and the notes the model writes, for a person waiting on it.

Listening is opt-in per request and costs nothing when off: `step`, `thought` and `check` do nothing unless a
`listen()` block is active in the current context. Events carry labels and details, each within `DETAIL_LIMIT`:
a detail says what a step works on, in whole, so a person can open a long one; what the step read or returned is
never in an event. They are sent as the run happens. The stored record of a run is kept separately (see `tracing` and `runlog`).

Events:
- `{"type": "step", "id", "state": "start", "label", "depth", "detail"?}` when a step begins, then the same
  `id` with `state` "done", "error" or "stopped" and its `duration_ms` when it ends.
- `{"type": "thought", "source": "note" | "reasoning", "text"}` for text the model wrote while working:
  a note it wrote beside its tool calls, or a reasoning summary written by the provider.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import itertools
import logging
import threading
from time import perf_counter

from .budgets import BudgetStop

DETAIL_LIMIT = 2000  # a step's detail or error, whole unless longer; the panel folds a long one
THOUGHT_LIMIT = 4000

logger = logging.getLogger(__name__)


@dataclass
class Listener:
    callback: Callable[[dict], None]
    cancelled: threading.Event | None = None
    depth: int = 0
    ids: itertools.count = field(default_factory=lambda: itertools.count(1))

    def send(self, event: dict) -> None:
        try:
            self.callback(event)
        except Exception:  # A broken listener never fails the run it watches.
            logger.debug("Progress listener failed", exc_info=True)


_current = ContextVar[Listener | None]("progress_listener", default=None)


def _cut(text, limit: int) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


@contextmanager
def listen(callback: Callable[[dict], None], cancelled: threading.Event | None = None):
    """Send the progress of the code run inside the block to `callback`. Setting `cancelled` makes `check()`
    stop the run at its next checkpoint."""
    token = _current.set(Listener(callback, cancelled))
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def step(label: str, detail: str | None = None):
    """Report one step while it runs. Setting `error` on the yielded dict ends the step as failed."""
    listener = _current.get()
    if listener is None:
        yield {}
        return
    record: dict = {}
    sid, depth, began = next(listener.ids), listener.depth, perf_counter()
    start = {"type": "step", "id": sid, "state": "start", "label": label, "depth": depth}
    if (shown := _cut(detail, DETAIL_LIMIT)) is not None:
        start["detail"] = shown
    listener.send(start)
    listener.depth += 1
    state = "done"
    try:
        yield record
    except Exception as exc:
        state = "stopped" if isinstance(exc, BudgetStop) and exc.reason == "stopped" else "error"
        raise
    finally:
        listener.depth -= 1
        end = {"type": "step", "id": sid, "state": state, "label": label, "depth": depth,
               "duration_ms": round((perf_counter() - began) * 1000, 1)}
        if (error := _cut(record.get("error"), DETAIL_LIMIT)) is not None:
            end.update(state="error", error=error)
        listener.send(end)


def thought(text: str, source: str) -> None:
    """Report text the model wrote while working: a "note" beside tool calls or a "reasoning" summary."""
    listener = _current.get()
    if listener is not None and isinstance(text, str) and text.strip():
        text = text.strip()
        listener.send({"type": "thought", "source": source,
                       "text": text if len(text) <= THOUGHT_LIMIT else text[:THOUGHT_LIMIT - 1] + "…"})


def listening() -> bool:
    """Whether someone is watching this run as it happens."""
    return _current.get() is not None


def cancelled() -> bool:
    """Whether the person watching asked to stop, or left before the run ended."""
    listener = _current.get()
    return listener is not None and listener.cancelled is not None and listener.cancelled.is_set()


def check() -> None:
    """Stop the run here when the person watching it asked to stop."""
    if cancelled():
        raise BudgetStop("stopped", "Stopped at your request.")
