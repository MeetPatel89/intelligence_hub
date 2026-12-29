"""Batching → telemetry → per-call retry → transport admission → codec."""

import asyncio
import hashlib
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import replace
import math
from time import monotonic, sleep

from ihub_core import (
    CallStats, ChatModel, ChatRequest, ChatResponse, Embedder, Embeddings, InvalidRequestError, ModelProfile,
    NoOpTelemetry, ProviderError, ProviderTimeoutError, Purpose, ResponseFormatError, RetryPolicy, Telemetry, TokenCount,
    Usage, load_plugin,
)
from ihub_core.errors import run_deadline
from ihub_core.tokens import heuristic_request
from .codec import Binding, Context, Direct, EmbeddingRequest, HttpResult
from .counting import LocalCounter
from .transport import HttpTransport


@contextmanager
def call_span(telemetry: Telemetry, model_id: str, operation: str, request):
    """Report one model call: yields what to call with its result. A client a plug-in makes itself uses it too,
    so its calls are reported the way an HTTP call is."""
    capture = telemetry.capture_content
    span = telemetry.start_call(operation, model_id, input=request if capture else None)
    try:
        yield lambda result: span.finish(usage=result.usage, output=result if capture else None)
    except BaseException as exc:
        span.finish(error=type(exc).__name__)
        raise


def call_deadline(retry: RetryPolicy) -> float:
    """When a call that starts now must have ended: the policy's deadline, or the run's when that is earlier."""
    deadline = monotonic() + retry.deadline
    run = run_deadline.get()
    return min(deadline, run) if run is not None else deadline


class Runner:
    def __init__(self, model_id: str, binding: Binding, transport: HttpTransport | None,
                 retry: RetryPolicy | None, telemetry: Telemetry | None, profile: ModelProfile | None = None):
        self.model_id = model_id
        self.binding = binding
        self.transport = transport if transport is not None else HttpTransport()
        self._owns_transport = transport is None
        self.retry = retry or binding.retry
        self.telemetry = telemetry or NoOpTelemetry()
        provider, _, name = model_id.partition(":")
        self.profile = profile or ModelProfile(family=provider if provider in ("openai", "anthropic") else None)
        self.counter = LocalCounter(name, self.profile)
        self.native_count = self.profile.native_count and hasattr(binding.codec, "count_call")

    def request_bytes(self, request):
        return self.binding.codec.build(request).payload_bytes()

    def _parse(self, result: HttpResult, request):
        codec = self.binding.codec
        if not 200 <= result.status < 300:
            raise codec.error(result)
        try:
            return codec.parse(result, request)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
            raise ResponseFormatError("Malformed provider response") from exc

    def _failure_stats(self, error: ProviderError, response: HttpResult | None, stats: CallStats) -> CallStats:
        if response is None:
            stats += CallStats()
        elif isinstance(response.body, dict) and (usage := getattr(self.binding.codec, "usage", None)):
            try:
                error.usage = usage(response.body)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                pass  # Malformed usage cannot replace the original provider error.
        error.stats = stats
        return stats

    def _deadline(self) -> float:
        return call_deadline(self.retry)

    def _delay(self, error: ProviderError, attempt: int, deadline: float) -> float:
        delay = self.retry.delay(error, attempt)
        if delay is None or delay >= deadline - monotonic():
            raise error
        return delay

    def _span(self, operation, request):
        return call_span(self.telemetry, self.model_id, operation, request)

    def run(self, operation, request):
        with self._span(operation, request) as finish:
            call = self.binding.codec.build(request)
            deadline = self._deadline()
            stats = CallStats(0)
            for attempt in range(1, self.retry.max_attempts + 1):
                response = None
                try:
                    response = self.transport.send(self.binding, call, deadline)
                    stats += response.stats
                    result = replace(self._parse(response, request), stats=stats)
                    finish(result)
                    return result
                except ProviderError as exc:
                    stats = self._failure_stats(exc, response, stats)
                    sleep(self._delay(exc, attempt, deadline))

    async def arun(self, operation, request):
        with self._span(operation, request) as finish:
            call = self.binding.codec.build(request)
            deadline = self._deadline()
            stats = CallStats(0)
            for attempt in range(1, self.retry.max_attempts + 1):
                response = None
                try:
                    try:
                        response = await self.transport.asend(self.binding, call, deadline)
                    except TimeoutError as exc:
                        raise ProviderTimeoutError("Provider request deadline expired") from exc
                    stats += response.stats
                    result = replace(self._parse(response, request), stats=stats)
                    finish(result)
                    return result
                except ProviderError as exc:
                    stats = self._failure_stats(exc, response, stats)
                    await asyncio.sleep(self._delay(exc, attempt, deadline))

    def close(self):
        if self._owns_transport:
            self.transport.close()

    async def aclose(self):
        if self._owns_transport:
            await self.transport.aclose()


