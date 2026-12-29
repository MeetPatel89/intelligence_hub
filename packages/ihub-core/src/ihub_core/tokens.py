"""Provider-neutral token estimates, deployment profiles and rolling calibration."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
import json
import math
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .models import ChatRequest, Usage

type CountMethod = Literal["provider", "tokenizer", "heuristic"]


@dataclass(frozen=True)
class TokenCount:
    tokens: int
    method: CountMethod
    opaque_messages: int = 0


@dataclass(frozen=True)
class CallStats:
    attempts: int = 1
    request_bytes: int = 0
    response_bytes: int = 0

    def __add__(self, other: CallStats) -> CallStats:
        return CallStats(self.attempts + other.attempts, self.request_bytes + other.request_bytes,
                         self.response_bytes + other.response_bytes)


@dataclass(frozen=True)
class TokenPrices:
    """USD per million tokens. Subcategories default to the ordinary input rate."""
    input: Decimal
    output: Decimal
    cached_input: Decimal | None = None
    cache_write: Decimal | None = None

    def __post_init__(self):
        for key in ("input", "output", "cached_input", "cache_write"):
            value = getattr(self, key)
            if value is None and key in ("cached_input", "cache_write"):
                value = self.input
            try:
                rate = Decimal(str(value))
            except ArithmeticError as exc:
                raise ValueError(f"Invalid price for {key}") from exc
            if not rate.is_finite() or rate < 0:
                raise ValueError(f"Invalid price for {key}")
            object.__setattr__(self, key, rate)

    def exact_micro_usd(self, usage: Usage) -> Decimal:
        ordinary = usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens
        amount = (ordinary * self.input + usage.cached_input_tokens * self.cached_input
                  + usage.cache_write_tokens * self.cache_write + usage.output_tokens * self.output)
        # A total-only gateway cannot attribute tokens to a price category.
        return amount + usage.unattributed_tokens * max(self.input, self.cached_input, self.cache_write, self.output)

    def micro_usd(self, usage: Usage, *, upper: bool = False) -> int:
        return int(self.exact_micro_usd(usage).to_integral_value(rounding=ROUND_CEILING if upper else ROUND_HALF_UP))


@dataclass(frozen=True)
class ModelProfile:
    family: Literal["openai", "anthropic"] | None = None
    encoding: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    safety_margin: float | None = None
    native_count: bool = False
    prices: TokenPrices | None = None
    factor_ceiling: float = 3.0
    opaque_reserve: int = 1024

    def __post_init__(self):
        if self.family not in (None, "openai", "anthropic"):
            raise ValueError("Unknown model family")
        if self.encoding is not None and (not isinstance(self.encoding, str) or not self.encoding.strip()):
            raise ValueError("encoding must be a nonempty name")
        if type(self.native_count) is not bool:
            raise ValueError("native_count must be a boolean")
        for key in ("context_window", "max_output_tokens", "opaque_reserve"):
            value = getattr(self, key)
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError(f"{key} must be a positive integer")
        if self.opaque_reserve is None:
            raise ValueError("opaque_reserve must be positive")
        if self.context_window and self.max_output_tokens and self.max_output_tokens >= self.context_window:
            raise ValueError("Output reserve must leave room for input")
        margin = self.safety_margin
        if margin is None:
            margin = 0.30 if self.family == "anthropic" else 0.15
            object.__setattr__(self, "safety_margin", margin)
        if not math.isfinite(margin) or margin < 0 or not math.isfinite(self.factor_ceiling) or self.factor_ceiling < 1:
            raise ValueError("Invalid safety margin or factor ceiling")


def percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)] if ordered else None


class Calibration:
    """Nearest-rank rolling percentiles. Supply observations oldest first."""
    def __init__(self, samples: Iterable[float] = (), *, window: int = 200, minimum: int = 20):
        self.samples: deque[float] = deque(maxlen=window)
        self.minimum = minimum
        for ratio in samples:
            self.observe(ratio)

    def observe(self, ratio: float) -> None:
        if math.isfinite(ratio) and ratio >= 0:
            self.samples.append(ratio)

    def factor(self, profile: ModelProfile) -> float:
        factor = 1 + profile.safety_margin
        if len(self.samples) >= self.minimum:
            factor = percentile(self.samples, .95)
        return min(profile.factor_ceiling, max(1.0, factor))


def heuristic_text(text: str) -> int:
    # Count Unicode characters. Non-ASCII text gets additional allowance on cold start.
    ascii_chars = len(text) if text.isascii() else sum(char.isascii() for char in text)
    return math.ceil(ascii_chars / 4 + len(text) - ascii_chars)


def heuristic_request(request: ChatRequest) -> TokenCount:
    count = 3 + (8 if request.json_output else 0)
    opaque = 0
    for message in request.messages:
        if message.provider_data:
            opaque += 1
            continue
        count += 4 + heuristic_text(message.text) + heuristic_text(message.tool_call_id or "")
        for call in message.tool_calls:
            count += 4 + heuristic_text(call.name + call.id + call.arguments)
    for tool in request.tools:
        count += 8 + heuristic_text(json.dumps(asdict(tool), ensure_ascii=False, separators=(",", ":")))
    return TokenCount(count, "heuristic", opaque)
