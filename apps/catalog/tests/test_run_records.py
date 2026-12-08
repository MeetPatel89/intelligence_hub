"""What the record of a run keeps about each step the two agents take."""
import json

from ihub_core import ChatResponse, Message, TextPart, ToolCall, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import accounting, ai, assistant, progress, store, tracing
from ihub_semantic.assistant_window import AssistantWindow
from ihub_semantic.budgets import RunBudget
from ihub_semantic.runtime import ask

DEV = {"name": "j.doe", "role": "developer"}
DOMAIN = "producer_licensing"
STATUS = {"kind": "dataset", "id": "licenses", "sub": "fields/status"}
READ = ToolCall("read", "get_element", '{"kind":"dataset","name":"licenses"}')
PROFILE = ToolCall("profile", "profile_column", '{"dataset":"licenses","column":"status"}')
BROKEN = ToolCall("broken", "get_element", '{"kind":')
FINAL = ChatResponse(Message.from_text("assistant", "Licenses holds one row per license line."), Usage(40, 9))


def recorded_turn(fake, text="Read the licenses dataset", budget=None):
    events = []
    with ai.use(ai.Services(chat=fake, budget=budget)), tracing.collect() as trace, progress.listen(events.append):
        out = assistant.chat([{"role": "user", "content": text}], STATUS, None, DEV)
    return out, trace, events


def test_an_assistant_turn_records_its_context_model_calls_and_tools():
    fake = FakeChatModel([ChatResponse(Message("assistant", (TextPart("Reading it now."),), (READ, PROFILE, BROKEN)), Usage(30, 12)), FINAL])
    out, trace, events = recorded_turn(fake)
    top = [s for s in trace.spans if s["depth"] == 0]
    assert [(s["kind"], s["name"], s["status"]) for s in top] == [
        ("context", "Gathering context", "ok"), ("model", "Thinking", "ok"), ("tool", "Reading a definition", "ok"),
        ("tool", "Profiling a column", "ok"), ("tool", "Reading a definition", "error"), ("model", "Thinking", "ok")]
    context, first, read, profile, broken, last = top

    # Every section considered is listed with its size and whether it went into the prompt.
    parts = {p["title"]: p for p in context["data"]["parts"]}
    assert parts["Current user"] == {"title": "Current user", "chars": parts["Current user"]["chars"], "required": True, "kept": True}
    assert [p["title"] for p in context["data"]["parts"] if p["kept"]] == out["context_sections"]
    assert context["data"]["history"] == [{"role": "user", "content": "Read the licenses dataset"}]
    search = next(s for s in trace.spans if s["kind"] == "retrieval")
    assert search["depth"] == 1 and search["data"]["query"] == "Read the licenses dataset"
    assert set(search["data"]["hits"][0]) == {"ref", "label", "score", "lexical", "vector"}

    # A tool keeps its call, what it was given, what it returned and the SQL it ran.
    assert (read["shown"], read["detail"]["tool"], read["data"]["call_id"]) == ("licenses", "get_element", "read")
    assert read["data"]["arguments"] == {"kind": "dataset", "name": "licenses"}
    assert read["data"]["result"]["element"]["name"] == "licenses" and read["data"]["truncated"] is False
    assert profile["data"]["statements"] and all(s["sql"].lstrip().upper().startswith(("SELECT", "WITH"))
                                                  for s in profile["data"]["statements"])
    # A call that could not be read is answered without running: recorded as failed, not shown live.
    assert (broken["live"], broken["data"]["arguments"], broken["detail"]["refused"]) == (False, '{"kind":', True)
    assert sum(e["type"] == "step" and e["state"] == "start" and e["depth"] == 0 for e in events) == 5

    # Each model call sits on its Thinking step with the request as sent and the response.
    one, two = [c for c in trace.calls if c["row"]["operation"] == "chat"]
    assert (one["span"], two["span"]) == (first["id"], last["id"])
    assert [t.name for t in one["request"].tools] == [t.name for t in assistant.TOOL_SPECS]
    assert one["request"].messages[0].role == "system" and "## Current user" in one["request"].messages[0].text
    assert [m.tool_call_id for m in two["request"].messages[-3:]] == ["read", "profile", "broken"]
    assert two["response"].message.text == out["reply"] and two["row"]["input_tokens"] == 40


def test_a_cut_tool_result_and_a_refused_write_are_recorded_as_they_happened():
    write = ToolCall("write", "propose_change", json.dumps({"kind": "dataset", "element_id": "licenses", "edits": []}))
    fake = FakeChatModel([ChatResponse(Message("assistant", tool_calls=(READ, write))), FINAL])
    out, trace, events = recorded_turn(fake, "Explain the licenses dataset", RunBudget(tool_result_bytes=200))
    read, refused = [s for s in trace.spans if s["kind"] == "tool"]
    # The record keeps the whole result; the model saw the cut one.
    assert read["data"]["truncated"] is True and read["data"]["result"]["element"]["name"] == "licenses"
    assert out["tool_log"][0]["result"]["truncated"] is True
    assert (refused["status"], refused["live"], refused["data"]["result"]) == ("error", False, {"error": "Explain mode is read-only"})
    assert not any(e.get("label") == "Drafting a change" for e in events) and not out["proposals"]


