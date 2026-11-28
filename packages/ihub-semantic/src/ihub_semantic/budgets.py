"""Independent context, execution, iteration and HTTP payload limits for a run."""
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
import json
import math
import os

from ihub_core import ModelProfile


class BudgetStop(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def payload_bytes(value) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=asdict)
    return len(text.encode("utf-8"))


@dataclass(frozen=True)
class RunBudget:
    input_ceiling: int | None = None
    max_run_tokens: int | None = None
    max_cost_micro_usd: int | None = None
    max_model_calls: int = 8
    max_tool_calls: int = 24
    max_refreshes: int = 2
    max_context_retries: int = 2
    max_seconds: float | None = None
    max_request_bytes: int = 4 * 1024 * 1024
    tool_result_bytes: int = 6000
    tool_reserve: int = 2048
    soft_ratio: float = .75

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        env = os.environ if env is None else env
        def integer(key, default=None, *, minimum=1):
            value = env.get("ASSISTANT_" + key)
            n = int(value) if value else default
            if n is not None and n < minimum:
                raise ValueError(f"ASSISTANT_{key} must be at least {minimum}")
            return n
        price = env.get("ASSISTANT_MAX_RUN_COST_USD")
        micros = None
        if price:
            try:
                amount = Decimal(price)
            except ArithmeticError as exc:
                raise ValueError("Invalid ASSISTANT_MAX_RUN_COST_USD") from exc
            if not amount.is_finite() or amount < 0:
                raise ValueError("ASSISTANT_MAX_RUN_COST_USD must be finite and nonnegative")
            micros = int(amount * 1_000_000)
        seconds = float(env["ASSISTANT_MAX_RUN_SECONDS"]) if env.get("ASSISTANT_MAX_RUN_SECONDS") else None
        soft = float(env.get("ASSISTANT_CONTEXT_SOFT_RATIO", ".75"))
        if seconds is not None and (not math.isfinite(seconds) or seconds <= 0):
            raise ValueError("ASSISTANT_MAX_RUN_SECONDS must be positive and finite")
        if not 0 < soft <= 1:
            raise ValueError("ASSISTANT_CONTEXT_SOFT_RATIO must be greater than zero and at most one")
        return cls(integer("INPUT_TOKEN_BUDGET"), integer("MAX_RUN_TOKENS"), micros,
                   integer("MAX_MODEL_CALLS", 8), integer("MAX_TOOL_CALLS", 24, minimum=0),
                   integer("MAX_CONTEXT_REFRESHES", 2, minimum=0), min(2, integer("MAX_CONTEXT_RETRIES", 2, minimum=0)),
                   seconds, integer("MAX_REQUEST_BYTES", cls.max_request_bytes),
                   integer("MAX_TOOL_RESULT_BYTES", 6000, minimum=128),
                   integer("TOOL_RESULT_RESERVE_TOKENS", 2048, minimum=0), soft)

    def output_reserve(self, profile: ModelProfile) -> int:
        return profile.max_output_tokens or (min(4096, max(1, profile.context_window // 4)) if profile.context_window else 4096)

    def capacity(self, profile: ModelProfile, *, tools: bool) -> int:
        if profile.context_window:
            room = profile.context_window - self.output_reserve(profile)
            room -= self.tool_reserve if tools else 0
        else:
            # Without a deployment window, 32k is an input allowance after reserves.
            room = 32768
        return max(0, min(room, self.input_ceiling) if self.input_ceiling is not None else room)

    def validate_prices(self, model_id: str, profile: ModelProfile):
        if self.max_cost_micro_usd is not None and profile.prices is None:
            raise ValueError(f"A run cost cap requires configured prices for {model_id}")
