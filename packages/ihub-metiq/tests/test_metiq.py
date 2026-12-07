import asyncio
import json
from pathlib import Path

import httpx
import pytest

import ihub_metiq
from ihub_core import ChatRequest, Message, RateLimitError, ToolSpec, Usage
from ihub_core.errors import ProviderTimeoutError, UnavailableError
from ihub_providers import HttpResult, HttpTransport, create_chat_model, create_embedder
from ihub_metiq import DEFAULT_BASE_URL, JSON_PROTOCOL, RETRY, Settings, metiq_error

ENV = {"METIQ_API_KEY": "api-fixture", "OCP_APIM_SUBSCRIPTION_KEY": "sub-fixture",
       "METIQ_BASE_URL": "https://gateway.invalid/v1"}


def load(name):
    return json.loads((Path(__file__).with_name("fixtures") / (name + ".json")).read_text())


class FixtureEncoding:
    """Four characters per token, so truncation is checked without downloading a vocabulary."""

    def encode_ordinary(self, text):
        return [text[i:i + 4] for i in range(0, len(text), 4)]

    def decode(self, tokens):
        return "".join(tokens)


def test_plugin_discovery_batching_usage_and_routes():
    bodies = []

    def handle(request):
        assert request.headers["Ocp-Apim-Subscription-Key"] == "sub-fixture"
        assert request.headers["api-key"] == "api-fixture"
        assert request.url.raw_path == b"/v1/embeddings/my%2Fmodel"
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=load("embedding"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_embedder("metiq:my/model", env=ENV, transport=transport)
    assert client.max_batch_size == 1 and client.retry == RETRY and client.retry.base_delay == 55
    result = asyncio.run(client.aembed(["one", "two"], purpose="query"))
    assert bodies == [{"text": "one"}, {"text": "two"}]
    assert result.vectors == ((.25, .75),) * 2 and result.usage == Usage(6)
    asyncio.run(transport.aclose())


@pytest.mark.parametrize("endpoint", ["/use-case/", "https://gateway.invalid/v1/use-case/"])
def test_embedding_wire_contract_matches_company_client(endpoint):
    env = ENV | {"METIQ_BASE_URL": "https://gateway.invalid/v1/", "METIQ_ENDPOINT_URL": endpoint}
    texts = ("approved sales workflow", "producer licensing requirements", "how to renew a policy")
    bodies = []

    def handle(request):
        assert request.method == "POST"
        assert str(request.url) == "https://gateway.invalid/v1/use-case/embeddings/text-embedding-3-small"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["Cache-Control"] == "no-cache"
        assert request.headers["api-key"] == "api-fixture"
        assert request.headers["Ocp-Apim-Subscription-Key"] == "sub-fixture"
        assert "Authorization" not in request.headers
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"value": [float(len(bodies)), .75], "tokensUsed": 3})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    try:
        client = create_embedder("metiq:text-embedding-3-small", env=env, transport=transport)
        result = asyncio.run(client.aembed(texts, purpose="query"))
        assert bodies == [{"text": text} for text in texts]
        assert result.vectors == ((1., .75), (2., .75), (3., .75))
        assert result.usage == Usage(9)
    finally:
        asyncio.run(transport.aclose())


def test_long_embedding_input_preserves_table_identity_and_truncates(monkeypatch):
    encoding = FixtureEncoding()
    monkeypatch.setattr(ihub_metiq, "_embedding_encoder", lambda model: encoding)
    sent = []

    def handle(request):
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"value": [.1, .2], "tokensUsed": 8191})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    try:
        client = create_embedder("metiq:text-embedding-3-small", env=ENV, transport=transport)
        # Alphabetical JSON puts "columns" before "name", matching upstream retrieval.py.
        text = json.dumps({"columns": [f"COLUMN_{i}" for i in range(20000)], "name": "WIDE_TABLE"}, sort_keys=True)
        client.embed(["short", text])
        assert sent[0] == "short"
        assert '"name": "WIDE_TABLE"' in sent[1] and sent[1].index('"name"') < sent[1].index('"columns"')
        assert len(sent[1]) < len(text)
        assert len(encoding.encode_ordinary(sent[1])) <= 8191
    finally:
        transport.close()


def test_long_embedding_input_without_tokenizer_is_cut_by_characters(monkeypatch):
    # A blocked first-use vocabulary download must not stop company embeddings.
    monkeypatch.setattr(ihub_metiq, "_embedding_encoder", lambda model: None)
    assert ihub_metiq._fit_embedding_text("x" * 50_000, "text-embedding-3-small", 8191) == "x" * 16382
    assert ihub_metiq._fit_embedding_text("short", "text-embedding-3-small", 8191) == "short"


def test_retry_policy_matches_company_provider(caplog):
    with caplog.at_level("WARNING", logger="ihub_metiq"):
        assert RETRY.delay(RateLimitError(retry_after=7.5), 1) == 7.5
    assert "retrying in 7.5s" in caplog.text
    for attempt in range(1, 6):
        assert 55 <= RETRY.delay(RateLimitError(), attempt) <= 55 + 2 ** (attempt - 1)
    assert RETRY.delay(RateLimitError(), 6) is None
    assert RETRY.delay(UnavailableError(), 1) is None
    assert RETRY.delay(ProviderTimeoutError(), 1) is None


