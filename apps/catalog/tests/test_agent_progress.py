"""What a person waiting on an agent sees while it works: steps, the model's notes, and a way to stop."""
import json
import threading

import sqlalchemy as sa
from fastapi.testclient import TestClient

from catalog_api import streaming
from catalog_api.app import app
from ihub_core import AuthenticationError, ChatCapabilities, ChatResponse, Message, TextPart, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, assistant, progress, store
from ihub_semantic.storage.tables import assistant_runs

DEV = {"name": "j.doe", "role": "developer"}
STATUS = {"kind": "dataset", "id": "licenses", "sub": "fields/status"}
GET_LICENSES = ToolCall("read", "get_element", '{"kind":"dataset","name":"licenses"}')


def turn(fake, text="Read the licenses dataset", cancelled=None):
    events = []
    with ai.use(ai.Services(chat=fake)), progress.listen(events.append, cancelled):
        out = assistant.chat([{"role": "user", "content": text}], STATUS, None, DEV)
    return out, events


def steps(events, state="start"):
    return [(e["label"], e.get("detail")) for e in events if e["type"] == "step" and e["state"] == state]


def test_a_tool_turn_reports_context_thinking_notes_and_tools_in_order():
    fake = FakeChatModel([
        ChatResponse(Message("assistant", (TextPart("I will read the dataset first."),), (GET_LICENSES,))),
        ChatResponse(Message.from_text("assistant", "Licenses holds one row per license line.")),
    ])
    out, events = turn(fake)
    assert out["reply"] == "Licenses holds one row per license line."
    started = [label for label, _ in steps(events)]
    assert started[0] == "Gathering context"
    top = [(e["label"], e.get("detail")) if e["type"] == "step" else ("note", e["text"])
           for e in events if e.get("state") in (None, "start") and e.get("depth", 0) == 0]
    assert top == [("Gathering context", None), ("Thinking", None), ("note", "I will read the dataset first."),
                   ("Reading a definition", "licenses"), ("Thinking", None)]
    assert all(e["state"] == "done" for e in events if e["type"] == "step" and e["state"] != "start")
    # The final answer is the reply, not a note.
    assert not any(e["type"] == "thought" and "one row per license line" in e["text"] for e in events)


def test_reasoning_summaries_are_reported_beside_the_notes():
    fake = FakeChatModel([
        ChatResponse(Message("assistant", (TextPart("Reading it now."),), (GET_LICENSES,),
                             reasoning=("The licenses dataset answers this.",))),
        ChatResponse(Message.from_text("assistant", "One row per license line.")),
    ])
    _, events = turn(fake)
    thoughts = [(e["source"], e["text"]) for e in events if e["type"] == "thought"]
    assert thoughts == [("reasoning", "The licenses dataset answers this."), ("note", "Reading it now.")]


def test_a_failing_tool_ends_its_step_as_an_error():
    fake = FakeChatModel([
        ChatResponse(Message("assistant", tool_calls=(ToolCall("t", "describe_table", '{"table":"NOPE"}'),))),
        ChatResponse(Message.from_text("assistant", "That table does not exist.")),
    ])
    _, events = turn(fake)
    failed = [e for e in events if e["type"] == "step" and e["state"] == "error"]
    assert [(e["label"], e["error"]) for e in failed] == [
        ("Reading a table's structure", "Unknown source table. Use list_source_tables to find its name.")]


def test_offline_commands_report_their_tools():
    _, events = turn(FakeChatModel(capabilities=ChatCapabilities()), "describe fields")
    labels = [label for label, _ in steps(events)]
    assert labels[0] == "Gathering context" and "Thinking" not in labels
    assert "Profiling a column" in labels and labels[-1] == "Drafting a change"
    assert all(detail.startswith("licenses.") for label, detail in steps(events) if label == "Profiling a column")


def test_stopping_ends_the_run_before_its_next_model_call_and_keeps_saved_work():
    cancelled = threading.Event()
    propose = ToolCall("draft", "propose_change", json.dumps({
        "kind": "dataset", "element_id": "licenses",
        "edits": [{"op": "set", "path": "row_meaning", "value": "One producer license line"}],
        "evidence": ["The user said so."], "needs_confirmation_by": "business_owner"}))

    def respond(request):
        if len(fake.requests) == 1:
            return ChatResponse(Message("assistant", tool_calls=(propose,)))
        raise AssertionError("A stopped run must not call the model again")

    fake = FakeChatModel(respond)
    original = assistant.run_tool

    def run_then_stop(name, args, ctx):
        result = original(name, args, ctx)
        cancelled.set()  # The person presses Stop while the tool runs.
        return result

    assistant.run_tool, saved = run_then_stop, assistant.run_tool
    try:
        out, events = turn(fake, "Draft the row meaning", cancelled)
    finally:
        assistant.run_tool = saved
    assert len(fake.requests) == 1 and len(out["proposals"]) == 1
    assert out["reply"].startswith("Stopped at your request.") and "saved for review" in out["reply"]
    assert out["context_budget"]["stop_reason"] == "stopped"
    with store.catalog_conn() as conn:
        recorded = json.loads(conn.scalar(sa.select(assistant_runs.c.budget).where(assistant_runs.c.id == out["run_id"])))
    assert recorded["stop_reason"] == "stopped"


