"""Request-scoped AI dependencies. The standalone semantic library defaults to offline."""

from contextlib import contextmanager
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ihub_core import (AuthenticationError, ChatModel, Embedder, InvalidRequestError, ModelProfile, NoOpTelemetry, ProviderError,
                       ProviderTimeoutError, RateLimitError, ResponseFormatError, Telemetry, UnavailableError, VectorStore)
from .budgets import DescribingBudget, HistoryBudget, InvestigationBudget, RunBudget


@dataclass(frozen=True)
class Services:
    chat: ChatModel | None = None
    embedder: Embedder | None = None
    store: VectorStore | None = None
    telemetry: Telemetry = field(default_factory=NoOpTelemetry)
    embedding_namespace: str = "catalog"
    budget: RunBudget | None = None
    profiles: Mapping[str, ModelProfile] = field(default_factory=dict)
    # A running indexer (`indexing.Indexer`): searches then embed only small gaps and read its table snapshot.
    index: Any = None
    # Recorded agent runs (`runlog`): keep prompts, tool results and replies, and for how many days.
    run_content: bool = True
    run_retention_days: int | None = None
    # How many rows of an answer its run keeps: None keeps every row the answer returned, 0 keeps none.
    run_result_rows: int | None = None
    # The word index search cards are found by (`ihub_core.TextIndex`): None is this deployment's own, in its store.
    words: Any = None
    # Where conversations are kept (`conversation_store.ConversationStore`): None is this deployment's SQLite file.
    conversations: Any = None
    # How much of a conversation each agent is shown again with a follow-up: None reads the environment.
    assistant_history: HistoryBudget | None = None
    answering_history: HistoryBudget | None = None
    # Whether an answer may be summarized by the chat model (`insight`), which is then shown figures of the
    # result. False for a deployment whose result values must not reach the provider.
    answer_summary: bool = True
    # Days a conversation nobody adds to is kept before the server deletes it: None keeps it for good.
    conversation_retention_days: int | None = None
    # What one go of a fill-in may spend when a model writes missing descriptions (`gapfill`): None reads
    # the environment.
    describing: DescribingBudget | None = None
    # What one investigation may do (`investigation`): None reads the environment.
    investigating: InvestigationBudget | None = None

    def __post_init__(self):
        if self.embedder is not None:
            from .accounting import MeteredEmbedder
            if not isinstance(self.embedder, MeteredEmbedder):
                object.__setattr__(self, "embedder", MeteredEmbedder(self.embedder))

    def info(self) -> dict:
        caps = self.chat.capabilities if self.chat else None
        return {"configured": self.chat is not None, "model": self.chat.model_id if self.chat else None,
                "embeddings_configured": self.embedder is not None and self.store is not None,
                "tools": bool(caps and caps.tools), "json_output": bool(caps and caps.json_output)}


def failure(error: ProviderError) -> str:
    """Why a model call failed, in words for the person who waited on it. What the provider said stays out."""
    if isinstance(error, AuthenticationError):
        return "Provider authentication failed. Check the configured credentials."
    if isinstance(error, RateLimitError):
        return "The provider rate limit was reached. Retry later."
    if isinstance(error, InvalidRequestError):
        return "The provider rejected the request. Check the model and its input limits."
    if isinstance(error, (ProviderTimeoutError, UnavailableError)):
        return "The provider was unreachable or timed out. Retry when the connection is available."
    if isinstance(error, ResponseFormatError):
        return "The provider returned an unreadable response."
    return "The model provider could not complete this turn."


_current = ContextVar("catalog_ai", default=Services())


def current() -> Services:
    return _current.get()


@contextmanager
def use(services: Services):
    token = _current.set(services)
    try:
        yield services
    finally:
        _current.reset(token)
