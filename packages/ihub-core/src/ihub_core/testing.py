"""Scriptable models for offline consumer tests."""

from collections.abc import Callable, Iterable, Sequence

from .models import ChatCapabilities, ChatRequest, ChatResponse, Embeddings, Purpose, Usage
from .tokens import ModelProfile, TokenCount, heuristic_request


class FakeChatModel:
    def __init__(self, responses: Iterable[ChatResponse | Exception] | Callable[[ChatRequest], ChatResponse] = (),
                 *, model_id="fake:chat", capabilities=ChatCapabilities(tools=True, json_output=True),
                 profile=ModelProfile()):
        self.model_id = model_id
        self.profile = profile
        self.capabilities = capabilities
        self.requests: list[ChatRequest] = []
        self._responses = responses if callable(responses) else iter(responses)

    def count_tokens(self, request: ChatRequest) -> TokenCount:
        return heuristic_request(request)

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if callable(self._responses):
            return self._responses(request)
        response = next(self._responses, None)
        if response is None:
            raise AssertionError("Unexpected chat request: fake responses exhausted")
        if isinstance(response, Exception):
            raise response
        return response

    async def acomplete(self, request: ChatRequest) -> ChatResponse:
        return self.complete(request)


class FakeEmbedder:
    def __init__(self, encode: Callable[[str], Sequence[float]], *, model_id="fake:embedding", max_batch_size=64):
        self.model_id = model_id
        self.max_batch_size = max_batch_size
        self.calls: list[tuple[tuple[str, ...], Purpose]] = []
        self._encode = encode

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        self.calls.append((tuple(texts), purpose))
        return Embeddings(tuple(tuple(self._encode(text)) for text in texts), Usage(len(texts)))

    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        return self.embed(texts, purpose=purpose)
