"""OpenAI bindings, embeddings, and an explicit Chat Completions compatibility codec."""

import os

from ihub_core import (
    ChatCapabilities, ChatRequest, ChatResponse, ContentFilterError, Embeddings, Message,
    ResponseFormatError, TextPart, ToolCall, Usage,
)
from .codec import Binding, EmbeddingRequest, HttpCall, HttpResult, http_error
from .responses import OpenAIResponsesCodec


def _message(message: Message) -> dict:
    body = {"role": message.role, "content": message.text}
    if message.tool_calls:
        body["tool_calls"] = [{"type": "function", "id": call.id,
                               "function": {"name": call.name, "arguments": call.arguments}}
                              for call in message.tool_calls]
    if message.tool_call_id is not None:
        body["tool_call_id"] = message.tool_call_id
    return body


class OpenAIChatCodec:
    capabilities = ChatCapabilities(tools=True, json_output=True)
    error = staticmethod(http_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: ChatRequest) -> HttpCall:
        body = {"model": self.model, "messages": [_message(m) for m in request.messages], "temperature": 0}
        if request.tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                               "parameters": t.parameters}} for t in request.tools]
        if request.json_output:
            body["response_format"] = {"type": "json_object"}
        return HttpCall("POST", "chat/completions", body)

    def parse(self, result: HttpResult, request: ChatRequest) -> ChatResponse:
        choice = result.body["choices"][0]
        msg = choice["message"]
        if choice.get("finish_reason") == "content_filter" or msg.get("refusal"):
            raise ContentFilterError("Provider filtered the response")
        calls = tuple(ToolCall(t["id"], t["function"]["name"], t["function"]["arguments"])
                      for t in msg.get("tool_calls") or ())
        text = msg.get("content")
        if not isinstance(text, str) and not (text is None and calls):
            raise ResponseFormatError("Missing assistant text or tool calls")
        content = (TextPart(text),) if text else ()
        usage = result.body.get("usage") or {}
        return ChatResponse(Message("assistant", content, calls),
                            Usage(int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))))


class OpenAIEmbeddingCodec:
    max_batch_size = 2048
    error = staticmethod(http_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: EmbeddingRequest) -> HttpCall:
        return HttpCall("POST", "embeddings", {"model": self.model, "input": list(request.texts)})

    def parse(self, result: HttpResult, request: EmbeddingRequest) -> Embeddings:
        rows = sorted(result.body["data"], key=lambda row: row["index"])
        if [row["index"] for row in rows] != list(range(len(request.texts))):
            raise ResponseFormatError("Embedding indexes do not match the request")
        usage = result.body.get("usage") or {}
        return Embeddings(tuple(tuple(map(float, r["embedding"])) for r in rows), Usage(int(usage.get("prompt_tokens", 0))))


def _bind(codec, env):
    env = os.environ if env is None else env
    key = env.get("OPENAI_API_KEY")
    headers = {"Authorization": f"Bearer {key}", "api-key": key} if key else {}
    return Binding(codec, env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1", headers)


def chat_model(model, env=None):
    return _bind(OpenAIResponsesCodec(model), env)


def chat_completions_model(model, env=None):
    return _bind(OpenAIChatCodec(model), env)


def embedder(model, env=None):
    return _bind(OpenAIEmbeddingCodec(model), env)
