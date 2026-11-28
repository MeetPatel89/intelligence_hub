"""Verify feature attribution, preflight and numeric-only diagnostics at the catalog boundary."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import accounting, ai, planner, store, usage_ledger
from ihub_semantic.budgets import RunBudget
from ihub_semantic.studio.inference import infer

USER = {"name": "test.owner", "role": "developer"}
SELECTION = {"domain": "producer_licensing"}


def test_planner_and_studio_preflight_and_usage_api():
    model = FakeChatModel([ChatResponse(Message.from_text("assistant", '{"observations":[]}'), Usage(123, 7))])
    args = ({"questions": ["Which records?"], "sql": "SELECT 1"}, SimpleNamespace(errors=[], scopes=[], ast=[], tables=[]),
            [], {"infer": True, "scope": "reporting", "documentation": ""}, [], [], {})
    with ai.use(ai.Services(chat=model, budget=RunBudget(input_ceiling=10))):
        assert infer(*args)["status"] == "context_limit"
        result = planner.plan_question("How many licenses?", store.published_model(), SELECTION["domain"], prefer_llm=True)
        assert "rule-based planner" in result["notes"][0] and not model.requests
    with ai.use(ai.Services(chat=model)):
        with accounting.run("studio", author=USER["name"], domain=SELECTION["domain"]):
            observed = infer(*args)
        assert observed["status"] == "inferred" and observed["usage_run_id"]
        client = TestClient(app)
        assert client.get("/api/status").json()["token_counting"]["chat"] == {"model": model.model_id, "method": "heuristic"}
        for key, expected in [("feature", "studio"), ("author", USER["name"]), ("model", model.model_id)]:
            result = client.get("/api/usage", params={"group_by": key, **SELECTION}).json()
            row, = result["groups"]
            assert row["name"] == expected and row["execution_tokens"] == 130 and row["unpriced_calls"] == 1
            assert result["calibration"][0]["samples"] == 1 and result["calibration"][0]["median_error_pct"] is not None
        assert len(client.get("/api/usage?group_by=day").json()["groups"]) == 1
        assert client.get("/api/usage?group_by=bogus").status_code == 422
        assert client.get("/api/usage", headers={"X-Role": "viewer"}).status_code == 403
        assert not usage_ledger.summary(domain="some_other_domain")["groups"]
