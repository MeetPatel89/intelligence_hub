"""What a person waiting on an agent sees while it works: steps, the model's notes, and a way to stop."""
import json
import threading

from ihub_core import ChatCapabilities, ChatResponse, Message, TextPart, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, assistant, progress, store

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
        recorded = json.loads(conn.execute("SELECT budget FROM assistant_runs WHERE id = ?", (out["run_id"],)).fetchone()["budget"])
    assert recorded["stop_reason"] == "stopped"
