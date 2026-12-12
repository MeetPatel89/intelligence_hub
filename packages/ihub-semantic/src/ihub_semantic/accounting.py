"""Estimate, admit and reconcile model calls against one run's independent budgets."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import math
from threading import RLock
from time import monotonic
from uuid import uuid4

from ihub_core import (CallStats, ChatRequest, ChatResponse, Embeddings, Message, ModelProfile, ResponseFormatError,
                       TokenCount, Usage)
from ihub_core.errors import run_deadline
from ihub_core.tokens import Calibration, heuristic_request, heuristic_text, percentile

from . import ai, tracing, usage_ledger
from .budgets import BudgetStop, RunBudget, payload_bytes


@dataclass(frozen=True)
class Estimate:
    raw: TokenCount
    tokens: int
    factor: float
    opaque_tokens: int = 0
    # Appended text and prior usage let us reconcile the observed retention ratio.
    appended: int | None = None
    previous_usage: Usage | None = None
    previous_opaque: bool = False

    @property
    def anchored(self):
        return self.previous_usage is not None


@dataclass
class History:
    ratios: Calibration
    outputs: deque
    retention: deque

    @classmethod
    def load(cls, model_id, operation, method):
        ratios, outputs, retained, _ = usage_ledger.recent(model_id, operation, method)
        return cls(Calibration(ratios), deque(outputs, maxlen=200), deque(retained, maxlen=200))

    def retained(self, output: int | None, profile: ModelProfile) -> int:
        if output is None:
            output = percentile(self.outputs, .95) or profile.opaque_reserve
        ratio = percentile(self.retention, .95) if len(self.retention) >= self.ratios.minimum else 1.
        return math.ceil(output * ratio)


@dataclass(frozen=True)
class Reservation:
    tokens: int
    cost: int
    output: int
    started: float


class TokenAccountant:
    def __init__(self, feature: str, *, run_id=None, author=None, domain=None, limits=None):
        services = ai.current()
        self.model = services.chat
        self.profile = getattr(self.model, "profile", ModelProfile())
        self.limits = limits or services.budget or RunBudget.from_env()
        self.feature, self.author, self.domain = feature, author, domain
        self.run_id = run_id or "RUN-" + uuid4().hex
        self.started = monotonic()
        self._lock = RLock()
        self._history: dict[tuple, History] = {}
        self._anchor: tuple[ChatRequest, ChatResponse] | None = None
        # Key by object identity and keep a strong reference until the run ends.
        self._outputs: dict[int, tuple] = {}
        self.calls = []
        self.usage = Usage()
        self.execution_tokens = self.spent = self.pending_tokens = self.pending_cost = 0
        self._exact_cost = Decimal(0)
        self.model_calls = 0
        self.stop_reason = "completed"

    def history(self, model_id, operation, method):
        key = (model_id, operation, method)
        with self._lock:
            if key not in self._history:
                self._history[key] = History.load(*key)
            return self._history[key]

    def reset_anchor(self):
        self._anchor = None

    def _local(self, request):
        counter = getattr(self.model, "estimate_tokens", None) or getattr(self.model, "count_tokens", heuristic_request)
        return counter(request)

    def estimate(self, request: ChatRequest, *, native=False) -> Estimate:
        count = self.model.count_tokens(request) if native and getattr(self.model, "native_count", False) else self._local(request)
        if count.method == "provider":
            return Estimate(count, count.tokens, 1.)
        model_id = getattr(self.model, "model_id", "offline")
        history = self.history(model_id, "chat", count.method)
        factor = history.ratios.factor(self.profile)
        opaque = sum(history.retained(self._outputs.get(id(m), (None, None))[1], self.profile)
                     for m in request.messages if m.provider_data)
        if self.feature == "assistant" and self._anchor:
            prev, response = self._anchor
            n = len(prev.messages)
            if (prev.tools == request.tools and prev.json_output == request.json_output and
                    request.messages[:n] == prev.messages and len(request.messages) > n and
                    request.messages[n] is response.message):
                suffix = ChatRequest(request.messages[n+1:])
                if not any(m.provider_data for m in suffix.messages):
                    delta = max(0, self._local(suffix).tokens - self._local(ChatRequest(())).tokens)
                    appended = math.ceil(delta * factor)
                    previous_opaque = bool(response.message.provider_data)
                    retained = (history.retained(response.usage.output_tokens, self.profile) if previous_opaque
                                else response.usage.output_tokens)
                    return Estimate(count, response.usage.input_tokens + retained + appended, factor,
                                    opaque, appended, response.usage, previous_opaque)
        return Estimate(count, math.ceil(count.tokens * factor) + opaque, factor, opaque)

    def text_tokens(self, text: str) -> int:
        """About how many tokens `text` adds to a request as one message, by the local counter and this model's
        calibration. For cutting text to a budget: it never asks the provider."""
        if not text:
            return 0
        count = self._local(ChatRequest((Message.from_text("user", text),)))
        delta = max(0, count.tokens - self._local(ChatRequest(())).tokens)
        if count.method == "provider":
            return delta
        history = self.history(getattr(self.model, "model_id", "offline"), "chat", count.method)
        return math.ceil(delta * history.ratios.factor(self.profile))

    def request_bytes(self, request):
        size = getattr(self.model, "request_bytes", None)
        return size(request) if size else payload_bytes(request)

    def check_time(self):
        if self.limits.max_seconds is not None and monotonic() - self.started >= self.limits.max_seconds:
            raise BudgetStop("iterations", "The run reached its time limit.")

    def check_execution(self):
        self.check_time()
        if self.limits.max_run_tokens is not None and self.execution_tokens >= self.limits.max_run_tokens:
            raise BudgetStop("execution", "The run reached its token limit.")
        if self.limits.max_cost_micro_usd is not None and self._exact_cost > self.limits.max_cost_micro_usd:
            raise BudgetStop("execution", "The run reached its cost limit.")

    def _check_completed(self):
        self.check_time()
        if self.limits.max_run_tokens is not None and self.execution_tokens > self.limits.max_run_tokens:
            raise BudgetStop("execution", "Reported usage exceeded the run token limit.")
        if self.limits.max_cost_micro_usd is not None and self._exact_cost > self.limits.max_cost_micro_usd:
            raise BudgetStop("execution", "Reported usage exceeded the run cost limit.")

    def check_generation(self):
        self.check_execution()
        if self.model_calls >= self.limits.max_model_calls:
            raise BudgetStop("iterations", "The run reached its model call limit.")

    def _reserve(self, client, operation, estimate, wire_bytes, output):
        with self._lock:
            if operation == "chat":
                self.check_generation()
            else:
                self.check_execution()
            if wire_bytes > self.limits.max_request_bytes:
                raise BudgetStop("payload", "The request exceeds the HTTP payload limit.")
            if self.limits.max_run_tokens is not None:
                available = self.limits.max_run_tokens - self.execution_tokens - self.pending_tokens - estimate.tokens
                if available < (1 if output else 0):
                    raise BudgetStop("execution", "The next request would exceed the run token limit.")
                output = min(output, available)
            profile = getattr(client, "profile", ModelProfile())
            cost = 0
            if self.limits.max_cost_micro_usd is not None:
                self.limits.validate_prices(client.model_id, profile)
                rates = profile.prices
                input_cost = max(rates.input, rates.cached_input, rates.cache_write) * estimate.tokens
                available = self.limits.max_cost_micro_usd - self._exact_cost - self.pending_cost - input_cost
                if available < 0 or (output and available < rates.output):
                    raise BudgetStop("execution", "The next request would exceed the run cost limit.")
                if rates.output:
                    output = min(output, int(available / rates.output))
                cost = math.ceil(input_cost + rates.output * output)
            reservation = Reservation(estimate.tokens + output, cost, output, monotonic())
            self.pending_tokens += reservation.tokens
            self.pending_cost += cost
            if operation == "chat":
                self.model_calls += 1
            return reservation

    def _finish(self, client, operation, estimate, reservation, usage, stats, *, error=None, output_estimate=0):
        profile = getattr(client, "profile", ModelProfile())
        split = usage.reported and not usage.unattributed_tokens
        if usage.reported:
            charged = usage
            source = "reported" if split else "total_only"
        elif error in ("ContextLengthError", "AuthenticationError", "RateLimitError", "InvalidRequestError"):
            charged, source = Usage(), "rejected"
        else:
            charged, source = Usage(estimate.tokens, output_estimate), "estimated"
        exact_cost = profile.prices.exact_micro_usd(charged) if profile.prices else None
        cost = int(exact_cost.to_integral_value(rounding=ROUND_HALF_UP)) if exact_cost is not None else None
        retained = None
        if not error and split and estimate.previous_opaque and estimate.previous_usage.output_tokens > 0:
            previous = estimate.previous_usage
            retained = min(1., max(0., (usage.input_tokens - previous.input_tokens - estimate.appended) / previous.output_tokens))
        row = {"run_id": self.run_id, "feature": self.feature, "operation": operation, "model": client.model_id,
               "author": self.author, "domain": self.domain, "raw_estimate": estimate.raw.tokens,
               "estimated_input": estimate.tokens, "method": estimate.raw.method, "factor": estimate.factor,
               "opaque_messages": estimate.raw.opaque_messages, "opaque_tokens": estimate.opaque_tokens,
               "anchored": int(estimate.anchored), "retention_sample": retained, "usage_source": source,
               **{k: (v if split or (usage.reported and k == "unattributed_tokens") else None)
                  for k, v in asdict(usage).items() if k != "reported"},
               "execution_tokens": charged.total_tokens, "input_error": estimate.tokens - usage.input_tokens if split else None,
               "cost_micro_usd": cost, "cost_estimated": int(cost is not None and source in ("total_only", "estimated")),
               **asdict(stats), "duration_ms": round((monotonic() - reservation.started) * 1000, 3), "error": error}
        with self._lock:
            hist = self.history(client.model_id, operation, estimate.raw.method)
            row["id"] = usage_ledger.record(row)
            self.calls.append(row)
            self.pending_tokens -= reservation.tokens
            self.pending_cost -= reservation.cost
            self.execution_tokens += charged.total_tokens
            self.spent += cost or 0
            self._exact_cost += exact_cost or 0
            if usage.reported:
                self.usage += usage
            if not error and split:
                if not estimate.raw.opaque_messages and estimate.raw.tokens and estimate.raw.method != "provider":
                    hist.ratios.observe(usage.input_tokens / estimate.raw.tokens)
                if usage.output_tokens:
                    hist.outputs.append(usage.output_tokens)
                if retained is not None:
                    hist.retention.append(retained)
        return row

    def complete(self, request: ChatRequest, estimate: Estimate | None = None) -> ChatResponse:
        # Do this before even an opt-in provider token-count request.
        self.check_generation()
        cap = min(request.max_output_tokens or self.limits.output_reserve(self.profile), self.limits.output_reserve(self.profile))
        request = replace(request, max_output_tokens=cap)
        wire = self.request_bytes(request)
        if wire > self.limits.max_request_bytes:
            raise BudgetStop("payload", "The request exceeds the HTTP payload limit.")
        estimate = estimate or self.estimate(request, native=True)
        if estimate.tokens > self.limits.capacity(self.profile, tools=bool(request.tools)):
            raise BudgetStop("context", "The request exceeds the model input capacity.")
        reservation = self._reserve(self.model, "chat", estimate, wire, cap)
        request = replace(request, max_output_tokens=reservation.output)
        try:
            response = self.model.complete(request)
        except Exception as exc:
            row = self._finish(self.model, "chat", estimate, reservation, getattr(exc, "usage", Usage(reported=False)),
                               getattr(exc, "stats", CallStats()), error=type(exc).__name__)
            tracing.add_call(row, request, error=exc)
            self.check_time()
            raise
        fallback = 0
        if not response.usage.reported:
            visible = replace(response.message, provider_data={})
            fallback = max(1, self._local(ChatRequest((visible,))).tokens - self._local(ChatRequest(())).tokens)
            if response.message.provider_data:
                hist = self.history(self.model.model_id, "chat", estimate.raw.method)
                fallback = max(fallback, math.ceil(percentile(hist.outputs, .95) or self.profile.opaque_reserve))
            fallback = min(fallback, reservation.output)
        row = self._finish(self.model, "chat", estimate, reservation, response.usage, response.stats, output_estimate=fallback)
        # The run record takes the request as sent and the response. The usage row itself stays numeric.
        tracing.add_call(row, request, response)
        self._check_completed()
        if self.feature == "assistant":
            known = response.usage.reported and not response.usage.unattributed_tokens
            if response.message.provider_data:
                self._outputs[id(response.message)] = (response.message, response.usage.output_tokens if known else None)
            self._anchor = (request, response) if known else None
        return response

    def summary(self):
        return {"run_id": self.run_id, "stop_reason": self.stop_reason, "model_calls": self.model_calls,
                "duration_ms": round((monotonic() - self.started) * 1000, 3),
                "execution_tokens": self.execution_tokens, "provider_usage": {k: v for k, v in asdict(self.usage).items() if k != "reported"},
                "cost_micro_usd": self.spent if all(c["cost_micro_usd"] is not None for c in self.calls) else None,
                "priced_micro_usd": self.spent, "estimated_usage": any(c["usage_source"] == "estimated" for c in self.calls),
                "request_bytes": sum(c["request_bytes"] for c in self.calls), "response_bytes": sum(c["response_bytes"] for c in self.calls),
                "calls": self.calls}


_active = ContextVar[TokenAccountant | None]("model_usage_run", default=None)


@contextmanager
def run(feature, *, author=None, domain=None, run_id=None, limits=None):
    active = _active.get()
    if active is not None:
        yield active
        return
    accountant = TokenAccountant(feature, author=author, domain=domain, run_id=run_id, limits=limits)
    token = _active.set(accountant)
    seconds = accountant.limits.max_seconds
    deadline_token = run_deadline.set(accountant.started + seconds if seconds is not None else run_deadline.get())
    try:
        yield accountant
    finally:
        run_deadline.reset(deadline_token)
        _active.reset(token)


class MeteredEmbedder:
    def __init__(self, client):
        self.client = client
        self.model_id = client.model_id
        self.max_batch_size = client.max_batch_size
        self.profile = getattr(client, "profile", ModelProfile())

    @property
    def counting_method(self):
        return getattr(self.client, "counting_method", "heuristic")

    @contextmanager
    def _batch(self, accountant, batch, purpose):
        count = (self.client.count_texts(batch) if hasattr(self.client, "count_texts")
                 else TokenCount(sum(heuristic_text(t) for t in batch), "heuristic"))
        history = accountant.history(self.model_id, "embedding", count.method)
        factor = history.ratios.factor(self.profile)
        estimate = Estimate(count, math.ceil(count.tokens * factor), factor)
        size = self.client.embedding_bytes(batch, purpose) if hasattr(self.client, "embedding_bytes") else payload_bytes(batch)
        reservation = accountant._reserve(self, "embedding", estimate, size, 0)

        def finish(result: Embeddings):
            tracing.add_call(accountant._finish(self, "embedding", estimate, reservation, result.usage, result.stats))
            accountant._check_completed()

        try:
            yield finish
        except BaseException as exc:
            row = accountant._finish(self, "embedding", estimate, reservation, getattr(exc, "usage", Usage(reported=False)),
                                     getattr(exc, "stats", CallStats()), error=type(exc).__name__)
            tracing.add_call(row, error=exc)
            accountant.check_time()
            raise

    def embed(self, texts, *, purpose="document"):
        parts = []
        with run("retrieval") as account:
            for start in range(0, len(texts), self.max_batch_size):
                batch = texts[start:start + self.max_batch_size]
                with self._batch(account, batch, purpose) as record:
                    result = self.client.embed(batch, purpose=purpose)
                record(result)
                parts.append(result)
        return self._combine(parts)

    async def aembed(self, texts, *, purpose="document"):
        parts = []
        with run("retrieval") as account:
            for start in range(0, len(texts), self.max_batch_size):
                batch = texts[start:start + self.max_batch_size]
                with self._batch(account, batch, purpose) as record:
                    result = await self.client.aembed(batch, purpose=purpose)
                record(result)
                parts.append(result)
        return self._combine(parts)

    @staticmethod
    def _combine(parts):
        usage, stats = Usage(), CallStats(0)
        vectors = []
        for part in parts:
            if vectors and part.vectors and len(vectors[0]) != len(part.vectors[0]):
                raise ResponseFormatError("Embedding dimensions changed between batches")
            usage += part.usage
            stats += part.stats
            vectors.extend(part.vectors)
        return Embeddings(tuple(vectors), usage, stats)
