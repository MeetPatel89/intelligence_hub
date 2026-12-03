"""Live progress events: ordered, nested, timed, free when nobody listens, and able to stop a run."""
import threading

import pytest

from ihub_semantic import progress, tracing
from ihub_semantic.assistant import TOOL_LABELS, TOOL_SPECS, tool_label
from ihub_semantic.budgets import BudgetStop


def listened(work, cancelled=None):
    events = []
    with progress.listen(events.append, cancelled):
        work()
    return events


def test_steps_report_start_and_end_in_order_with_depth_and_duration():
    def work():
        with progress.step("Outer", "  a\n detail "):
            progress.thought("I will look.", "note")
            with progress.step("Inner") as inner:
                inner["error"] = "Unknown table"
    events = listened(work)
    assert [(e["type"], e.get("label"), e.get("state")) for e in events] == [
        ("step", "Outer", "start"), ("thought", None, None), ("step", "Inner", "start"),
        ("step", "Inner", "error"), ("step", "Outer", "done")]
    outer, _, inner, inner_end, outer_end = events
    assert outer["detail"] == "a detail"
    assert (outer["depth"], inner["depth"]) == (0, 1)
    assert inner_end["id"] == inner["id"] and inner_end["error"] == "Unknown table"
    assert all(e["duration_ms"] >= 0 for e in (inner_end, outer_end))
    assert events[1] == {"type": "thought", "source": "note", "text": "I will look."}


def test_an_exception_ends_the_step_and_still_raises():
    def work():
        with progress.step("Fails"):
            raise RuntimeError("secret provider detail")
    events = []
    with progress.listen(events.append), pytest.raises(RuntimeError):
        work()
    assert events[-1]["state"] == "error" and "error" not in events[-1]


def test_nothing_happens_without_a_listener():
    with progress.step("Alone") as record:
        record["error"] = "ignored"
    progress.thought("unseen", "note")
    progress.check()


def test_a_broken_listener_never_fails_the_run():
    def broken(_):
        raise ValueError("listener bug")
    with progress.listen(broken):
        with progress.step("Still runs"):
            pass


def test_check_stops_the_run_once_cancelled():
    cancelled = threading.Event()
    with progress.listen(lambda e: None, cancelled):
        progress.check()
        cancelled.set()
        with pytest.raises(BudgetStop) as stop:
            progress.check()
    assert stop.value.reason == "stopped"


def test_a_stop_inside_a_step_ends_it_as_stopped():
    events = []
    with progress.listen(events.append), pytest.raises(BudgetStop):
        with progress.step("Thinking"):
            raise BudgetStop("stopped", "Stopped at your request.")
    assert events[-1]["state"] == "stopped"


def test_trace_spans_are_reported_by_name_only():
    def work():
        with tracing.collect(), tracing.span("Run SQL", dialect="sqlite") as step:
            step["rows"] = 3
    events = listened(work)
    assert [(e["label"], e["state"]) for e in events] == [("Run SQL", "start"), ("Run SQL", "done")]
    assert all("detail" not in e for e in events)
    with tracing.span("Untraced"):  # No trace and no listener: nothing to do.
        pass


def test_every_tool_has_a_label_and_a_short_detail():
    assert set(TOOL_LABELS) == {t.name for t in TOOL_SPECS}
    assert tool_label("check_cardinality", {"dataset": "licenses", "target": "producers"}) == (
        "Checking how two datasets match", "licenses → producers")
    assert tool_label("profile_column", {"dataset": "licenses", "column": "status"})[1] == "licenses.status"
    assert tool_label("search_catalog", {"query": 5}) == ("Searching the catalog", None)
    assert tool_label("unknown", "not a dict") == ("Using unknown", None)
