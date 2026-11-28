"""Neutral, non-streaming model contracts. Tool arguments retain their original JSON text."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
from typing import Any, Literal, Protocol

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

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens)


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


@dataclass(frozen=True)
class ChatResponse:
    message: Message
    usage: Usage = Usage()


@dataclass(frozen=True)
class Embeddings:
    vectors: tuple[tuple[float, ...], ...]
    usage: Usage = Usage()


class ChatModel(Protocol):
    model_id: str
    capabilities: ChatCapabilities

    def complete(self, request: ChatRequest) -> ChatResponse: ...
    async def acomplete(self, request: ChatRequest) -> ChatResponse: ...


class Embedder(Protocol):
    model_id: str
    max_batch_size: int

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
