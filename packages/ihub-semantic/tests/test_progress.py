"""Live progress events: ordered, nested, timed, free when nobody listens, and able to stop a run."""
import threading

import pytest

from ihub_semantic import progress, tracing
from ihub_semantic.assistant import Ctx, TOOL_LABELS, TOOL_SPECS, tool_label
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


def test_a_long_detail_or_error_arrives_whole_up_to_the_limit():
    long = "Join licenses to producers, then match the lookup codes. " * 9  # about 500 characters
    over = "x" * (progress.DETAIL_LIMIT + 50)

    def work():
        with progress.step("Reading the SQL", long) as step:
            step["error"] = long
        with progress.step("Reading the SQL", over) as step:
            step["error"] = over
    whole, whole_end, cut, cut_end = listened(work)
    assert whole["detail"] == whole_end["error"] == long.strip() and len(long) > 400
    for text in (cut["detail"], cut_end["error"]):
        assert len(text) == progress.DETAIL_LIMIT and text.endswith("…") and text.startswith("xxx")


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
    # A finding is staged by its number, and a person watching is shown what that finding is.
    ctx = Ctx(None, {"name": "j.doe", "role": "developer"})
    ctx.numbered[7] = {"title": "New relationship: Licenses → Producers"}
    staging = {"options": [{"finding_id": 7, "option_index": 0}, {"finding_id": 8, "option_index": 0}]}
    assert tool_label("apply_extraction_option", staging, ctx) == ("Staging a suggestion", "New relationship: Licenses → Producers")
    assert tool_label("apply_extraction_option", {"finding_id": 7, "option_index": 0}) == ("Staging a suggestion", None)


def test_a_span_ends_as_failed_live_and_in_the_record_when_its_error_is_set():
    def work():
        with tracing.collect() as trace:
            with tracing.span("Profiling a column", shown="licenses.status", kind="tool", tool="profile_column") as step:
                step["error"] = "Unknown column"
            work.trace = trace
    events = listened(work)
    assert events[0]["detail"] == "licenses.status"
    assert (events[-1]["state"], events[-1]["error"]) == ("error", "Unknown column")
    span = work.trace.spans[0]
    assert (span["kind"], span["status"], span["detail"]) == ("tool", "error", {"tool": "profile_column", "error": "Unknown column"})
    # Without a record the live step still fails.
    def untraced():
        with tracing.span("Profiling a column") as step:
            step["error"] = "Unknown column"
    assert listened(untraced)[-1]["state"] == "error"


def test_a_span_stopped_or_failed_by_an_exception_keeps_its_text_out_of_the_live_stream():
    events = []
    with tracing.collect() as trace, progress.listen(events.append):
        with pytest.raises(BudgetStop), tracing.span("Thinking", kind="model"):
            raise BudgetStop("stopped", "Stopped at your request.")
        with pytest.raises(BudgetStop), tracing.span("Thinking", kind="model"):
            raise BudgetStop("iterations", "The run reached its model call limit.")
        with pytest.raises(ValueError), tracing.span("Run SQL"):
            raise ValueError("no such table: private_table")
    assert [s["status"] for s in trace.spans] == ["stopped", "limit", "error"]
    assert trace.spans[2]["detail"]["error"] == "no such table: private_table"
    assert [e["state"] for e in events if e["state"] != "start"] == ["stopped", "error", "error"]
    assert "private_table" not in str(events)


def test_the_record_keeps_bodies_statements_and_calls_on_the_step_that_made_them():
    with tracing.collect() as trace:
        with tracing.span("Outer"):
            with tracing.span("Reading a definition", kind="tool") as step:
                step["rows"] = 2
                tracing.attach(arguments={"ref": "dataset:licenses"}, result={"element": {}})
                tracing.add_sql("SELECT 1", (7,), rows=1, duration_ms=1.5)
                tracing.add_call({"operation": "embedding", "duration_ms": 2.0})
            tracing.add_step("Reduced the context", tier="read_result", before=900, after=400)
        tracing.add_sql("SELECT 2", ())
        tracing.attach(ignored=True)  # No step is running: nothing to attach to.
    outer, tool, reduced, loose = trace.spans
    assert (outer["depth"], tool["depth"], reduced["depth"], loose["depth"]) == (0, 1, 1, 0)
    assert tool["data"]["arguments"] == {"ref": "dataset:licenses"}
    assert tool["data"]["statements"] == [{"sql": "SELECT 1", "params": [7], "rows": 1, "truncated": False, "duration_ms": 1.5}]
    assert trace.calls[0]["span"] == tool["id"] and trace.calls[0]["row"]["operation"] == "embedding"
    assert (reduced["live"], reduced["detail"]) == (False, {"tier": "read_result", "before": 900, "after": 400})
    assert (loose["kind"], loose["data"]["statements"][0]["sql"]) == ("sql", "SELECT 2")
    # The answer's inline trace has the watched steps only, and none of the bodies.
    exported = tracing.export(trace, None)
    assert [s["name"] for s in exported["spans"]] == ["Outer", "Reading a definition"]
    assert set(exported["spans"][1]) == {"name", "start_ms", "duration_ms", "depth", "status", "detail"}
    assert "dataset:licenses" not in str(exported) and "SELECT" not in str(exported)
    tracing.add_step("Untraced")  # No record: nothing to do.
    tracing.add_call({"operation": "chat"})
    tracing.add_sql("SELECT 3", ())
