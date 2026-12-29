"""OpenAI Responses with application-owned history and encrypted reasoning replay."""

from ihub_core import (
    ChatCapabilities, ChatRequest, ChatResponse, ContentFilterError, InvalidRequestError,
    Message, ResponseFormatError, TextPart, ToolCall, Usage,
)

from .codec import HttpCall, HttpResult, http_error, reported

NAMESPACE = "openai.responses"
REASONING_SUMMARIES = ("auto", "concise", "detailed")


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

    def __init__(self, model: str, reasoning_summary: str | None = None):
        if reasoning_summary is not None and reasoning_summary not in REASONING_SUMMARIES:
            raise ValueError(f"OPENAI_REASONING_SUMMARY must be one of {', '.join(REASONING_SUMMARIES)}")
        self.model = model
        self.reasoning_summary = reasoning_summary

    def estimate(self, request, counter):
        return counter.estimate(self, request, "input")

    def count_call(self, request):
        body = self.build(request).json
        return HttpCall("POST", "responses/input_tokens", {k: body[k] for k in ("model", "input", "tools", "text") if k in body})

    @staticmethod
    def usage(body):
        data = body.get("usage") or {}
        return Usage(int(data.get("input_tokens", 0)), int(data.get("output_tokens", 0)),
                     cached_input_tokens=int((data.get("input_tokens_details") or {}).get("cached_tokens", 0)),
                     reasoning_tokens=int((data.get("output_tokens_details") or {}).get("reasoning_tokens", 0)),
                     reported="input_tokens" in data and "output_tokens" in data)

    def build(self, request: ChatRequest) -> HttpCall:
        body = {
            "model": self.model,
            "input": [item for message in request.messages for item in _input_items(message)],
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if self.reasoning_summary:
            body["reasoning"] = {"summary": self.reasoning_summary}
        if request.tools:
            # ToolSpec permits optional fields and arbitrary JSON objects in existing schemas.
            body["tools"] = [{"type": "function", "name": tool.name, "description": tool.description,
                              "parameters": tool.parameters, "strict": False} for tool in request.tools]
            if request.tool_choice == "none":
                body["tool_choice"] = "none"
        if request.json_output:
            body["text"] = {"format": {"type": "json_object"}}
        if request.max_output_tokens is not None:
            body["max_output_tokens"] = request.max_output_tokens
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
        parts, calls, reasoning = [], [], []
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
            elif kind == "reasoning":
                reasoning.extend(part["text"] for part in item.get("summary") or ()
                                 if part.get("type") == "summary_text" and isinstance(part.get("text"), str))
            else:
                raise ResponseFormatError("Unsupported response output item")
        if not parts and not calls:
            raise ResponseFormatError("Missing assistant text or tool calls")
        message = Message("assistant", tuple(parts), tuple(calls), provider_data={NAMESPACE: output},
                          reasoning=tuple(reasoning))
        return ChatResponse(message, self.usage(body), finish_reason=reported(body.get("status")),
                            response_id=reported(body.get("id")), served_model=reported(body.get("model")))
