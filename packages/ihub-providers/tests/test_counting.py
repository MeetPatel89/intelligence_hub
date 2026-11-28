import json
from types import SimpleNamespace

import httpx
import pytest
from ihub_core import ChatRequest, Message, ModelProfile, ResponseFormatError, RetryPolicy, ToolCall, ToolSpec, Usage
from ihub_providers import HttpTransport, create_chat_model, create_embedder
from ihub_providers import counting


def test_invalid_embedding_retains_usage_and_transport_stats_across_retries():
    requests = []
    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        return httpx.Response(200, json={"data": [], "usage": {"prompt_tokens": 42}})
    transport = HttpTransport(transport=httpx.MockTransport(respond))
    client = create_embedder("openai:fixture", env={}, transport=transport, retry=RetryPolicy(base_delay=0))
    try:
        with pytest.raises(ResponseFormatError) as failure:
            client.embed(["a"])
        assert failure.value.usage == Usage(42)
        assert failure.value.stats.attempts == 2
        assert failure.value.stats.request_bytes == sum(len(r.content) for r in requests)
    finally:
        transport.close()


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_formatted_estimate_covers_tools_and_json_without_reading_opaque_state(monkeypatch, provider):
    counted = []
    def encode(text):
        counted.append(text)
        return range(len(text) // 4 + 1)
    monkeypatch.setattr(counting, "load_encoding", lambda *args: SimpleNamespace(encode_ordinary=encode))
    client = create_chat_model(provider + ":corp-alias", env={}, profile=ModelProfile(family="anthropic"))
    request = ChatRequest((Message.from_text("system", "Rules"), Message.from_text("user", "Inspect it")))
    first = client.count_tokens(request)
    assert first.method == "tokenizer" and first.tokens > 0 and client.profile.safety_margin == .30
    history = (*request.messages,
               Message("assistant", tool_calls=(ToolCall("c", "find", "{}"),), provider_data={"opaque": "x" * 40000}),
               Message.from_text("tool", "result", tool_call_id="c"))
    tool = ToolSpec("find", "find a record", {"type": "object"})
    count = client.count_tokens(ChatRequest(history, (tool,)))
    assert count.opaque_messages == 1 and first.tokens < count.tokens < 200
    assert all("xxxx" not in s for s in counted)
    assert any("find a record" in s for s in counted) and any("result" in s for s in counted)
    assert client.count_tokens(ChatRequest(request.messages, json_output=True)).tokens > first.tokens
    client.close()


def test_encoding_resolution_and_offline_fallback(monkeypatch):
    monkeypatch.setattr(counting.tiktoken, "get_encoding", lambda name: name)
    assert counting.load_encoding("corp", ModelProfile(encoding="explicit")) == "explicit"
    assert counting.load_encoding("gpt-4", ModelProfile()) == "cl100k_base"
    assert counting.load_encoding("corp", ModelProfile()) == "o200k_base"
    assert counting.load_encoding("gpt-4", ModelProfile(family="anthropic")) == "o200k_base"
    def offline(*args):
        raise OSError("cache unavailable")
    monkeypatch.setattr(counting, "load_encoding", offline)
    client = create_chat_model("openai:alias", env={})
    assert client.count_tokens(ChatRequest((Message.from_text("user", "測試"),))).method == "heuristic"
    assert client.counting_method == "heuristic"
    client.close()


@pytest.mark.parametrize(("family", "path", "usage", "normalized"), [
    ("openai", "responses/input_tokens", {"input_tokens": 12, "output_tokens": 8,
     "input_tokens_details": {"cached_tokens": 3}, "output_tokens_details": {"reasoning_tokens": 5}}, Usage(12, 8, 3, 0, 5)),
    ("anthropic", "messages/count_tokens", {"input_tokens": 7, "output_tokens": 8,
     "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2}, Usage(12, 8, 3, 2)),
])
def test_native_opt_in_disables_after_failure_and_accounts_wire_usage(monkeypatch, family, path, usage, normalized):
    requests = []
    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith(path):
            assert "max_tokens" not in body and "max_output_tokens" not in body
            return httpx.Response(200, json={"input_tokens": 17}) if len(requests) == 1 else httpx.Response(404)
        if family == "openai":
            assert body["max_output_tokens"] == 150
            response = {"status": "completed", "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "ok"}]}]}
        else:
            assert body["max_tokens"] == 150
            response = {"content": [{"type": "text", "text": "ok"}]}
        return httpx.Response(200, json={**response, "usage": usage})
    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model(family + ":alias", env={}, transport=transport, profile=ModelProfile(family=family, native_count=True))
    monkeypatch.setattr(counting, "load_encoding", lambda *args: None)
    request = ChatRequest((Message.from_text("user", "Hello"),), max_output_tokens=150)
    assert client.count_tokens(request).tokens == 17
    assert client.count_tokens(request).method == "heuristic"
    assert client.count_tokens(request).method == "heuristic" and len(requests) == 2
    result = client.complete(request)
    assert result.usage == normalized
    assert result.stats.attempts == 1 and result.stats.response_bytes > 0
    assert result.stats.request_bytes == client.request_bytes(request)
    transport.close()
