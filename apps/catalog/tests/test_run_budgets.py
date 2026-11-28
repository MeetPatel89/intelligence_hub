"""Exercise budget stops through the assistant, planner and Studio entry points."""
import json

import pytest

from ihub_core import ChatResponse, ContextLengthError, Message, ModelProfile, TokenPrices, ToolCall, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import accounting, ai, assistant
from ihub_semantic.assistant_window import AssistantWindow
from ihub_semantic.budgets import RunBudget, payload_bytes

USER = {"name": "test.owner", "role": "developer"}
SELECTION = {"domain": "producer_licensing"}
WRITE = ToolCall("write", "propose_change", json.dumps({
    "kind": "dataset", "element_id": "licenses",
    "edits": [{"op": "set", "path": "row_meaning", "value": "One producer license line"}],
    "evidence": ["Definition supplied by owner."], "needs_confirmation_by": "business_owner"}))


def chat(fake, budget):
    with ai.use(ai.Services(chat=fake, budget=budget)):
        return assistant.chat([{"role": "user", "content": "Draft the supplied row meaning."}], SELECTION, None, USER)


def test_soft_pressure_prunes_old_read_but_replays_every_call_and_write_receipt():
    calls = (ToolCall("old", "get_memory", "{}"), WRITE, ToolCall("new", "get_memory", "{}"))
    message = Message("assistant", tool_calls=calls)
    fake = FakeChatModel([ChatResponse(message), ChatResponse(Message.from_text("assistant", "Done"))])
    limits = RunBudget(input_ceiling=900, soft_ratio=.5)
    built = {"system": "Evidence", "context": "Required", "required_context": "Required", "sections": ["Required"],
             "required_sections": ["Required"], "messages": [{"role": "user", "content": "Read"}],
             "budget": {"used": 20, "limit": 900, "soft_limit": 450, "omitted": [], "compactions": []}}
    with ai.use(ai.Services(chat=fake, budget=limits)):
        ctx = assistant.Ctx(None, USER)
        window = AssistantWindow(accounting.TokenAccountant("assistant"), built, ctx, ())
        window.exchanges.append(window.complete())
        for call, data in zip(calls, [{"data": "x" * 950}, {"proposal": "P-SAVED"}, {"data": "y" * 950}], strict=True):
            window.result(call, ctx.record_tool(call.name, {}, data))
        assert window.complete().text == "Done"
    events = built["budget"]["compactions"]
    assert [(e["reason"], e["tier"]) for e in events] == [("soft", "read_result")]
    assert events[0]["after"] < events[0]["before"]
    assert fake.requests[-1].messages[-4] is message
    old, write, new = fake.requests[-1].messages[-3:]
    assert [m.tool_call_id for m in (old, write, new)] == ["old", "write", "new"]
    assert json.loads(old.text)["omitted"] and "P-SAVED" in write.text and "y" * 950 in new.text
    assert "x" * 950 in ctx.log[0]["result"]["data"]


def test_provider_limit_retries_at_most_twice_and_preserves_completed_write():
    refusal = ContextLengthError("private provider detail")
    fake = FakeChatModel([ChatResponse(Message("assistant", tool_calls=(WRITE,)), Usage(1000, 80)),
                          refusal, refusal, refusal])
    result = chat(fake, RunBudget())
    budget = result["context_budget"]
    assert (budget["stop_reason"], budget["context_retries"], budget["model_calls"]) == ("context", 2, 4)
    assert len(result["proposals"]) == len(result["tool_log"]) == 1 and "saved for review" in result["reply"]
    assert result["proposals"][0]["id"] in fake.requests[-1].messages[-1].text
    assert [e["tier"] for e in budget["compactions"] if e["reason"] == "provider_limit"] == ["optional_context", "restart"]
    assert all(r["error"] == "ContextLengthError" and r["usage_source"] == "rejected" for r in budget["calls"][1:])
    assert "private provider detail" not in json.dumps(budget)


@pytest.mark.parametrize(("limits", "reason", "num_calls", "receipts"), [
    (RunBudget(input_ceiling=10), "context", 0, 0),
    (RunBudget(max_run_tokens=20), "execution", 0, 0),
    (RunBudget(max_cost_micro_usd=5), "execution", 0, 0),
    (RunBudget(max_request_bytes=128), "payload", 0, 0),
    (RunBudget(max_model_calls=1), "iterations", 1, 1),
    (RunBudget(max_tool_calls=0), "iterations", 1, 0),
])
def test_independent_run_budgets(limits, reason, num_calls, receipts):
    profile = ModelProfile(prices=TokenPrices(1, 1))
    fake = FakeChatModel([ChatResponse(Message("assistant", tool_calls=(WRITE,)), Usage(1000, 100))], profile=profile)
    out = chat(fake, limits)
    b = out["context_budget"]
    assert b["stop_reason"] == reason and b["model_calls"] == len(fake.requests) == num_calls
    assert b["tool_calls"] == len(out["proposals"]) == receipts
    assert len(b["calls"]) == num_calls


def test_run_deadline_blocks_late_tool_action_and_keeps_reported_usage(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(accounting, "monotonic", lambda: clock[0])
    def late(request):
        clock[0] += 2
        return ChatResponse(Message("assistant", tool_calls=(WRITE,)), Usage(40, 10))
    out = chat(FakeChatModel(late), RunBudget(max_seconds=1))
    assert out["context_budget"]["stop_reason"] == "iterations"
    assert out["context_budget"]["execution_tokens"] == 50 and not out["proposals"]


def test_tool_log_byte_limit_and_multibyte_inputs():
    with ai.use(ai.Services(budget=RunBudget(tool_result_bytes=128))):
        ctx = assistant.Ctx(None, USER)
        result = ctx.record_tool("get_element", {"sql": "表" * 80}, {"results": "表" * 80})
        assert result["truncated"] and ctx.log[0]["args"] == {"truncated": True}
        ids = ["P-" + str(i) for i in range(50)]
        ctx.proposals.extend(ids)
        saved = ctx.record_tool("apply_extraction_option", {}, {"proposals": ids})
        assert payload_bytes(saved) <= 128 and ctx.proposals == ids


def test_offline_authoring_honors_the_same_tool_limit():
    with ai.use(ai.Services(budget=RunBudget(max_tool_calls=0))):
        out = assistant.chat([{"role": "user", "content": "interview"}], {"kind": "dataset", "id": "licenses"}, None, USER)
    assert out["context_budget"]["stop_reason"] == "iterations"
    assert not out["questions"] and not out["tool_log"]
