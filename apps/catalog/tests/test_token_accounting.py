"""Token estimation, usage reconciliation and deployment-specific limits."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest
import sqlalchemy as sa

from ihub_core import ChatRequest, ChatResponse, InvalidRequestError, Message, ModelProfile, TokenCount, TokenPrices, Usage
from ihub_core.testing import FakeChatModel, FakeEmbedder
from ihub_semantic import accounting, ai, store, tracing, usage_ledger
from ihub_semantic.budgets import BudgetStop, RunBudget
from ihub_semantic.storage.tables import model_calls
from catalog_api.settings import Settings


class MeasuredChat(FakeChatModel):
    def count_tokens(self, request):
        return TokenCount(3 + sum(len(m.text) for m in request.messages if not m.provider_data),
                          "tokenizer", sum(bool(m.provider_data) for m in request.messages))


def test_calibration_survives_reopening_and_opaque_anchors_reset():
    model = MeasuredChat(lambda _: ChatResponse(Message("assistant", provider_data={"opaque": "x" * 30000}), Usage(30, 8)))
    request = ChatRequest((Message.from_text("user", "x" * 17),))
    with ai.use(ai.Services(chat=model)):
        first = accounting.TokenAccountant("planner", limits=RunBudget(max_model_calls=25))
        for _ in range(20):
            response = first.complete(request)
        assert first.calls[0]["factor"] == 1.15 and first.calls[0]["estimated_input"] == 23
        second = accounting.TokenAccountant("assistant")
        assert second.estimate(request).factor == 1.5
        response = second.complete(request)
        next_request = ChatRequest((*request.messages, response.message, Message.from_text("tool", "abcd", tool_call_id="t")))
        est = second.estimate(next_request)
        assert est.anchored and est.tokens == 30 + 8 + 6
        second.complete(next_request)
        second.reset_anchor()
        est = second.estimate(next_request)
        assert not est.anchored and est.tokens == 36 + 8
        assert second.calls[1]["retention_sample"] == 0
        ratios, _, _, _ = usage_ledger.recent(model.model_id, "chat", "tokenizer")
        assert len(ratios) == 21
        unknown = ChatRequest((Message("assistant", provider_data={"state": "private"}),))
        assert second.estimate(unknown).opaque_tokens == 8  # historical p95
    with store.catalog_conn() as conn:
        rows = conn.all(sa.select(model_calls))
        assert len(rows) == 22 and "private" not in str([dict(row) for row in rows])


def test_a_recorded_run_keeps_each_call_with_its_request_while_the_ledger_stays_numeric():
    reply = ChatResponse(Message.from_text("assistant", "private answer"), Usage(9, 3), finish_reason="completed")
    model = MeasuredChat([reply, InvalidRequestError("private provider detail")])
    request = ChatRequest((Message.from_text("user", "private question"),), max_output_tokens=64)
    with ai.use(ai.Services(chat=model, embedder=FakeEmbedder(lambda _: [1., 0.]))), tracing.collect() as trace:
        with accounting.run("planner") as account, tracing.span("Model call", kind="model"):
            account.complete(request)
            with pytest.raises(InvalidRequestError):
                account.complete(request)
        ai.current().embedder.embed(["private text"])
    first, failed, embedding = trace.calls
    assert first["span"] == failed["span"] == trace.spans[0]["id"] and embedding["span"] is None
    assert first["request"] is model.requests[0] and first["request"].max_output_tokens == 64
    assert first["response"].message.text == "private answer" and first["error"] is None
    assert failed["response"] is None and str(failed["error"]) == "private provider detail"
    assert (embedding["row"]["operation"], embedding["request"]) == ("embedding", None)
    assert first["row"] == account.calls[0] and first["row"] is not account.calls[0]
    with store.catalog_conn() as conn:
        assert "private" not in str([dict(row) for row in conn.all(sa.select(model_calls))])
    assert "private" not in str(account.summary())


def test_missing_and_total_only_usage_and_independent_run_allowance():
    msg = Message.from_text("assistant", "abc")
    model = MeasuredChat([ChatResponse(msg), ChatResponse(msg, Usage(unattributed_tokens=4)), ChatResponse(msg, Usage(100, 10))])
    request = ChatRequest((Message.from_text("user", "Hello"),))
    with ai.use(ai.Services(chat=model)):
        account = accounting.TokenAccountant("planner", limits=RunBudget(input_ceiling=20, max_run_tokens=60))
        assert account.estimate(ChatRequest((Message("assistant", provider_data={"state": "private"}),))).opaque_tokens == 1024
        account.complete(request)
        assert account.calls[-1]["usage_source"] == "estimated" and account.calls[-1]["input_tokens"] is None
        account.complete(request)
        assert account.calls[-1]["input_tokens"] is None and account.calls[-1]["execution_tokens"] == 4
        with pytest.raises(BudgetStop, match="token limit"):
            account.complete(request)
        assert account.calls[-1]["cost_micro_usd"] is None
        assert model.requests[0].max_output_tokens == 50
        assert len(usage_ledger.recent(model.model_id, "chat", "tokenizer")[0]) == 1


def test_concurrent_calls_reserve_once_and_release_unused_output_allowance():
    started, release = Event(), Event()
    def respond(request):
        started.set()
        assert release.wait(timeout=10)
        return ChatResponse(Message.from_text("assistant", "ok"), Usage(4, 2))
    model = MeasuredChat(respond)
    request = ChatRequest((Message.from_text("user", "x"),))
    with ai.use(ai.Services(chat=model)), ThreadPoolExecutor(1) as pool:
        account = accounting.TokenAccountant("studio", limits=RunBudget(max_run_tokens=40))
        future = pool.submit(account.complete, request)
        try:
            assert started.wait(timeout=10)
            with pytest.raises(BudgetStop, match="token limit"):
                account.complete(request)
        finally:
            release.set()
        future.result(timeout=10)
        account.complete(request)
        assert account.model_calls == 2 and account.execution_tokens == 12 and account.pending_tokens == 0


def test_plaintext_anchors_do_not_train_opaque_retention():
    model = MeasuredChat(lambda _: ChatResponse(Message.from_text("assistant", "ok"), Usage(30, 8)))
    request = ChatRequest((Message.from_text("user", "x" * 17),))
    with ai.use(ai.Services(chat=model)):
        account = accounting.TokenAccountant("assistant")
        first = account.complete(request)
        account.complete(ChatRequest((*request.messages, first.message, Message.from_text("user", "again"))))
        assert account.calls[-1]["anchored"] and account.calls[-1]["retention_sample"] is None


def test_total_consumption_can_exceed_one_context_window():
    model = MeasuredChat(lambda _: ChatResponse(Message.from_text("assistant", "ok"), Usage(12, 5)))
    with ai.use(ai.Services(chat=model)):
        account = accounting.TokenAccountant("planner", limits=RunBudget(input_ceiling=20))
        for _ in range(3):
            account.complete(ChatRequest((Message.from_text("user", "small"),)))
        assert account.execution_tokens == 51 and len(account.calls) == 3


def test_fractional_microdollars_accumulate_toward_the_run_cap():
    class PricedEmbedder(FakeEmbedder):
        profile = ModelProfile(prices=TokenPrices(input=.2, output=0), safety_margin=0)
    services = ai.Services(embedder=PricedEmbedder(lambda _: [1]), budget=RunBudget(max_cost_micro_usd=1))
    with ai.use(services), accounting.run("retrieval") as account:
        for _ in range(5):
            services.embedder.embed(["x"])
        assert len(account.calls) == 5 and all(call["cost_micro_usd"] == 0 for call in account.calls)
        with pytest.raises(BudgetStop, match="cost limit"):
            services.embedder.embed(["x"])


def test_metered_embeddings_use_parent_run_for_sync_and_async_batches():
    fake = FakeEmbedder(lambda _: [1., 0.], max_batch_size=2)
    with ai.use(ai.Services(embedder=fake)) as services, accounting.run("assistant", author="owner", domain="domain") as acc:
        result = services.embedder.embed(["a", "b", "c"])
        asyncio.run(services.embedder.aembed(["x"], purpose="query"))
        assert result.usage.input_tokens == 3 and acc.execution_tokens == 4 and acc.model_calls == 0
        assert len(acc.calls) == 3 and {c["run_id"] for c in acc.calls} == {acc.run_id}
    usage = usage_ledger.summary("author", domain="domain")
    group, = usage["groups"]
    assert group["name"] == "owner" and group["calls"] == 3 and group["unpriced_calls"] == 3


def test_profile_file_cost_cap_and_cost_at_time_of_call(tmp_path):
    path = tmp_path / "models.json"
    name = "openai:an-alias"
    env = {"IHUB_CHAT_MODEL": name, "IHUB_MODEL_PROFILES_FILE": str(path), "ASSISTANT_MAX_RUN_COST_USD": ".0002"}
    path.write_text(json.dumps({name: {"family": "anthropic", "context_window": 20000, "max_output_tokens": 5000}}))
    with pytest.raises(ValueError, match="requires configured prices"):
        Settings.from_env(env)
    data = json.loads(path.read_text())
    data[name]["prices"] = {"input": 2, "output": 5, "cached_input": 1, "cache_write": 3}
    path.write_text(json.dumps(data))
    settings = Settings.from_env(env)
    profile = settings.profiles[name]
    assert isinstance(profile, ModelProfile) and profile.safety_margin == .30
    assert settings.budget.capacity(profile, tools=True) == 12952
    model = MeasuredChat([ChatResponse(Message.from_text("assistant", "done"), Usage(50, 15, 5, 2))],
                         model_id=name, profile=profile)
    with ai.use(ai.Services(chat=model, budget=settings.budget)):
        account = accounting.TokenAccountant("planner")
        request = ChatRequest((Message.from_text("user", "query"),))
        account.complete(request)
        assert model.requests[0].max_output_tokens == 33
        assert account.spent == 172
        with pytest.raises(BudgetStop, match="cost limit"):
            account.complete(request)