def test_company_wait_and_settings():
    assert metiq_error(HttpResult(429, {}, load("rate-limit"))).retry_after == 55.125
    assert metiq_error(HttpResult(429, {}, {"TimeToWait": "1:02:03.5"})).retry_after == 3723.5
    assert metiq_error(HttpResult(429, {}, {"error": '{"TimeToWait": "0:00:07"}'})).retry_after == 7
    assert metiq_error(HttpResult(429, {"retry-after": "10"}, {"TimeToWait": "bad"})).retry_after == 10
    with pytest.raises(ValueError, match="METIQ_ENDPOINT_URL"):
        Settings.from_env({})
    settings = Settings.from_env(ENV | {"METIQ_ENDPOINT_URL": "https://override.invalid"})
    assert settings.base_url.endswith("override.invalid") and "sub-fixture" not in repr(settings)
    use_case = Settings.from_env(ENV | {"METIQ_ENDPOINT_URL": "/my-use-case/"})
    assert use_case.base_url == "https://gateway.invalid/v1/my-use-case"
    default = Settings.from_env({"METIQ_ENDPOINT_URL": "uc", "METIQ_API_KEY": "k",
                                 "OCP_APIM_SUBSCRIPTION_KEY": "s"})
    assert default.base_url == DEFAULT_BASE_URL + "/uc"


@pytest.mark.parametrize("key", ["METIQ_API_KEY", "OCP_APIM_SUBSCRIPTION_KEY"])
@pytest.mark.parametrize("value", [None, "", " \t "])
def test_settings_require_both_nonblank_keys(key, value):
    env = dict(ENV)
    if value is None:
        env.pop(key)
    else:
        env[key] = value
    with pytest.raises(ValueError, match=key) as error:
        Settings.from_env(env)
    assert "api-fixture" not in str(error.value)
    assert "sub-fixture" not in str(error.value)


def test_chat_contract_usage_and_retry_deadline():
    def handle(request):
        assert request.url.path == "/v1/chat"
        body = json.loads(request.content)
        if body["prompt"]["content"] == "limited":
            return httpx.Response(429, json={"TimeToWait": "1:00:00.000"})
        assert body == {"prompt": {"role": "User", "content": "hello"}, "history": [], "filters": []}
        return httpx.Response(200, json=load("chat"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("metiq:x", env=ENV, transport=transport)
    assert client.capabilities.tools and client.capabilities.json_output
    reply = client.complete(ChatRequest((Message.from_text("user", "hello"),)))
    assert reply.message.text == "Fixture reply" and reply.usage == Usage(9, 3, cached_input_tokens=2)
    with pytest.raises(RateLimitError) as err:
        client.complete(ChatRequest((Message.from_text("user", "limited"),)))
    assert err.value.retry_after == 3600
    transport.close()


def chat_reply(content):
    return load("chat") | {"content": content}


def test_chat_wire_contract_matches_company_client():
    env = ENV | {"METIQ_ENDPOINT_URL": "/use-case/"}

    def handle(request):
        assert request.method == "POST"
        assert str(request.url) == "https://gateway.invalid/v1/use-case/chat"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["Cache-Control"] == "no-cache"
        assert request.headers["api-key"] == "api-fixture"
        assert request.headers["Ocp-Apim-Subscription-Key"] == "sub-fixture"
        assert "Authorization" not in request.headers
        assert json.loads(request.content) == {
            "prompt": {"role": "User", "content": "Reply OK."}, "history": [], "filters": [],
        }
        return httpx.Response(200, json=chat_reply("OK"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    try:
        client = create_chat_model("metiq:deployment-label", env=env, transport=transport)
        assert client.complete(ChatRequest((Message.from_text("user", "Reply OK."),))).message.text == "OK"
    finally:
        transport.close()


def test_emulated_system_history_and_json():
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=chat_reply('```json\n{"answer": 42}\n```'))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("metiq:x", env=ENV, transport=transport)
    messages = (Message.from_text("system", "Be exact."), Message.from_text("user", "Q1"),
                Message.from_text("assistant", "A1"), Message.from_text("user", "Q2"))
    reply = client.complete(ChatRequest(messages, json_output=True))
    assert json.loads(reply.message.text) == {"answer": 42}
    body = seen[0]
    assert body["history"] == [{"role": "User", "content": "Q1"}, {"role": "Assistant", "content": "A1"}]
    prompt = body["prompt"]["content"]
    assert prompt.startswith("Be exact.") and prompt.endswith("Q2") and JSON_PROTOCOL in prompt
    transport.close()


def test_emulated_tool_loop():
    seen = []
    replies = iter([
        'Sure.\n{"tool_calls": [{"name": "search", "arguments": {"query": "sales"}}]}',
        "Found the sales dataset.",
    ])

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=chat_reply(next(replies)))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("metiq:x", env=ENV, transport=transport)
    tools = (ToolSpec("search", "Search the catalog", {"type": "object", "properties": {"query": {"type": "string"}}}),)
    history = (Message.from_text("system", "Help."), Message.from_text("user", "Find sales"))
    first = client.complete(ChatRequest(history, tools))
    (call,) = first.message.tool_calls
    assert call.name == "search" and call.parse_arguments() == {"query": "sales"}
    assert '"name": "search"' in seen[0]["prompt"]["content"]
    followup = (*history, first.message, Message.from_text("tool", '{"hits": 1}', tool_call_id=call.id))
    final = client.complete(ChatRequest(followup, tools))
    assert final.message.text == "Found the sales dataset." and not final.message.tool_calls
    body = seen[1]
    assert [m["role"] for m in body["history"]] == ["User", "Assistant"]
    assert call.id in body["history"][1]["content"] and call.id in body["prompt"]["content"]
    assert body["prompt"]["content"].endswith('{"hits": 1}')
    transport.close()
