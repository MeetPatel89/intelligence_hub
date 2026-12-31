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
class HistoryBudget:
    """How much of a conversation an agent is shown again with a follow-up. A turn is one question and what
    came of it. These limit size only: a conversation past them is shortened, never refused.

    `turns` are the latest turns shown whole, and turns before them are shown as short excerpts; 0 keeps and
    shows no history. `turn_tokens` is the most one turn counts for, and `tokens` the most all of them do."""
    turns: int
    turn_tokens: int
    tokens: int

    DEFAULTS = {"ASSISTANT": (3, 1500, 6000), "ANSWERING": (5, 400, 2000)}

    @classmethod
    def from_env(cls, agent: str, env: Mapping[str, str] | None = None):
        """The budget of `agent` (ASSISTANT or ANSWERING) from `<agent>_HISTORY_TURNS`, `_TURN_TOKENS` and `_TOKENS`."""
        env = os.environ if env is None else env
        defaults = cls.DEFAULTS[agent]

        def integer(key, default, low, high=None):
            name = f"{agent}_HISTORY_{key}"
            raw = (env.get(name) or "").strip()
            try:
                n = int(raw) if raw else default
            except ValueError:
                raise ValueError(f"{name} must be a whole number") from None
            if n < low or (high is not None and n > high):
                raise ValueError(f"{name} must be at least {low}" + (f" and at most {high}" if high is not None else ""))
            return n
        turns = integer("TURNS", defaults[0], 0, 50)
        turn_tokens = integer("TURN_TOKENS", defaults[1], 64)
        tokens = integer("TOKENS", max(defaults[2], turn_tokens), 64)
        if tokens < turn_tokens:
            raise ValueError(f"{agent}_HISTORY_TOKENS must be at least {agent}_HISTORY_TURN_TOKENS")
        return cls(turns, turn_tokens, tokens)


@dataclass(frozen=True)
class DescribingBudget:
    """What one go of a fill-in may spend (`gapfill`): model calls, and money when the model has a price. A
    job that reaches either ends there, keeps what it wrote and says what is left. Continuing it is a new go."""
    max_model_calls: int = 1000
    max_cost_micro_usd: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        """From `DESCRIBING_MAX_MODEL_CALLS` and `DESCRIBING_MAX_RUN_COST_USD`."""
        env = os.environ if env is None else env
        raw = (env.get("DESCRIBING_MAX_MODEL_CALLS") or "").strip()
        try:
            calls = int(raw) if raw else cls.max_model_calls
        except ValueError:
            raise ValueError("DESCRIBING_MAX_MODEL_CALLS must be a whole number") from None
        if not 1 <= calls <= 100_000:
            raise ValueError("DESCRIBING_MAX_MODEL_CALLS must be at least 1 and at most 100000")
        price = (env.get("DESCRIBING_MAX_RUN_COST_USD") or "").strip()
        micros = None
        if price:
            try:
                amount = Decimal(price)
            except ArithmeticError as exc:
                raise ValueError("Invalid DESCRIBING_MAX_RUN_COST_USD") from exc
            if not amount.is_finite() or amount < 0:
                raise ValueError("DESCRIBING_MAX_RUN_COST_USD must be finite and nonnegative")
            micros = int(amount * 1_000_000)
        return cls(calls, micros)

    def validate_prices(self, model_id: str, profile: ModelProfile):
        if self.max_cost_micro_usd is not None and profile.prices is None:
            raise ValueError(f"DESCRIBING_MAX_RUN_COST_USD requires configured prices for {model_id}")


@dataclass(frozen=True)
class InvestigationBudget:
    """What one investigation may do beside the limits every run has: how many definitions its agent may read
    after the ones it is given, and for how long it runs."""
    reads: int = 3
    seconds: int = 120

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        """From `INVESTIGATION_READS` (0 to 10) and `INVESTIGATION_SECONDS` (10 to 600)."""
        env = os.environ if env is None else env

        def whole(key, default, low, high):
            raw = (env.get(key) or "").strip()
            try:
                n = int(raw) if raw else default
            except ValueError:
                raise ValueError(f"{key} must be a whole number") from None
            if not low <= n <= high:
                raise ValueError(f"{key} must be at least {low} and at most {high}")
            return n
        return cls(whole("INVESTIGATION_READS", cls.reads, 0, 10), whole("INVESTIGATION_SECONDS", cls.seconds, 10, 600))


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
