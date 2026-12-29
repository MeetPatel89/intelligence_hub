import asyncio
import json
from pathlib import Path

import httpx
import pytest

from ihub_core import (
    ChatRequest, ContentFilterError, InvalidRequestError, Message, ResponseFormatError,
    RetryPolicy, ToolCall, ToolSpec, Usage,
)
from ihub_providers import HttpTransport, create_chat_model


def fixture(name):
    return json.loads((Path(__file__).with_name("fixtures") / f"openai-responses-{name}.json").read_text())


def test_responses_stateless_tool_loop_sync_and_async():
    requests = []
    tool = ToolSpec("look", "Lookup", {"type": "object", "properties": {"id": {"type": "integer"}}})

    def handle(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["authorization"] == "Bearer fixture-key"
        body = json.loads(request.content)
        assert body["model"] == "example"
        assert body["store"] is False
        assert body["include"] == ["reasoning.encrypted_content"]
        assert "temperature" not in body and "messages" not in body and "previous_response_id" not in body
        assert "reasoning" not in body  # Summaries are opt-in: some models reject the parameter.
        assert body["tools"] == [{"type": "function", "name": tool.name, "description": tool.description,
                                  "parameters": tool.parameters, "strict": False}]
        assert "tool_choice" not in body or len(requests) == 2
        requests.append(body)
        return httpx.Response(200, json=fixture("tools" if len(requests) == 1 else "text"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("openai:example", env={"OPENAI_API_KEY": "fixture-key"}, transport=transport)
    request = ChatRequest((Message.from_text("system", "Rules"), Message.from_text("user", "Look up records")), (tool,))
    reply = client.complete(request)
    assert reply.message.text == "I will look up both records."
    assert reply.usage == Usage(6, 12)
    assert [call.id for call in reply.message.tool_calls] == ["call_1", "call_2"]
    assert [call.parse_arguments() for call in reply.message.tool_calls] == [{"id": 1}, {"id": 2}]
    assert "fixture-opaque-reasoning" not in repr(reply.message)
    assert reply.message.reasoning == ()
    followup = ChatRequest((*request.messages, reply.message,
                            Message.from_text("tool", "one", tool_call_id="call_1"),
                            Message.from_text("tool", "two", tool_call_id="call_2")), request.tools)
    final = asyncio.run(client.acomplete(followup))
    assert final.message.text == "Found both records." and final.usage == Usage(30, 4)
    assert (final.finish_reason, final.response_id, final.served_model) == ("completed", "resp_text", None)
    assert requests[1]["input"] == requests[0]["input"] + fixture("tools")["output"] + [
        {"type": "function_call_output", "call_id": "call_1", "output": "one"},
        {"type": "function_call_output", "call_id": "call_2", "output": "two"},
    ]
    # A reply asked for in text keeps the tools in the request and tells the provider to call none.
    closing = client.complete(ChatRequest(followup.messages, request.tools, tool_choice="none"))
    assert closing.message.text == "Found both records."
    assert requests[2]["tool_choice"] == "none" and requests[2]["tools"] == requests[1]["tools"]
    assert requests[2]["input"] == requests[1]["input"]
    asyncio.run(transport.aclose())


def test_responses_json_and_neutral_history():
    def handle(request):
        body = json.loads(request.content)
        assert body["text"] == {"format": {"type": "json_object"}}
        assert "response_format" not in body
        assert body["input"] == [
            {"role": "user", "content": "Look up a record"},
            {"role": "assistant", "content": "Looking"},
            {"type": "function_call", "call_id": "t1", "name": "look", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "t1", "output": "ok"},
            {"role": "user", "content": "Return JSON"},
        ]
        response = fixture("text")
        response["output"][0]["content"] = [{"type": "output_text", "text": '{"answer":42}'}]
        return httpx.Response(200, json=response)

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("openai:example", env={}, transport=transport)
    history = (Message.from_text("user", "Look up a record"),
               Message("assistant", Message.from_text("assistant", "Looking").content,
                       (ToolCall("t1", "look", "{}"),), provider_data={"another.provider": []}),
               Message.from_text("tool", "ok", tool_call_id="t1"), Message.from_text("user", "Return JSON"))
    assert json.loads(client.complete(ChatRequest(history, json_output=True)).message.text) == {"answer": 42}
    with pytest.raises(InvalidRequestError, match="call ID"):
        client.complete(ChatRequest((Message.from_text("tool", "missing id"),)))
    transport.close()


@pytest.mark.parametrize("body,error", [
    ({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}, ResponseFormatError),
    ({"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}, ContentFilterError),
    ({"status": "failed", "error": {"code": "invalid_request"}}, InvalidRequestError),
    ({"status": "in_progress"}, ResponseFormatError),
    ({"status": "completed", "output": []}, ResponseFormatError),
    ({"status": "completed", "output": {}}, ResponseFormatError),
    ({"status": "completed", "output": [{"type": "reasoning", "summary": []}]}, ResponseFormatError),
    ({"status": "completed", "output": [{"type": "message", "role": "assistant",
                                         "content": [{"type": "refusal", "refusal": "Declined"}]}]}, ContentFilterError),
    ({"status": "completed", "output": [{"type": "function_call", "id": "fc_1"}]}, ResponseFormatError),
    ({"status": "completed", "output": [{"type": "function_call", "call_id": "t1", "name": "look",
                                         "arguments": {}}]}, ResponseFormatError),
    ({"status": "completed", "output": [{"type": "message", "role": "assistant",
                                         "content": [{"type": "output_text", "text": None}]}]}, ResponseFormatError),
])
def test_responses_failures_do_not_return_partial_results(body, error):
    transport = HttpTransport(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)))
    client = create_chat_model("openai:example", env={}, transport=transport)
    with pytest.raises(error):
        client.complete(ChatRequest((Message.from_text("user", "Hi"),)))
    transport.close()


def test_responses_failed_server_error_retries():
    calls = 0

    def handle(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"status": "failed", "error": {"code": "server_error"}})
        return httpx.Response(200, json=fixture("text"))

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    client = create_chat_model("openai:example", env={}, transport=transport, retry=RetryPolicy(base_delay=0))
    assert client.complete(ChatRequest((Message.from_text("user", "Hi"),))).message.text == "Found both records."
    assert calls == 2
    transport.close()


def test_responses_reasoning_summaries_are_requested_on_opt_in_and_shown_apart_from_replay():
    output = [{"type": "reasoning", "id": "rs_1", "encrypted_content": "fixture-opaque-reasoning", "summary": [
                  {"type": "summary_text", "text": "**Finding the table**\n\nThe licenses dataset fits."},
                  {"type": "summary_text", "text": "Checking the status codes next."}]},
              {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}]
    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "completed", "output": output, "usage": {}})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    env = {"OPENAI_REASONING_SUMMARY": "auto"}
    client = create_chat_model("openai:example", env=env, transport=transport)
    reply = client.complete(ChatRequest((Message.from_text("user", "Hi"),)))
    assert bodies[0]["reasoning"] == {"summary": "auto"}
    assert reply.message.reasoning == ("**Finding the table**\n\nThe licenses dataset fits.", "Checking the status codes next.")
    assert reply.message.provider_data["openai.responses"] == output  # Replay is unchanged.
    with pytest.raises(ValueError, match="OPENAI_REASONING_SUMMARY"):
        create_chat_model("openai:example", env={"OPENAI_REASONING_SUMMARY": "verbose"}, transport=transport)
    transport.close()