def test_reducing_the_context_is_recorded_between_the_steps():
    calls = (ToolCall("old", "get_memory", "{}"), ToolCall("new", "get_memory", "{}"))
    fake = FakeChatModel([ChatResponse(Message("assistant", tool_calls=calls)), FINAL])
    built = {"system": "Evidence", "context": "Required", "required_context": "Required", "sections": ["Required"],
             "required_sections": ["Required"], "messages": [{"role": "user", "content": "Read"}],
             "budget": {"used": 20, "limit": 900, "soft_limit": 450, "omitted": [], "compactions": []}}
    with ai.use(ai.Services(chat=fake, budget=RunBudget(input_ceiling=900, soft_ratio=.5))), tracing.collect() as trace:
        ctx = assistant.Ctx(None, DEV)
        window = AssistantWindow(accounting.TokenAccountant("assistant"), built, ctx, ())
        window.exchanges.append(window.complete())
        for call in calls:
            window.result(call, ctx.record_tool(call.name, {}, {"data": "x" * 950}))
        window.complete()
    reduced, = [s for s in trace.spans if s["name"] == "Reduced the context"]
    assert (reduced["live"], reduced["kind"]) == (False, "context")
    event, = built["budget"]["compactions"]
    assert reduced["detail"] == {"tier": "read_result", "trigger": "soft", "before": event["before"], "after": event["after"]}


def plan(value):
    return ChatResponse(Message.from_text("assistant", json.dumps(value)), Usage(50, 10))


def recorded_ask(fake, question="How many licenses"):
    with ai.use(ai.Services(chat=fake)), tracing.collect() as trace:
        answer = ask(question, store.get_model(None), DOMAIN, prefer_llm=True)
    return answer, trace


def test_an_answer_records_retrieval_each_plan_attempt_and_the_sql():
    fake = FakeChatModel([plan({"type": "rows", "dataset": "no_such_dataset"}),
                          plan({"type": "rows", "dataset": "licenses", "count": {}})])
    answer, trace = recorded_ask(fake)
    assert answer["planner"] == "llm" and answer["row_count"] == 1
    names = [s["name"] for s in trace.spans]
    assert names.count("Model call") == 2 and names.index("Plan rejected") == names.index("Model call") + 1
    rejected = next(s for s in trace.spans if s["name"] == "Plan rejected")
    assert (rejected["status"], rejected["live"]) == ("error", False)
    assert "no_such_dataset" in rejected["data"]["output"] and rejected["data"]["error"]
    planned = next(s for s in trace.spans if s["name"] == "Plan")
    assert planned["data"]["planner"]["used"] == "llm" and len(planned["data"]["planner"]["llm"]["attempts"]) == 2
    ranked = next(s for s in trace.spans if s["name"] == "Rank datasets")
    assert ranked["data"]["retrieval"][0]["purpose"] == "datasets"
    statement, = next(s for s in trace.spans if s["name"] == "Run SQL")["data"]["statements"]
    assert statement["sql"] == answer["sql"] and statement["rows"] == 1
    calls = [c for c in trace.calls if c["row"]["operation"] == "chat"]
    assert [c["request"].json_output for c in calls] == [True, True] and len(calls[1]["request"].messages) == 4


def test_a_rejected_plan_keeps_the_whole_reason_while_the_model_is_told_the_field_at_fault():
    fake = FakeChatModel([plan({"type": "rows", "dataset": "licenses", "count": {}, "limit": 0}),
                          plan({"type": "rows", "dataset": "licenses", "count": {}})])
    answer, trace = recorded_ask(fake)
    rejected = next(s for s in trace.spans if s["name"] == "Plan rejected")
    first, *rest = rejected["data"]["error"].splitlines()
    assert "1 validation error" in first and "rows.limit" in rest[0] and "greater than or equal to 1" in rest[1]
    assert trace.spans[-1]["name"] == "Run SQL" and answer["planner"] == "llm"
    told = next(s for s in trace.spans if s["name"] == "Plan")["data"]["planner"]["llm"]["attempts"][0]["error"]
    assert told == "limit: Input should be greater than or equal to 1"
    assert answer["notes"][1] == "The first plan was corrected after this error: " + told


def test_a_plan_with_a_null_limit_needs_no_second_model_call():
    # What a live model returned: every key present, the unused limit as null.
    fake = FakeChatModel([plan({"type": "rows", "dataset": "licenses", "count": {}, "limit": None})])
    answer, trace = recorded_ask(fake)
    names = [s["name"] for s in trace.spans]
    assert names.count("Model call") == 1 and "Plan rejected" not in names and answer["row_count"] == 1


def test_a_declined_question_records_the_decline_and_the_one_model_call():
    fake = FakeChatModel([plan({"type": "none", "reason": "Nothing here is about weather."})])
    answer, trace = recorded_ask(fake, "What is the weather in Paris tomorrow?")
    assert answer["unanswerable"] is True
    names = [s["name"] for s in trace.spans]
    assert names.count("Model call") == 1 and "Plan rejected" not in names and "Run SQL" not in names
    declined = next(s for s in trace.spans if s["name"] == "Declined")
    assert (declined["live"], declined["status"], declined["data"]["reason"]) == (False, "ok", "Nothing here is about weather.")
    planned = next(s for s in trace.spans if s["name"] == "Plan")
    assert (planned["detail"]["planner"], planned["detail"]["declined"]) == ("llm", True)
    assert planned["data"]["planner"]["llm"]["attempts"] == [{"output": declined["data"]["output"], "error": None, "declined": True}]


def test_a_fallback_to_the_rules_planner_records_why():
    fake = FakeChatModel([plan({"type": "rows", "dataset": "no_such_dataset"})] * 2)
    answer, trace = recorded_ask(fake)
    planned = next(s for s in trace.spans if s["name"] == "Plan")
    assert answer["planner"] == "rules" and planned["data"]["fallback"] == answer["notes"][0]
    assert planned["data"]["planner"]["used"] == "rules" and planned["detail"]["planner"] == "rules"
