"""Planning filters on any field: explicit dates offline, and the model planner's context and repair."""
import json

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, store
from ihub_semantic.planner import plan_question, plan_rule_based
from ihub_semantic.runtime import ask

DOMAIN = "producer_licensing"
DATE_QUESTION = "licenses with a termination date between 1st September 2025 and 31st December 2025"


def reply(body):
    return ChatResponse(Message.from_text("assistant", json.dumps(body)))


def test_an_explicit_date_range_filters_the_named_date_field():
    answer = ask(DATE_QUESTION, store.published_model(), DOMAIN)
    assert answer["routing"]["chosen"] == "dataset:licenses"
    assert answer["query"]["filters"] == [{"field": "termination_date", "op": "between",
                                           "values": ["2025-09-01", "2025-12-31"],
                                           "resolved_from": '"between 1st September 2025 and 31st December 2025" → Termination date'}]
    i = [c["key"] for c in answer["columns"]].index("termination_date") if any(
        c["key"] == "termination_date" for c in answer["columns"]) else None
    if i is not None:
        assert all("2025-09-01" <= row[i] <= "2025-12-31" for row in answer["rows"])
    assert any("Termination date is between 2025-09-01 and 2025-12-31" in s["text"] for s in answer["steps"])
    year = plan_rule_based("Licenses with a termination date in 2025", store.published_model(), DOMAIN)
    assert year["query"].filters[0].values == ["2025-01-01", "2025-12-31"]


def test_conditions_the_rules_cannot_apply_are_reported():
    model = store.published_model().copy()
    model.dataset("licenses")["fields"].append({"name": "issue_date", "label": "Issue date", "datatype": "Date",
                                                "expression": {"sql": "TERMINATION_DATE"}})
    several = plan_rule_based("licenses between 2025-01-01 and 2025-02-01", model, DOMAIN)
    assert not several["query"].filters and "several date fields (Termination date, Issue date)" in several["notes"][0]
    named = plan_rule_based("licenses with an issue date after 2025-01-01", model, DOMAIN)
    assert [(f.field, f.op, f.values) for f in named["query"].filters] == [("issue_date", "gt", ["2025-01-01"])]
    vague = plan_rule_based("licenses terminated last month with more than 3 lines", store.published_model(), DOMAIN)
    assert any('"last month" was not applied' in n for n in vague["notes"])
    assert any('"more than 3" was not applied' in n for n in vague["notes"])


def test_the_model_planner_sees_ranked_fields_with_types_and_today():
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "filters": [
        {"field": "termination_date", "op": "between", "values": ["2025-09-01", "2025-12-31"]}]})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question(DATE_QUESTION, store.published_model(), DOMAIN, prefer_llm=True)
    assert planned["planner"] == "llm" and planned["routing"]["chosen"] == "dataset:licenses"
    context = fake.requests[0].messages[-1].text
    assert "Today is " in context and "field termination_date (Termination date; Date, time)" in context
    assert context.index("DATASET licenses") < context.index("DATASET license_product_lines")
    assert planned["llm"]["datasets"][0] == "licenses" and len(planned["llm"]["attempts"]) == 1


def test_a_failed_plan_is_repaired_once_then_falls_back_to_rules():
    wrong = reply({"type": "rows", "dataset": "licenses", "filters": [
        {"field": "terminated_on", "op": "gte", "values": ["2025-09-01"]}]})
    right = reply({"type": "rows", "dataset": "licenses", "filters": [
        {"field": "termination_date", "op": "gte", "values": ["2025-09-01"]}]})
    fake = FakeChatModel([wrong, right])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("licenses terminated since 1 September 2025", store.published_model(), DOMAIN,
                                prefer_llm=True)
    assert planned["planner"] == "llm" and "terminated_on" in planned["notes"][1]
    assert "That plan failed" in fake.requests[1].messages[-1].text and len(fake.requests[1].messages) == 4
    assert [a["error"] is None for a in planned["llm"]["attempts"]] == [False, True]
    fake = FakeChatModel([wrong, wrong])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("licenses terminated since 1 September 2025", store.published_model(), DOMAIN,
                                prefer_llm=True)
    assert planned["planner"] == "rules" and "failed twice" in planned["notes"][0]
    assert len(planned["llm"]["attempts"]) == 2
    assert ("termination_date", "gte", ["2025-09-01"]) in [(f.field, f.op, f.values) for f in planned["query"].filters]


def test_a_plan_with_null_for_keys_it_does_not_use_is_accepted_at_once():
    # What a live model writes for a shape it was shown: every key, the unused ones as null.
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "columns": None, "distinct": None, "filters": [
        {"field": "state", "op": "eq", "values": ["PA"], "resolved_from": None}], "related": None, "include": None,
        "count": None, "order_by": [{"by": "license_id", "desc": None}], "limit": None})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("licenses in Pennsylvania", store.published_model(), DOMAIN, prefer_llm=True)
    query = planned["query"]
    assert planned["planner"] == "llm" and len(fake.requests) == 1 and len(planned["notes"]) == 1
    assert (query.limit, query.distinct, query.columns, query.count, query.order_by[0].desc) == (200, False, [], None, False)
    assert "limit is optional" in fake.requests[0].messages[0].text
    # The same reading for a typed query a caller sends.
    typed = TestClient(app).post("/api/ask", json={"domain": DOMAIN, "query": {
        "type": "rows", "dataset": "licenses", "count": {"group_by": None}, "columns": None, "limit": None}}).json()
    assert typed.get("error") is None and typed["row_count"] == 1
    # A required key sent as null is still refused.
    refused = TestClient(app).post("/api/ask", json={"domain": DOMAIN, "query": {"type": "rows", "dataset": None}}).json()
    assert "dataset" in refused["error"]


