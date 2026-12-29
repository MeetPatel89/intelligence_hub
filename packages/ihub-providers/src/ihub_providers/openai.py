"""OpenAI Responses bindings and embeddings codec."""

import os

from ihub_core import Embeddings, ResponseFormatError, Usage
from .codec import Binding, EmbeddingRequest, HttpCall, HttpResult, http_error
from .responses import OpenAIResponsesCodec


class OpenAIEmbeddingCodec:
    max_batch_size = 2048
    error = staticmethod(http_error)

    def __init__(self, model: str):
        self.model = model

    def build(self, request: EmbeddingRequest) -> HttpCall:
        return HttpCall("POST", "embeddings", {"model": self.model, "input": list(request.texts)})

    @staticmethod
    def usage(body):
        usage = body.get("usage") or {}
        return Usage(int(usage.get("prompt_tokens", 0)), reported="prompt_tokens" in usage)

    def parse(self, result: HttpResult, request: EmbeddingRequest) -> Embeddings:
        rows = sorted(result.body["data"], key=lambda row: row["index"])
        if [row["index"] for row in rows] != list(range(len(request.texts))):
            raise ResponseFormatError("Embedding indexes do not match the request")
        return Embeddings(tuple(tuple(map(float, r["embedding"])) for r in rows),
                          self.usage(result.body))


def _bind(codec, env):
    env = os.environ if env is None else env
    key = env.get("OPENAI_API_KEY")
    headers = {"Authorization": f"Bearer {key}", "api-key": key} if key else {}
    return Binding(codec, env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1", headers)


def chat_model(model, env=None):
    summary = (os.environ if env is None else env).get("OPENAI_REASONING_SUMMARY") or None
    return _bind(OpenAIResponsesCodec(model, reasoning_summary=summary), env)


def embedder(model, env=None):
    return _bind(OpenAIEmbeddingCodec(model), env)
