import json

from fastapi.testclient import TestClient
import httpx

from catalog_api.app import app
from catalog_api.settings import Settings
from catalog_api.wiring import open_services
from ihub_providers import HttpTransport
from ihub_semantic import ai, assistant, planner, retrieval, store
from ihub_semantic.budgets import payload_bytes


def test_precedence_and_independent_legacy_endpoints():
    env = {"LLM_BASE_URL": "https://chat.invalid/v1", "LLM_API_KEY": "chat-key", "LLM_MODEL": "old",
           "EMBEDDING_MODEL": "vec", "EMBEDDING_BASE_URL": "https://embed.invalid/v1", "EMBEDDING_API_KEY": "emb-key"}
    settings = Settings.from_env(env)
    assert settings.chat_model == "openai:old" and settings.embedding_model == "openai:vec"
    assert settings.chat_env["OPENAI_BASE_URL"] == env["LLM_BASE_URL"]
    assert settings.embedding_env["OPENAI_BASE_URL"] == env["EMBEDDING_BASE_URL"]
    assert settings.embedding_env["OPENAI_API_KEY"] == env["EMBEDDING_API_KEY"]
    modern = Settings.from_env(env | {"IHUB_CHAT_MODEL": "anthropic:new", "IHUB_EMBEDDING_MODEL": "openai:new",
                                      "OPENAI_BASE_URL": "https://new.invalid/v1"})
    assert modern.chat_model == "anthropic:new" and modern.embedding_env["OPENAI_BASE_URL"] == "https://new.invalid/v1"
    assert Settings.from_env({"LLM_MODEL": "missing-endpoint"}).chat_model is None


def test_explicit_openai_selector_uses_responses_with_legacy_credentials():
    settings = Settings.from_env({"IHUB_CHAT_MODEL": "openai:new", "LLM_MODEL": "old",
                                  "LLM_BASE_URL": "https://gateway.invalid/v1", "LLM_API_KEY": "legacy-key"})
    assert settings.chat_model == "openai:new"
    assert settings.chat_env["OPENAI_API_KEY"] == "legacy-key"

    calls = []
    output = [
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque-fixture"},
        {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_memory",
         "arguments": '{"element":"dataset:licenses/fields/status"}'},
    ]

    def handle(request):
        assert request.url == "https://gateway.invalid/v1/responses"
        assert request.headers["authorization"] == "Bearer legacy-key"
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(200, json={"status": "completed", "output": output})
        text = '{"dataset":"licenses","columns":["status"]}' if "text" in body else "Ready"
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    with open_services(settings, transport=transport):
        result = assistant.chat([{"role": "user", "content": "Read the status field's decision history"}],
                                {"kind": "dataset", "id": "licenses", "sub": "fields/status"}, None,
                                {"name": "Developer", "role": "developer"})
        assert result["llm"] and result["reply"] == "Ready"
        assert result["tool_log"][0]["tool"] == "get_memory"
        assert calls[1]["input"][:-1] == calls[0]["input"] + output
        assert calls[1]["input"][-1]["type"] == "function_call_output"
        assert calls[1]["input"][-1]["call_id"] == "call_1"
        planned = planner.plan_llm("List license statuses", store.published_model(), None, [])
        assert planned["planner"] == "llm" and planned["query"].columns == ["status"]
        assert calls[2]["text"] == {"format": {"type": "json_object"}}
    transport.close()


