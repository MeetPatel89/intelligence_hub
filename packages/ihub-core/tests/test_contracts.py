import asyncio
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from ihub_core import (
    And, AuthenticationError, ChatRequest, ChatResponse, Eq, In, Message, MissingDependencyError,
    NoOpTelemetry, Not, Or, RateLimitError, RetryPolicy, ToolCall, UnavailableError, Usage, load_plugin, matches,
)
from ihub_core import plugins
from ihub_core.testing import FakeChatModel, FakeEmbedder


def test_fakes_preserve_requests_usage_and_errors():
    msg = Message.from_text("assistant", "done")
    req = ChatRequest((Message.from_text("user", "hello"),))
    fake = FakeChatModel([ChatResponse(msg, Usage(1, 2)), UnavailableError()])
    assert asyncio.run(fake.acomplete(req)).message.text == "done"
    with pytest.raises(UnavailableError):
        fake.complete(req)
    assert fake.requests == [req, req]
    with pytest.raises(FrozenInstanceError):
        msg.role = "system"
    embedder = FakeEmbedder(lambda t: [len(t), 1])
    assert asyncio.run(embedder.aembed(["hello"], purpose="query")).vectors == ((5, 1),)
    assert embedder.calls == [(("hello",), "query")]
    with pytest.raises(ValueError):
        ToolCall("id", "search", "[]").parse_arguments()


def test_filter_semantics_and_retry_policy():
    where = And((In("region", ("EU", "US")), Not(Or((Eq("private", True), Eq("archived", True))))))
    assert matches(where, {"region": "EU"})
    assert not matches(where, {"region": "US", "private": True})
    assert not matches(Eq("absent", None), {})
    retry = RetryPolicy()
    assert retry.delay(RateLimitError(retry_after=60), 1) == 60
    assert retry.delay(UnavailableError(), 3) is None
    assert retry.delay(AuthenticationError(), 1) is None
    NoOpTelemetry().start_call("chat", "fake").finish(usage=Usage(1))


def test_discovery_requires_one_entry(monkeypatch):
    for entries, error in [([], MissingDependencyError), ([1, 2], ValueError)]:
        monkeypatch.setattr(plugins, "entry_points", lambda **kw: entries)
        with pytest.raises(error):
            load_plugin("ihub.chat_models", "demo")
    monkeypatch.setattr(plugins, "entry_points", lambda **kw: [SimpleNamespace(load=lambda: str)])
    assert load_plugin("ihub.chat_models", "demo") is str
