"""Neutral, non-streaming model contracts. Tool arguments retain their original JSON text."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
from typing import Any, Literal, Protocol
from .tokens import CallStats, ModelProfile, TokenCount

type Role = Literal["system", "user", "assistant", "tool"]
type Purpose = Literal["document", "query"]


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def parse_arguments(self) -> dict:
        value = json.loads(self.arguments)
        if not isinstance(value, dict):
            raise ValueError("Tool arguments must be a JSON object")
        return value


@dataclass(frozen=True)
class Message:
    role: Role
    content: tuple[TextPart, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    provider_data: dict[str, Any] = field(default_factory=dict, repr=False)
    # Summaries of the model's reasoning written by the provider, for display only. Replay uses provider_data.
    reasoning: tuple[str, ...] = ()

    @classmethod
    def from_text(cls, role: Role, text: str, *, tool_call_id: str | None = None):
        return cls(role, (TextPart(text),), tool_call_id=tool_call_id)

    @property
    def text(self) -> str:
        return "".join(part.text for part in self.content)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    unattributed_tokens: int = 0
    reported: bool = True

    def __post_init__(self):
        counts = (self.input_tokens, self.output_tokens, self.cached_input_tokens, self.cache_write_tokens,
                  self.reasoning_tokens, self.unattributed_tokens)
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("Token usage must be nonnegative integers")
        if self.cached_input_tokens + self.cache_write_tokens > self.input_tokens or self.reasoning_tokens > self.output_tokens:
            raise ValueError("Usage breakdown exceeds its total")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.unattributed_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens,
                     self.cached_input_tokens + other.cached_input_tokens, self.cache_write_tokens + other.cache_write_tokens,
                     self.reasoning_tokens + other.reasoning_tokens, self.unattributed_tokens + other.unattributed_tokens,
                     self.reported and other.reported)


@dataclass(frozen=True)
class ChatCapabilities:
    tools: bool = False
    json_output: bool = False
    system_prompt: bool = True
    multi_turn: bool = True
    streaming: bool = False


@dataclass(frozen=True)
class ChatRequest:
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    json_output: bool = False
    max_output_tokens: int | None = None
    # "none" asks for a reply in text although tools are offered, so the tools stay part of the request. A model
    # whose tools are described in its prompt may still call one: a caller that must not run it checks the reply.
    tool_choice: str = "auto"

    def __post_init__(self):
        if self.max_output_tokens is not None and (type(self.max_output_tokens) is not int or self.max_output_tokens < 1):
            raise ValueError("max_output_tokens must be a positive integer")
        if self.tool_choice not in ("auto", "none"):
            raise ValueError("tool_choice must be auto or none")


@dataclass(frozen=True)
class ChatResponse:
    message: Message
    usage: Usage = Usage(reported=False)
    stats: CallStats = field(default=CallStats(), compare=False)
    # What the provider said about this response, when it says: why generation ended, the provider's own
    # ID for the response and the model that served it. For records only; nothing branches on them.
    finish_reason: str | None = field(default=None, compare=False)
    response_id: str | None = field(default=None, compare=False)
    served_model: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Embeddings:
    vectors: tuple[tuple[float, ...], ...]
    usage: Usage = Usage(reported=False)
    stats: CallStats = field(default=CallStats(), compare=False)


class ChatModel(Protocol):
    model_id: str
    capabilities: ChatCapabilities
    profile: ModelProfile

    def count_tokens(self, request: ChatRequest) -> TokenCount: ...

    def complete(self, request: ChatRequest) -> ChatResponse: ...
    async def acomplete(self, request: ChatRequest) -> ChatResponse: ...


class Embedder(Protocol):
    model_id: str
    max_batch_size: int

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
