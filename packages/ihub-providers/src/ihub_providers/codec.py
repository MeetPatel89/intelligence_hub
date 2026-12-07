"""Pure HTTP codecs and the binding returned by a provider entry point."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import json
from typing import Any, Protocol

from ihub_core import (
    AuthenticationError, CallStats, ContentFilterError, ContextLengthError, InvalidRequestError, ProviderError,
    ProviderTimeoutError, Purpose, RateLimitError, RetryPolicy, UnavailableError,
)


@dataclass(frozen=True)
class HttpCall:
    method: str
    path: str
    json: dict

    def payload_bytes(self) -> int:
        return len(json.dumps(self.json, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: Mapping[str, str]
    body: Any
    stats: CallStats = CallStats()


@dataclass(frozen=True)
class EmbeddingRequest:
    texts: tuple[str, ...]
    purpose: Purpose


class Codec[Request, Response](Protocol):
    def build(self, request: Request) -> HttpCall: ...
    def parse(self, result: HttpResult, request: Request) -> Response: ...
    def error(self, result: HttpResult) -> ProviderError: ...


@dataclass(frozen=True)
class Binding:
    codec: Codec
    base_url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    retry: RetryPolicy = RetryPolicy()


def reported(value) -> str | None:
    """A response fact as the provider wrote it, when it wrote one."""
    return value if isinstance(value, str) and value else None


def retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0, seconds) if math.isfinite(seconds) else None


def http_error(result: HttpResult) -> ProviderError:
    error = result.body.get("error") if isinstance(result.body, dict) else None
    codes = {str(error.get(k, "")).lower() for k in ("code", "type")} if isinstance(error, dict) else set()
    if result.status == 429:
        return RateLimitError(retry_after=retry_after(result.headers.get("retry-after")))
    if result.status in (401, 403):
        return AuthenticationError("Provider rejected credentials")
    if result.status in (408, 504):
        return ProviderTimeoutError("Provider timed out")
    if result.status >= 500:
        return UnavailableError(f"Provider unavailable (HTTP {result.status})")
    if result.status == 413 or codes & {"context_length_exceeded", "prompt_too_long"} or (
        result.status == 400 and isinstance(error, dict) and "prompt is too long" in str(error.get("message", "")).lower()
    ):
        return ContextLengthError("Request exceeds the provider context window")
    if codes & {"content_filter", "content_policy_violation"}:
        return ContentFilterError("Provider filtered the request")
    return InvalidRequestError(f"Provider rejected the request (HTTP {result.status})")
