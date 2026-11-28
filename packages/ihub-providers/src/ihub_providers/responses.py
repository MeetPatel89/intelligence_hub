"""OpenAI Responses with application-owned history and encrypted reasoning replay."""

from ihub_core import (
    ChatCapabilities, ChatRequest, ChatResponse, ContentFilterError, InvalidRequestError,
    Message, ResponseFormatError, TextPart, ToolCall, Usage,
)

from .codec import HttpCall, HttpResult, http_error

NAMESPACE = "openai.responses"


def _input_items(message: Message) -> list[dict]:
    if message.role == "tool":
        if not message.tool_call_id:
            raise InvalidRequestError("Tool results require the originating call ID")
        return [{"type": "function_call_output", "call_id": message.tool_call_id, "output": message.text}]
    if message.role == "assistant" and NAMESPACE in message.provider_data:
        return message.provider_data[NAMESPACE]
    items = []
    if message.content:
        items.append({"role": message.role, "content": message.text})
    items.extend({"type": "function_call", "call_id": call.id, "name": call.name, "arguments": call.arguments}
                 for call in message.tool_calls)
    return items


class OpenAIResponsesCodec:
    capabilities = ChatCapabilities(tools=True, json_output=True)
    error = staticmethod(http_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: ChatRequest) -> HttpCall:
        body = {
            "model": self.model,
            "input": [item for message in request.messages for item in _input_items(message)],
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if request.tools:
            # ToolSpec permits optional fields and arbitrary JSON objects in existing schemas.
            body["tools"] = [{"type": "function", "name": tool.name, "description": tool.description,
                              "parameters": tool.parameters, "strict": False} for tool in request.tools]
        if request.json_output:
            body["text"] = {"format": {"type": "json_object"}}
        return HttpCall("POST", "responses", body)

    def parse(self, result: HttpResult, request: ChatRequest) -> ChatResponse:
        body = result.body
        if body.get("status") == "failed":
            code = (body.get("error") or {}).get("code")
            status = {"server_error": 503, "rate_limit_exceeded": 429}.get(code, 400)
            raise http_error(HttpResult(status, result.headers, body))
        if body.get("status") == "incomplete" and (body.get("incomplete_details") or {}).get("reason") == "content_filter":
            raise ContentFilterError("Provider filtered the response")
        if body.get("status") != "completed":
            raise ResponseFormatError("Provider response did not complete")
        output = body["output"]
        if not isinstance(output, list):
            raise ResponseFormatError("Expected a list of response output items")
        parts, calls = [], []
        for item in output:
            kind = item["type"]
            if kind == "message":
                if item["role"] != "assistant":
                    raise ResponseFormatError("Expected an assistant message")
                for part in item["content"]:
                    if part["type"] == "refusal":
                        raise ContentFilterError("Provider refused the response")
                    if part["type"] != "output_text" or not isinstance(part["text"], str):
                        raise ResponseFormatError("Unsupported assistant content")
                    parts.append(TextPart(part["text"]))
            elif kind == "function_call":
                values = (item["call_id"], item["name"], item["arguments"])
                if not all(isinstance(value, str) for value in values):
                    raise ResponseFormatError("Invalid function call")
                calls.append(ToolCall(*values))
            elif kind != "reasoning":
                raise ResponseFormatError("Unsupported response output item")
        if not parts and not calls:
            raise ResponseFormatError("Missing assistant text or tool calls")
        usage = body.get("usage") or {}
        message = Message("assistant", tuple(parts), tuple(calls), provider_data={NAMESPACE: output})
        return ChatResponse(message, Usage(int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))))
