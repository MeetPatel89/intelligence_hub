import asyncio
import json
from pathlib import Path

import httpx
import pytest

from ihub_core import (
    AuthenticationError, ChatRequest, ContentFilterError, ContextLengthError, InvalidRequestError, Message,
    ProviderTimeoutError, RateLimitError, ResponseFormatError, RetryPolicy, ToolSpec, Usage,
)
from ihub_providers import HttpTransport, create_chat_model, create_embedder
from ihub_providers.openai import OpenAIEmbeddingCodec


def fixture(name):
    return json.loads((Path(__file__).with_name("fixtures") / (name + ".json")).read_text())


def test_anthropic_chat_wire_roundtrip():
    bodies = []

    def handle(req):
        body = json.loads(req.content)
        bodies.append(body)
        assert body["model"] == "example"
        assert req.url.path == "/v1/messages" and req.headers["x-api-key"] == "test"
        assert body["tools"][0]["input_schema"]["type"] == "object"
        assert body["system"] == "Rules"
        if len(body["messages"]) > 1:
            assert body["messages"][-1]["content"][0]["tool_use_id"] == "t1"
        return httpx.Response(200, json=fixture("anthropic-chat"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("anthropic:example", env={"ANTHROPIC_API_KEY": "test"}, transport=transport)
    request = ChatRequest((Message.from_text("system", "Rules"), Message.from_text("user", "Hi")),
                          (ToolSpec("look", "Lookup", {"type": "object"}),))
    reply = client.complete(request)
    assert reply.message.tool_calls[0].parse_arguments() == {"id": 1} and reply.usage == Usage(6, 2)
    # The provider's own account of the response is kept when it gives one.
    assert (reply.finish_reason, reply.response_id, reply.served_model) == ("tool_use", None, None)
    followup = ChatRequest((*request.messages, reply.message, Message.from_text("tool", "ok", tool_call_id="t1")), request.tools)
    assert asyncio.run(client.acomplete(followup)) == reply
    # A reply asked for in text keeps the tools in the request and tells the provider to call none.
    client.complete(ChatRequest(followup.messages, request.tools, tool_choice="none"))
    assert bodies[2]["tool_choice"] == {"type": "none"} and bodies[2]["tools"] == bodies[1]["tools"]
    assert all("tool_choice" not in body for body in bodies[:2])
    asyncio.run(transport.aclose())


def test_batch_order_retry_and_usage(monkeypatch):
    inputs = []
    monkeypatch.setattr(OpenAIEmbeddingCodec, "max_batch_size", 2)

    def handle(req):
        values = json.loads(req.content)["input"]
        inputs.append(values)
        if len(inputs) == 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=fixture("openai-embeddings"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_embedder("openai:test", env={}, retry=RetryPolicy(base_delay=0), transport=transport)
    result = asyncio.run(client.aembed(["a", "b", "c", "d"]))
    assert result.vectors == ((1, 0), (0, 1)) * 2 and result.usage == Usage(10)
    assert inputs == [["a", "b"], ["c", "d"], ["c", "d"]]
    assert client.embed([]).vectors == ()
    asyncio.run(transport.aclose())


@pytest.mark.parametrize("status,body,error", [
    (401, {}, AuthenticationError), (400, {"error": {"code": "context_length_exceeded"}}, ContextLengthError),
    (400, {"error": {"code": "content_filter"}}, ContentFilterError), (400, {}, InvalidRequestError),
    (200, {"data": [{"index": 2}]}, ResponseFormatError), (200, [], ResponseFormatError), (429, {}, RateLimitError),
])
def test_terminal_error_and_deadline(status, body, error):
    count = 0

    def handle(_):
        nonlocal count
        count += 1
        return httpx.Response(status, json=body, headers={"Retry-After": "1000"})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_embedder("openai:m", env={}, transport=transport)
    with pytest.raises(error):
        client.embed(["text"])
    assert count == 1
    transport.close()


def test_async_concurrency_and_timeout_release():
    active = peak = 0

    async def handle(req):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.02)
        finally:
            active -= 1
        return httpx.Response(200, json=fixture("openai-responses-text"))

    async def run():
        transport = HttpTransport(transport=httpx.MockTransport(handle), max_concurrency=1)
        client = create_chat_model("openai:m", env={}, transport=transport)
        request = ChatRequest((Message.from_text("user", "Hi"),))
        fast = create_chat_model("openai:m", env={}, transport=transport, retry=RetryPolicy(deadline=.001))
        with pytest.raises(ProviderTimeoutError):
            await fast.acomplete(request)
        await asyncio.gather(*(client.acomplete(request) for _ in range(3)))
        await transport.aclose()

    asyncio.run(run())
    assert active == 0 and peak == 1


def test_anthropic_json_output():
    def handle(req):
        assert json.loads(req.content)["tool_choice"]["name"] == "return_json"
        return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "return_json", "id": "x", "input": {"answer": 42}}]})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("anthropic:m", env={}, transport=transport)
    result = client.complete(ChatRequest((Message.from_text("user", "Return JSON"),), json_output=True))
    assert json.loads(result.message.text) == {"answer": 42} and not result.message.tool_calls
    transport.close()