def test_legacy_chat_configuration_uses_responses():
    settings = Settings.from_env({"LLM_MODEL": "old", "LLM_BASE_URL": "https://gateway.invalid/v1",
                                  "LLM_API_KEY": "legacy-key"})

    def handle(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["authorization"] == "Bearer legacy-key"
        body = json.loads(request.content)
        assert body["model"] == "old" and body["store"] is False
        assert body["input"][-1] == {"role": "user", "content": "Hello"}
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Ready"}]}]})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    with open_services(settings, transport=transport):
        result = assistant.chat([{"role": "user", "content": "Hello"}], None, None,
                                {"name": "Developer", "role": "developer"})
        assert result["llm"] and result["reply"] == "Ready"
    transport.close()


def test_responses_opaque_replay_preserves_call_pairs_without_context_refresh(monkeypatch):
    settings = Settings.from_env({"IHUB_CHAT_MODEL": "openai:fixture", "OPENAI_API_KEY": "fixture-key"})
    tool_args = [
        ("get_element", {"kind": "dataset", "id": "licenses"}),
        ("propose_change", {"kind": "dataset", "element_id": "licenses",
            "edits": [{"op": "set", "path": "row_meaning", "value": "One producer license line"}],
            "evidence": ["The user supplied the row meaning."], "needs_confirmation_by": "business_owner"}),
        ("get_memory", {"element": "dataset:licenses"}),
    ]
    outputs = [[
        {"type": "reasoning", "id": f"rs_{i}", "summary": [], "encrypted_content": "opaque" * 3520},
        {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}",
         "name": name, "arguments": json.dumps(args)},
    ] for i, (name, args) in enumerate(tool_args)]
    requests = []
    legacy_estimates = []
    reported = [2650, 3250, 3520, 3770]

    def handle(request):
        body = json.loads(request.content)
        # Every result belongs to a preceding call within this request's intact exchange.
        call_ids = set()
        for item in body["input"]:
            if item.get("type") == "function_call":
                call_ids.add(item["call_id"])
            if item.get("type") == "function_call_output":
                assert item["call_id"] in call_ids
        requests.append(body)
        output = outputs[len(requests) - 1] if len(requests) <= 3 else [
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Draft saved."}]}]
        return httpx.Response(200, json={"status": "completed", "output": output,
                                        "usage": {"input_tokens": reported[len(requests)-1], "output_tokens": 100}})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    with open_services(settings, transport=transport) as services:
        complete = services.chat.complete
        def capture(request):
            legacy_estimates.append(payload_bytes(request.messages) + payload_bytes(request.tools) + 160)
            return complete(request)
        monkeypatch.setattr(services.chat, "complete", capture)
        result = assistant.chat([
            {"role": "user", "content": "Explain the query."},
            {"role": "assistant", "content": "One row has no recorded business meaning."},
            {"role": "user", "content": "Define one row as one producer license line."}],
            {"domain": "producer_licensing"}, None, {"name": "Developer", "role": "developer"},
            workbench={"sql": "SELECT COUNT(l.AGENT_AGENCY_LIC_ID_C) FROM PRODUCER_LICENSES l", "dialect": "tsql"})
    transport.close()
    assert result["reply"] == "Draft saved." and len(result["proposals"]) == 1
    budget = result["context_budget"]
    assert budget["stop_reason"] == "completed" and budget["continuation_restarts"] == 0
    assert budget["provider_usage"]["input_tokens"] == sum(reported) and budget["execution_tokens"] == sum(reported) + 400
    assert budget["limit"] == 32768 < max(legacy_estimates)
    print("Call | Former byte estimate | Corrected tokens | Fixture reported input")
    for i, (old, row, measured) in enumerate(zip(legacy_estimates, budget["calls"], reported, strict=True)):
        print(i + 1, old, row["estimated_input"], measured, sep=" | ")
        assert row["input_tokens"] == measured and max(measured, row["estimated_input"]) <= budget["limit"]
        assert row["request_bytes"] > 0 and row["response_bytes"] > 0 and row["attempts"] == 1
        body = requests[i]["input"]
        for j in range(i):
            start = next(k for k, item in enumerate(body) if item.get("id") == f"rs_{j}")
            assert body[start:start + 2] == outputs[j]
            assert body[start + 2]["call_id"] == f"call_{j}"
    assert result["proposals"][0]["id"] in json.dumps(requests[-1]["input"])


def test_lifespan_propagates_capabilities_to_sync_routes(monkeypatch):
    monkeypatch.setenv("IHUB_CHAT_MODEL", "anthropic:fixture")
    with TestClient(app) as client:
        info = client.get("/api/status").json()["llm"]
        assert info == {"model": "anthropic:fixture", "configured": True, "embeddings_configured": False,
                        "tools": True, "json_output": True}
    assert ai.current().chat is None


def test_persistent_retrieval_across_restarts_and_endpoint_change(tmp_path):
    calls = []

    def handle(request):
        texts = json.loads(request.content)["input"]
        calls.append(texts)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1, 0]} for i in range(len(texts))]})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    env = {"IHUB_EMBEDDING_MODEL": "openai:alias"}
    model = store.published_model()
    for host, requests in [("one", 2), ("one", 1), ("two", 2)]:
        settings = Settings.from_env(env | {"OPENAI_BASE_URL": f"https://{host}.invalid/v1"})
        calls.clear()
        with open_services(settings, directory=tmp_path, transport=transport):
            assert retrieval.search(model, "status", kinds=["value_mapping"])["mode"] == "hybrid"
        assert len(calls) == requests
    transport.close()