# ---------------------------------------------------------------- the same runs over HTTP

STREAM = {"Accept": "text/event-stream"}
TURN = {"messages": [{"role": "user", "content": "Read the licenses dataset"}], "selection": STATUS}


def frames(res):
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    assert res.headers["cache-control"] == "no-store"
    out = []
    for block in res.text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            event = next(line[7:] for line in lines if line.startswith("event: "))
            out.append((event, json.loads("".join(line[6:] for line in lines if line.startswith("data: ")))))
    return out


def tool_turn():
    return FakeChatModel([
        ChatResponse(Message("assistant", (TextPart("I will read the dataset first."),), (GET_LICENSES,))),
        ChatResponse(Message.from_text("assistant", "Licenses holds one row per license line.")),
    ])


def test_an_assistant_turn_streams_its_steps_then_the_same_result_as_json():
    with ai.use(ai.Services(chat=tool_turn())):
        streamed = frames(TestClient(app).post("/api/assistant", json=TURN, headers=STREAM))
    with ai.use(ai.Services(chat=tool_turn())):
        plain = TestClient(app).post("/api/assistant", json=TURN)
    assert plain.headers["content-type"] == "application/json"
    kinds = [kind for kind, _ in streamed]
    assert kinds[-1] == "result" and set(kinds[:-1]) == {"progress"}
    progress_events = [data for kind, data in streamed if kind == "progress"]
    assert {"type": "thought", "source": "note", "text": "I will read the dataset first."} in progress_events
    assert any(e.get("label") == "Reading a definition" and e["state"] == "done" for e in progress_events)
    result, expected = streamed[-1][1], plain.json()
    assert result["reply"] == expected["reply"] == "Licenses holds one row per license line."
    assert result.keys() == expected.keys() and result["tool_log"] == expected["tool_log"]


def test_errors_stream_with_the_status_the_json_route_answers_with():
    viewer = {**STREAM, "X-Role": "viewer"}
    res = TestClient(app).post("/api/assistant", json=TURN, headers=viewer)
    assert res.status_code == 403  # Refused before the run starts: a plain JSON error.
    with ai.use(ai.Services(chat=FakeChatModel())):
        streamed = frames(TestClient(app).post("/api/assistant", json={**TURN, "mode": "nonsense"}, headers=STREAM))
    assert streamed == [("error", {"status": 400, "detail": "Unknown assistant mode"})]


def test_provider_failures_keep_their_detail_out_of_the_stream():
    fake = FakeChatModel([AuthenticationError("sk-secret rejected")])
    with ai.use(ai.Services(chat=fake)):
        streamed = frames(TestClient(app).post("/api/assistant", json=TURN, headers=STREAM))
    assert "sk-secret" not in json.dumps(streamed)
    assert streamed[-1][1]["reply"] == "Provider authentication failed. Check the configured credentials."
    assert any(e.get("label") == "Thinking" and e["state"] == "error" for kind, e in streamed if kind == "progress")


def test_closing_the_stream_asks_the_run_to_stop(monkeypatch):
    seen = {}

    def work():
        seen["cancelled"] = progress._current.get().cancelled
        progress.thought("working", "note")
        return {"done": True}

    class Request:
        headers = {"accept": "text/event-stream"}

    response = streaming.respond(Request(), work)

    async def first_then_close():
        frames = response.body_iterator
        first = await frames.__anext__()
        await frames.aclose()
        return first

    import anyio
    assert "event: progress" in anyio.run(first_then_close)
    assert seen["cancelled"].is_set()


def test_ask_streams_its_stages_by_name_only():
    body = {"domain": "producer_licensing", "question": "How many licenses are there?", "planner": "rules", "trace": True}
    for role in ("developer", "viewer"):
        streamed = frames(TestClient(app).post("/api/ask", json=body, headers={**STREAM, "X-Role": role}))
        steps = [e for kind, e in streamed if kind == "progress"]
        assert [e["label"] for e in steps if e["state"] == "start"][-2:] == ["Compile", "Run SQL"]
        assert all(set(e) <= {"type", "id", "state", "label", "depth", "duration_ms"} for e in steps)
        kind, result = streamed[-1]
        assert kind == "result" and "rows" in result
        assert ("trace" in result) == (role == "developer")
