"""Provider-independent errors and per-request retry policy."""

from contextvars import ContextVar
from dataclasses import dataclass
import math
from .models import Usage
from .tokens import CallStats

# A caller may impose an earlier monotonic deadline across several model calls.
run_deadline: ContextVar[float | None] = ContextVar("ihub_run_deadline", default=None)


class ProviderError(Exception):
    """A model call failed. Messages should be safe for operational logs."""
    stats = CallStats(attempts=0)
    usage = Usage(reported=False)


class RateLimitError(ProviderError):
    def __init__(self, message="Rate limited", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderTimeoutError(ProviderError):
    pass


class UnavailableError(ProviderError):
    pass


class AuthenticationError(ProviderError):
    pass


class InvalidRequestError(ProviderError):
    pass


class ContextLengthError(InvalidRequestError):
    pass


class ContentFilterError(InvalidRequestError):
    pass


class ResponseFormatError(ProviderError):
    pass


class MissingDependencyError(ImportError):
    def __init__(self, requirement: str):
        self.requirement = requirement
        super().__init__(f"Install {requirement} to use this integration")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 30.0
    deadline: float = 90.0

    def __post_init__(self):
        durations = (self.base_delay, self.max_delay, self.deadline)
        if self.max_attempts < 1 or not all(math.isfinite(d) and d >= 0 for d in durations) or not self.deadline:
            raise ValueError("Retry attempts and deadline must be positive and delays finite and nonnegative")

    def delay(self, error: ProviderError, attempt: int) -> float | None:
        """Return seconds before the next attempt, or None for a terminal failure."""
        if attempt >= self.max_attempts or not isinstance(error, (RateLimitError, ProviderTimeoutError, UnavailableError)):
            return None
        delay = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        if isinstance(error, RateLimitError) and error.retry_after is not None:
            delay = max(delay, error.retry_after)
        return delay
