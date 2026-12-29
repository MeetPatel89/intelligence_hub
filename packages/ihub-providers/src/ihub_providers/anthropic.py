"""Anthropic Messages codec with native tools and a forced tool for JSON object output."""

import json
import os

from ihub_core import (
    ChatCapabilities, ChatRequest, ChatResponse, ContentFilterError, InvalidRequestError,
    Message, ResponseFormatError, TextPart, ToolCall, Usage,
)
from .codec import Binding, HttpCall, HttpResult, http_error, reported


class AnthropicChatCodec:
    capabilities = ChatCapabilities(tools=True, json_output=True)
    error = staticmethod(http_error)

    def __init__(self, model: str):
        self.model = model

    def estimate(self, request, counter):
        return counter.estimate(self, request, "messages")

    def count_call(self, request):
        body = self.build(request).json
        del body["max_tokens"]
        return HttpCall("POST", "messages/count_tokens", body)

    @staticmethod
    def usage(body):
        data = body.get("usage") or {}
        cached = int(data.get("cache_read_input_tokens", 0))
        written = int(data.get("cache_creation_input_tokens", 0))
        return Usage(int(data.get("input_tokens", 0)) + cached + written, int(data.get("output_tokens", 0)),
                     cached_input_tokens=cached, cache_write_tokens=written,
                     reported="input_tokens" in data and "output_tokens" in data)

    def build(self, request: ChatRequest) -> HttpCall:
        system = []
        messages = []
        for message in request.messages:
            if message.role == "system":
                system.append(message.text)
                continue
            if message.role == "tool":
                role = "user"
                blocks = [{"type": "tool_result", "tool_use_id": message.tool_call_id, "content": message.text}]
            else:
                role = message.role
                blocks = [{"type": "text", "text": p.text} for p in message.content if p.text]
                blocks.extend({"type": "tool_use", "id": t.id, "name": t.name, "input": t.parse_arguments()}
                              for t in message.tool_calls)
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"].extend(blocks)
            else:
                messages.append({"role": role, "content": blocks})
        body = {"model": self.model, "max_tokens": request.max_output_tokens or 4096, "messages": messages}
        if system:
            body["system"] = "\n\n".join(system)
        if request.tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                             for t in request.tools]
            if request.tool_choice == "none":
                body["tool_choice"] = {"type": "none"}
        if request.json_output:
            if request.tools:
                raise InvalidRequestError("Anthropic JSON output requires a request without other tools")
            body["tools"] = [{"name": "return_json", "description": "Return the requested JSON object",
                              "input_schema": {"type": "object"}}]
            body["tool_choice"] = {"type": "tool", "name": "return_json"}
        return HttpCall("POST", "messages", body)

    def parse(self, result: HttpResult, request: ChatRequest) -> ChatResponse:
        if result.body.get("stop_reason") == "refusal":
            raise ContentFilterError("Provider declined the request")
        parts, calls = [], []
        for block in result.body["content"]:
            if block["type"] == "text":
                parts.append(TextPart(block["text"]))
            elif block["type"] == "tool_use":
                if not isinstance(block["input"], dict):
                    raise ResponseFormatError("Tool input must be an object")
                calls.append(ToolCall(block["id"], block["name"], json.dumps(block["input"])))
        if request.json_output:
            if len(calls) != 1 or calls[0].name != "return_json":
                raise ResponseFormatError("Missing JSON output")
            parts, calls = [TextPart(calls[0].arguments)], []
        if not (parts or calls):
            raise ResponseFormatError("Missing assistant text or tool calls")
        body = result.body
        return ChatResponse(Message("assistant", tuple(parts), tuple(calls)), self.usage(body),
                            finish_reason=reported(body.get("stop_reason")), response_id=reported(body.get("id")),
                            served_model=reported(body.get("model")))


def chat_model(model, env=None):
    env = os.environ if env is None else env
    headers = {"anthropic-version": "2023-06-01"}
    if key := env.get("ANTHROPIC_API_KEY"):
        headers["x-api-key"] = key
    return Binding(AnthropicChatCodec(model), env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com/v1", headers)