class ChatClient(Runner):
    @property
    def counting_method(self):
        if self.native_count:
            return "provider"
        return self.counter.method if hasattr(self.binding.codec, "estimate") else "heuristic"

    def estimate_tokens(self, request: ChatRequest) -> TokenCount:
        codec = self.binding.codec
        return codec.estimate(request, self.counter) if hasattr(codec, "estimate") else heuristic_request(request)

    def count_tokens(self, request: ChatRequest) -> TokenCount:
        if self.native_count:
            try:
                call = self.binding.codec.count_call(request)
                result = self.transport.send(self.binding, call, self._deadline())
                if not 200 <= result.status < 300:
                    raise self.binding.codec.error(result)
                tokens = result.body["input_tokens"]
                if type(tokens) is not int or tokens < 0:
                    raise ValueError("Invalid input token count")
                return TokenCount(tokens, "provider", sum(bool(m.provider_data) for m in request.messages))
            except (ProviderError, KeyError, TypeError, ValueError):
                self.native_count = False
        return self.estimate_tokens(request)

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
    def counting_method(self):
        return self.counter.method

    def count_texts(self, texts) -> TokenCount:
        return TokenCount(sum(self.counter.text(t) for t in texts), self.counting_method)

    def embedding_bytes(self, texts, purpose):
        return self.request_bytes(EmbeddingRequest(tuple(texts), purpose))

    @property
    def max_batch_size(self) -> int:
        return self.binding.codec.max_batch_size

    @property
    def namespace(self) -> str:
        """What keeps this embedder's vectors apart from those of another endpoint that serves a model of the
        same name: a digest of the endpoint."""
        return hashlib.sha256(self.binding.base_url.rstrip("/").encode()).hexdigest()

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
        stats = CallStats(0)
        for part in parts:
            if vectors and len(vectors[0]) != len(part.vectors[0]):
                raise ResponseFormatError("Embedding dimensions changed between batches")
            vectors.extend(part.vectors)
            usage += part.usage
            stats += part.stats
        return Embeddings(tuple(vectors), usage, stats)

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        return self._combine(self.run("embedding", batch) for batch in self._batches(texts, purpose))

    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        parts = [await self.arun("embedding", batch) for batch in self._batches(texts, purpose)]
        return self._combine(parts)


def _create(group, client, model_id, env, transport, retry, telemetry, profile):
    provider, separator, model = model_id.partition(":")
    if not provider or not separator or not model:
        raise ValueError("Use a model ID of the form provider:model")
    made = load_plugin(group, provider)(model, env)
    if isinstance(made, Direct):  # the plug-in's own client: no HTTP transport is opened for it
        return made.make(Context(model_id, telemetry or NoOpTelemetry(), profile, retry))
    return client(model_id, made, transport, retry, telemetry, profile)


def create_chat_model(model_id: str, *, env=None, transport: HttpTransport | None = None,
                      retry: RetryPolicy | None = None, telemetry: Telemetry | None = None,
                      profile: ModelProfile | None = None) -> ChatModel:
    """The chat model `provider:model` names: a `ChatClient` over HTTP, or the client its plug-in makes."""
    return _create("ihub.chat_models", ChatClient, model_id, env, transport, retry, telemetry, profile)


def create_embedder(model_id: str, *, env=None, transport: HttpTransport | None = None,
                    retry: RetryPolicy | None = None, telemetry: Telemetry | None = None,
                    profile: ModelProfile | None = None) -> Embedder:
    """The embedder `provider:model` names: an `EmbeddingClient` over HTTP, or the client its plug-in makes."""
    return _create("ihub.embedders", EmbeddingClient, model_id, env, transport, retry, telemetry, profile)
