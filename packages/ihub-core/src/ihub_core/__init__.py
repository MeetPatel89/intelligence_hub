"""Public Intelligence Hub contracts. This package requires only Python 3.14+."""

from .errors import (
    AuthenticationError, ContentFilterError, ContextLengthError, InvalidRequestError, MissingDependencyError,
    ProviderError, ProviderTimeoutError, RateLimitError, ResponseFormatError, RetryPolicy, UnavailableError,
)
from .models import (
    ChatCapabilities, ChatModel, ChatRequest, ChatResponse, Embedder, Embeddings, Message, Purpose,
    Role, TextPart, ToolCall, ToolSpec, Usage,
)
from .plugins import load_plugin, provider_name
from .telemetry import NoOpTelemetry, Span, Telemetry
from .text import TextCounts, TextIndex, TextRecord, TextStatistics
from .tokens import Calibration, CallStats, ModelProfile, TokenCount, TokenPrices
from .vectors import And, Collection, Eq, Filter, In, Metric, Not, Or, Scalar, VectorHit, VectorRecord, VectorStore, matches

__all__ = [
    "And", "AuthenticationError", "Calibration", "CallStats", "ChatCapabilities", "ChatModel", "ChatRequest", "ChatResponse", "Collection",
    "ContentFilterError", "ContextLengthError", "Embedder", "Embeddings", "Eq", "Filter", "In", "InvalidRequestError",
    "Message", "Metric", "MissingDependencyError", "ModelProfile", "NoOpTelemetry", "Not", "Or", "ProviderError",
    "ProviderTimeoutError", "Purpose", "RateLimitError", "ResponseFormatError", "RetryPolicy", "Role", "Scalar",
    "Span", "Telemetry", "TextCounts", "TextIndex", "TextPart", "TextRecord", "TextStatistics", "TokenCount", "TokenPrices", "ToolCall", "ToolSpec", "UnavailableError", "Usage", "VectorHit", "VectorRecord",
    "VectorStore", "load_plugin", "matches", "provider_name",
]
