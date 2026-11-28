"""MetIQ bindings. Settings are read only when constructing a client."""

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
import re
from urllib.parse import quote

from ihub_core import (
    ChatCapabilities, ChatRequest, ChatResponse, Embeddings, InvalidRequestError, Message,
    RateLimitError, ResponseFormatError, RetryPolicy, Usage,
)
from ihub_providers import Binding, EmbeddingRequest, HttpCall, HttpResult, http_error

RETRY = RetryPolicy(max_attempts=5, base_delay=55, max_delay=220, deadline=900)


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: str | None = field(repr=False)
    subscription_key: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        env = os.environ if env is None else env
        base = env.get("METIQ_ENDPOINT_URL") or env.get("METIQ_BASE_URL")
        if not base:
            raise ValueError("Set METIQ_ENDPOINT_URL or METIQ_BASE_URL")
        api_key = env.get("METIQ_API_KEY")
        subscription_key = env.get("OCP_APIM_SUBSCRIPTION_KEY") or api_key
        if not subscription_key:
            raise ValueError("Set OCP_APIM_SUBSCRIPTION_KEY or METIQ_API_KEY")
        return cls(base, api_key, subscription_key)

    def bind(self, codec) -> Binding:
        headers = {"Ocp-Apim-Subscription-Key": self.subscription_key}
        if self.api_key:
            headers["api-key"] = self.api_key
        return Binding(codec, self.base_url, headers, RETRY)


def metiq_error(result: HttpResult):
    error = http_error(result)
    if isinstance(error, RateLimitError) and isinstance(result.body, dict):
        value = result.body.get("TimeToWait")
        if not value and isinstance(result.body.get("error"), dict):
            value = result.body["error"].get("TimeToWait")
        match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d(?:\.\d+)?)", str(value))
        if match:
            hours, minutes, seconds = match.groups()
            wait = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            return RateLimitError(retry_after=max(wait, error.retry_after or 0))
    return error


class MetIQEmbeddingCodec:
    max_batch_size = 1
    error = staticmethod(metiq_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: EmbeddingRequest) -> HttpCall:
        if len(request.texts) != 1:
            raise InvalidRequestError("MetIQ accepts one text per embedding request")
        return HttpCall("POST", "embeddings/" + quote(self.model, safe=""), {"text": request.texts[0]})

    @staticmethod
    def usage(body):
        return Usage(int(body.get("tokensUsed", 0)), reported="tokensUsed" in body)

    def parse(self, result: HttpResult, request: EmbeddingRequest) -> Embeddings:
        vector = result.body["value"]
        if not isinstance(vector, list):
            raise ResponseFormatError("Expected a MetIQ embedding array")
        return Embeddings((tuple(map(float, vector)),), self.usage(result.body))


class MetIQChatCodec:
    """Provisional text-only contract pending confirmation from the internal API."""
    capabilities = ChatCapabilities(tools=False, json_output=False, system_prompt=False, multi_turn=False)
    error = staticmethod(metiq_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: ChatRequest) -> HttpCall:
        return HttpCall("POST", "chat/" + quote(self.model, safe=""),
                        {"messages": [{"role": m.role, "content": m.text} for m in request.messages]})

    @staticmethod
    def usage(body):
        return Usage(unattributed_tokens=int(body.get("tokensUsed", 0)), reported="tokensUsed" in body)

    def parse(self, result: HttpResult, request: ChatRequest) -> ChatResponse:
        value = result.body["value"]
        if not isinstance(value, str):
            raise ResponseFormatError("Expected MetIQ chat text")
        return ChatResponse(Message.from_text("assistant", value), self.usage(result.body))


def chat_model(model, env=None):
    return Settings.from_env(env).bind(MetIQChatCodec(model))


def embedder(model, env=None):
    return Settings.from_env(env).bind(MetIQEmbeddingCodec(model))