def test_a_plan_that_does_not_fit_the_schema_is_sent_back_with_the_fields_at_fault():
    wrong = reply({"type": "rows", "dataset": "licenses", "limit": 0, "order": "license_id"})
    right = reply({"type": "rows", "dataset": "licenses", "limit": 5})
    fake = FakeChatModel([wrong, right])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("five licenses", store.published_model(), DOMAIN, prefer_llm=True)
    repair = fake.requests[1].messages[-1].text
    reason = "limit: Input should be greater than or equal to 1; order: Extra inputs are not permitted"
    assert repair.startswith(f"That plan failed: {reason}. Return a corrected JSON object only")
    assert planned["query"].limit == 5 and planned["notes"][1].endswith(reason)
    assert planned["llm"]["attempts"][0]["error"] == reason
    # A reply that is not JSON, and one with no usable type, are named as plainly.
    for text, expected in (("no plan", "Expecting value"), ('{"type": "table"}', "does not match any of the expected tags")):
        fake = FakeChatModel([ChatResponse(Message.from_text("assistant", text)), right])
        with ai.use(ai.Services(chat=fake)):
            planned = plan_question("five licenses", store.published_model(), DOMAIN, prefer_llm=True)
        assert expected in planned["llm"]["attempts"][0]["error"] and "\n" not in planned["llm"]["attempts"][0]["error"]


def test_the_model_declining_is_final_and_is_not_made_up_for_by_the_rules():
    fake = FakeChatModel([reply({"type": "none", "reason": "The catalog holds licensing records, not weather"})])
    with ai.use(ai.Services(chat=fake)):
        answer = ask("How many licenses will it rain on in Ohio?", store.published_model(), DOMAIN, prefer_llm=True)
    # The rules planner would have counted Ohio licenses.
    assert answer["error"] == ("The catalog holds licensing records, not weather. "
                               "The Producer Licensing catalog holds License product lines, Licenses and Producers.")
    assert len(fake.requests) == 1 and answer["unanswerable"] and len(answer["examples"]) == 4
    assert '{"type": "none", "reason": str}' in fake.requests[0].messages[0].text
    # A decline that gives no reason still says what the catalog holds.
    with ai.use(ai.Services(chat=FakeChatModel([reply({"type": "none"})]))):
        answer = ask("How many licenses", store.published_model(), DOMAIN, prefer_llm=True)
    assert answer["error"].startswith("Nothing in the question matches the Producer Licensing catalog.")


def test_developers_and_reviewers_can_choose_the_rules_planner():
    http = TestClient(app)
    body = {"domain": DOMAIN, "question": "How many licenses"}
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "count": {}})] * 2)
    with ai.use(ai.Services(chat=fake)):
        assert http.post("/api/ask", json=body).json()["planner"] == "llm"  # auto, with a JSON chat model
        rules = http.post("/api/ask", json={**body, "planner": "rules"}, headers={"X-Role": "reviewer"}).json()
        assert rules["planner"] == "rules"
        owner = http.post("/api/ask", json={**body, "planner": "rules"}, headers={"X-Role": "business_owner"}).json()
        assert owner["planner"] == "llm" and len(fake.requests) == 2


def test_the_trace_shows_steps_retrieval_context_and_usage_to_developers_only():
    http = TestClient(app)
    body = {"domain": DOMAIN, "question": DATE_QUESTION, "trace": True}
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "filters": [
        {"field": "termination_date", "op": "between", "values": ["2025-09-01", "2025-12-31"]}]})])
    with ai.use(ai.Services(chat=fake)):
        answer = http.post("/api/ask", json=body, headers={"X-Role": "developer"}).json()
    trace = answer["trace"]
    names = [s["name"] for s in trace["spans"]]
    assert names[:2] == ["Match verified queries", "Rank datasets"] and "Model call" in names
    assert names[-2:] == ["Compile", "Run SQL"] and all(s["duration_ms"] is not None for s in trace["spans"])
    assert next(s for s in trace["spans"] if s["name"] == "Search")["depth"] == 1
    datasets = next(r for r in trace["retrieval"] if r["purpose"] == "datasets")
    assert datasets["candidates"][0] == {**datasets["candidates"][0], "ref": "dataset:licenses", "chosen": True}
    assert trace["planner"]["used"] == "llm" and "Today is" in trace["planner"]["llm"]["context"]
    assert trace["usage"]["model_calls"] == 1 and trace["usage"]["calls"][0]["operation"] == "chat"
    assert trace["duration_ms"] >= trace["spans"][-1]["duration_ms"]
    for role in ("business_owner", "viewer"):
        assert "trace" not in http.post("/api/ask", json={**body, "planner": "rules"}, headers={"X-Role": role}).json()
