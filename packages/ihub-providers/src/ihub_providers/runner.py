"""Batching → telemetry → per-call retry → transport admission → codec."""

import asyncio
from collections.abc import Sequence
from contextlib import contextmanager
import math
from time import monotonic, sleep

from ihub_core import (
    ChatRequest, ChatResponse, Embeddings, InvalidRequestError, NoOpTelemetry, ProviderError,
    ProviderTimeoutError, Purpose, ResponseFormatError, RetryPolicy, Telemetry, Usage, load_plugin,
)
from .codec import Binding, EmbeddingRequest, HttpResult
from .transport import HttpTransport


class Runner:
    def __init__(self, model_id: str, binding: Binding, transport: HttpTransport | None,
                 retry: RetryPolicy | None, telemetry: Telemetry | None):
        self.model_id = model_id
        self.binding = binding
        self.transport = transport if transport is not None else HttpTransport()
        self._owns_transport = transport is None
        self.retry = retry or binding.retry
        self.telemetry = telemetry or NoOpTelemetry()

    def _parse(self, result: HttpResult, request):
        codec = self.binding.codec
        if not 200 <= result.status < 300:
            raise codec.error(result)
        try:
            return codec.parse(result, request)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
            raise ResponseFormatError("Malformed provider response") from exc

    def _delay(self, error: ProviderError, attempt: int, deadline: float) -> float:
        delay = self.retry.delay(error, attempt)
        if delay is None or delay >= deadline - monotonic():
            raise error
        return delay

    @contextmanager
    def _span(self, operation, request):
        capture = self.telemetry.capture_content
        span = self.telemetry.start_call(operation, self.model_id, input=request if capture else None)
        try:
            yield lambda result: span.finish(usage=result.usage, output=result if capture else None)
        except BaseException as exc:
            span.finish(error=type(exc).__name__)
            raise

    def run(self, operation, request):
        with self._span(operation, request) as finish:
            call = self.binding.codec.build(request)
            deadline = monotonic() + self.retry.deadline
            for attempt in range(1, self.retry.max_attempts + 1):
                try:
                    result = self._parse(self.transport.send(self.binding, call, deadline), request)
                    finish(result)
                    return result
                except ProviderError as exc:
                    sleep(self._delay(exc, attempt, deadline))

    async def arun(self, operation, request):
        with self._span(operation, request) as finish:
            call = self.binding.codec.build(request)
            deadline = monotonic() + self.retry.deadline
            for attempt in range(1, self.retry.max_attempts + 1):
                try:
                    try:
                        response = await self.transport.asend(self.binding, call, deadline)
                    except TimeoutError as exc:
                        raise ProviderTimeoutError("Provider request deadline expired") from exc
                    result = self._parse(response, request)
                    finish(result)
                    return result
                except ProviderError as exc:
                    await asyncio.sleep(self._delay(exc, attempt, deadline))

    def close(self):
        if self._owns_transport:
            self.transport.close()

    async def aclose(self):
        if self._owns_transport:
            await self.transport.aclose()


class ChatClient(Runner):
    @property
    def capabilities(self):
        return self.binding.codec.capabilities

    def _check(self, request: ChatRequest):
        caps = self.capabilities
        if request.tools and not caps.tools or request.json_output and not caps.json_output:
            raise InvalidRequestError("Model does not support the requested output capability")
        if not caps.system_prompt and any(m.role == "system" for m in request.messages):
            raise InvalidRequestError("Model does not accept system prompts")
        if not caps.multi_turn and sum(m.role != "system" for m in request.messages) > 1:
            raise InvalidRequestError("Model does not accept conversation history")

    def complete(self, request: ChatRequest) -> ChatResponse:
        self._check(request)
        return self.run("chat", request)

    async def acomplete(self, request: ChatRequest) -> ChatResponse:
        self._check(request)
        return await self.arun("chat", request)


class EmbeddingClient(Runner):
    @property
    def max_batch_size(self) -> int:
        return self.binding.codec.max_batch_size

    def _batches(self, texts: Sequence[str], purpose: Purpose):
        for start in range(0, len(texts), self.max_batch_size):
            yield EmbeddingRequest(tuple(texts[start:start + self.max_batch_size]), purpose)

    def _parse(self, result: HttpResult, request: EmbeddingRequest) -> Embeddings:
        result = super()._parse(result, request)
        if len(result.vectors) != len(request.texts) or not result.vectors:
            raise ResponseFormatError("Embedding count does not match the request")
        width = len(result.vectors[0])
        if not width or any(len(v) != width or not all(math.isfinite(x) for x in v) for v in result.vectors):
            raise ResponseFormatError("Invalid embedding dimensions or values")
        return result

    @staticmethod
    def _combine(parts) -> Embeddings:
        vectors = []
        usage = Usage()
        for part in parts:
            if vectors and len(vectors[0]) != len(part.vectors[0]):
                raise ResponseFormatError("Embedding dimensions changed between batches")
            vectors.extend(part.vectors)
            usage += part.usage
        return Embeddings(tuple(vectors), usage)

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        return self._combine(self.run("embedding", batch) for batch in self._batches(texts, purpose))

    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        parts = [await self.arun("embedding", batch) for batch in self._batches(texts, purpose)]
        return self._combine(parts)


def _binding(group, model_id, env):
    provider, separator, model = model_id.partition(":")
    if not provider or not separator or not model:
        raise ValueError("Use a model ID of the form provider:model")
    return load_plugin(group, provider)(model, env)


def create_chat_model(model_id: str, *, env=None, transport: HttpTransport | None = None,
                      retry: RetryPolicy | None = None, telemetry: Telemetry | None = None) -> ChatClient:
    return ChatClient(model_id, _binding("ihub.chat_models", model_id, env), transport, retry, telemetry)


def create_embedder(model_id: str, *, env=None, transport: HttpTransport | None = None,
                    retry: RetryPolicy | None = None, telemetry: Telemetry | None = None) -> EmbeddingClient:
    return EmbeddingClient(model_id, _binding("ihub.embedders", model_id, env), transport, retry, telemetry)
