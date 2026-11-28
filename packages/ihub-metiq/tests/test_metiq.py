import asyncio
import json
from pathlib import Path

import httpx
import pytest

from ihub_core import ChatRequest, InvalidRequestError, Message, RateLimitError, Usage
from ihub_providers import HttpResult, HttpTransport, create_chat_model, create_embedder
from ihub_metiq import RETRY, Settings, metiq_error

ENV = {"METIQ_API_KEY": "api-fixture", "OCP_APIM_SUBSCRIPTION_KEY": "sub-fixture",
       "METIQ_BASE_URL": "https://gateway.invalid/v1"}


def load(name):
    return json.loads((Path(__file__).with_name("fixtures") / (name + ".json")).read_text())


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


def test_company_wait_and_settings():
    assert metiq_error(HttpResult(429, {}, load("rate-limit"))).retry_after == 55.125
    assert metiq_error(HttpResult(429, {}, {"TimeToWait": "1:02:03.5"})).retry_after == 3723.5
    assert metiq_error(HttpResult(429, {"retry-after": "10"}, {"TimeToWait": "bad"})).retry_after == 10
    with pytest.raises(ValueError, match="METIQ_ENDPOINT_URL"):
        Settings.from_env({})
    for key in ("METIQ_API_KEY", "OCP_APIM_SUBSCRIPTION_KEY"):
        single = Settings.from_env({"METIQ_BASE_URL": ENV["METIQ_BASE_URL"], key: "only-key"})
        assert single.subscription_key == "only-key"
    settings = Settings.from_env(ENV | {"METIQ_ENDPOINT_URL": "https://override.invalid"})
    assert settings.base_url.endswith("override.invalid") and "sub-fixture" not in repr(settings)


def test_provisional_chat_and_retry_deadline():
    def handle(request):
        assert request.url.path == "/v1/chat/x"
        if json.loads(request.content)["messages"][0]["content"] == "limited":
            return httpx.Response(429, json={"TimeToWait": "1:00:00.000"})
        return httpx.Response(200, json=load("provisional-chat"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("metiq:x", env=ENV, transport=transport)
    assert not client.capabilities.tools and not client.capabilities.json_output
    messages = (Message.from_text("user", "hello"),)
    assert client.complete(ChatRequest(messages)).message.text == "Fixture reply"
    with pytest.raises(InvalidRequestError):
        client.complete(ChatRequest(messages, json_output=True))
    with pytest.raises(RateLimitError) as err:
        client.complete(ChatRequest((Message.from_text("user", "limited"),)))
    assert err.value.retry_after == 3600
    transport.close()
