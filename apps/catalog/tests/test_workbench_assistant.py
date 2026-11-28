"""Exercise the authoring loop through the assistant HTTP boundary and tool calls."""

import json

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, retrieval, store
from ihub_semantic.model import Model


def call(name, **arguments):
    return ChatResponse(Message("assistant", tool_calls=(ToolCall("call", name, json.dumps(arguments)),)))


def reply(text):
    return ChatResponse(Message.from_text("assistant", text))


def turn(fake, text, **context):
    # With no app lifespan the middleware binds the injected services for this request.
    with ai.use(ai.Services(chat=fake)):
        res = TestClient(app).post("/api/assistant", json={
            "messages": [{"role": "user", "content": text}], **context})
    assert res.status_code == 200, res.text
    return res.json()


def test_workbench_is_required_context_and_never_silently_shortened(monkeypatch):
    wb = {"sql": "SELECT COUNT(*) FROM PRODUCER_LICENSES", "dialect": "tsql", "question": "How many licenses?"}
    fake = FakeChatModel([reply("Counting licenses.")])
    out = turn(fake, "Explain this query", workbench=wb, selection={"domain": "contracting"})
    assert "Query workbench" in out["context_sections"]
    system = fake.requests[0].messages[0].text
    section = json.loads(system.split("## Query workbench\n")[1].split("\n\n")[0])
    assert section == {"domain": "contracting", **wb}

    monkeypatch.setenv("ASSISTANT_INPUT_TOKEN_BUDGET", "10000")
    wb["sql"] += " " * 12000
    fake = FakeChatModel()
    blocked = turn(fake, "Explain", workbench=wb)
    assert blocked["context_budget"]["blocked"] and "Query workbench" in blocked["context_sections"]
    assert not fake.requests


def test_empty_catalog_can_propose_a_first_domain_even_when_source_is_unavailable(monkeypatch):
    monkeypatch.setattr(store, "published_model", lambda: Model(version=0))

    def unavailable():
        raise ValueError("private connection detail")

    monkeypatch.setattr(retrieval, "source_schema", unavailable)
    fake = FakeChatModel([
        call("propose_change", kind="domain", element_id="permits",
             edits=[{"op": "create", "value": {"id": "permits", "label": "Permits"}}],
             evidence=["The user named the domain Permits."], needs_confirmation_by="business_owner"),
        reply("Proposed the Permits domain.")])
    out = turn(fake, "Create a domain called Permits", workbench={"sql": "", "dialect": "tsql"})
    assert "Empty catalog" in out["context_sections"]
    assert "There is no domain" in fake.requests[0].messages[0].text
    assert [p["status"] for p in out["proposals"]] == ["pending"]
    assert store.get_model(out["change_set_id"]).get("domain", "permits")["label"] == "Permits"
    assert "private connection detail" not in json.dumps(out)
