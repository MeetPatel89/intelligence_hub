"""Planning filters on any field: explicit dates offline, and the model planner's context and repair."""
import json
import re

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message, TextPart
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, store
from ihub_semantic.planner import plan_question, plan_rule_based
from ihub_semantic.runtime import ask, execute_query
from ihub_semantic.semantic_query import RowsQuery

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
    # The refused reply goes back as the message the model returned, so what the provider attached to it is replayed.
    assert fake.requests[1].messages[2] is wrong.message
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


def test_a_repaired_plan_replays_what_the_provider_attached_to_the_refused_one():
    wrong = ChatResponse(Message("assistant", (TextPart(json.dumps({"type": "rows", "dataset": "licenses", "limit": 0})),),
                                 provider_data={"output": [{"type": "reasoning", "encrypted_content": "kept"}]}))
    fake = FakeChatModel([wrong, reply({"type": "rows", "dataset": "licenses", "limit": 5})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("five licenses", store.published_model(), DOMAIN, prefer_llm=True)
    assert planned["query"].limit == 5
    assert fake.requests[1].messages[2].provider_data == {"output": [{"type": "reasoning", "encrypted_content": "kept"}]}


def test_the_plans_a_model_writes_across_a_relationship_are_accepted_as_written():
    model = store.published_model()
    licenses = execute_query(RowsQuery(dataset="licenses", columns=["license_id", "holder_key"], limit=50_000), model)["rows"]
    home = dict(execute_query(RowsQuery(dataset="producers", columns=["holder_key", "home_state"], limit=50_000), model)["rows"])
    # A plan as a model wrote one for "Get active agent counts": the filter of a related step written as
    # dataset.field, the way the planner's context names a value's field, and the value by its label.
    counted = {"type": "rows", "dataset": "licenses", "filters": [], "count": {}, "related": [
        {"relationship": "licenses_held_by", "exists": True,
         "where": [{"field": "producers.home_state", "op": "in", "values": ["Ohio"]}]}]}
    fake = FakeChatModel([reply(counted)])
    with ai.use(ai.Services(chat=fake)):
        answer = ask("How many licenses do producers based in Ohio hold?", model, DOMAIN, prefer_llm=True)
    assert answer["planner"] == "llm" and len(fake.requests) == 1 and answer.get("error") is None
    assert answer["query"]["related"][0]["where"][0] == {"field": "home_state", "op": "in", "values": ["OH"],
                                                         "resolved_from": '"Ohio" → Ohio (OH)'}
    assert answer["rows"] == [[sum(1 for _, holder in licenses if home.get(holder) == "OH")]] and answer["rows"][0][0] > 0
    assert "producers.home_state in ['OH']" in fake.requests[0].messages[-1].text  # what the model was shown
    # "Get counts of agent profiles by status": a count grouped by relationship.field.
    grouped = {"type": "rows", "dataset": "licenses", "count": {"group_by": ["licenses_held_by.home_state"]}}
    fake = FakeChatModel([reply(grouped)])
    with ai.use(ai.Services(chat=fake)):
        answer = ask("Licenses by the home state of the producer", model, DOMAIN, prefer_llm=True)
    assert answer["planner"] == "llm" and len(fake.requests) == 1 and answer.get("error") is None
    assert [c["key"] for c in answer["columns"]] == ["home_state", "count"]
    assert sum(row[1] for row in answer["rows"]) == len(licenses) and answer["notes"] == ["Planned by LLM; validated by the compiler."]
    # The same two queries as a caller sends them.
    for query, rows in ((counted, 1), (grouped, len(answer["rows"]))):
        typed = TestClient(app).post("/api/ask", json={"domain": DOMAIN, "query": query}).json()
        assert typed.get("error") is None and typed["row_count"] == rows
    assert typed["query"]["count"] == {"group_by": ["licenses_held_by.home_state"]}
    # The prompt says what a name may be.
    system = fake.requests[0].messages[0].text
    assert '"values": [str|number|bool]' in system and "one relationship away, written relationship.field" in system
    assert "to count or measure rows by a condition on a related dataset, use `related`" in system


def test_the_prompt_says_what_a_group_may_cross_and_a_refusal_is_sent_back_once():
    # What the compiler refuses is told before the model plans: which relationships a group may cross, and that
    # the relationship is named, which says which one when two reach a dataset.
    model = store.published_model().copy()
    model.put("relationship", "licenses_written_by", {**model.relationship("licenses_held_by"),
                                                      "name": "licenses_written_by", "label": "License written by producer"})
    question = "Licenses by the home state of the producer who wrote them"
    named = {"type": "rows", "dataset": "licenses", "count": {"group_by": ["licenses_written_by.home_state"]}}
    fake = FakeChatModel([reply(named)])
    with ai.use(ai.Services(chat=fake)):
        answer = ask(question, model, DOMAIN, prefer_llm=True)
    assert len(fake.requests) == 1 and answer.get("error") is None
    system, shown = fake.requests[0].messages[0].text, fake.requests[0].messages[-1].text
    assert ("when each row of the dataset queried has one row there (it is the first dataset of a many_to_one "
            "relationship, or either of a one_to_one); across any other relationship use related.") in system
    assert "relationship.field or dataset.field" not in system
    for name in ("licenses_held_by", "licenses_written_by"):  # both listed, each with what it joins and how
        assert re.search(rf"RELATIONSHIP {name} \(.*\): licenses\.holder_key = producers\.holder_key \(many_to_one\)", shown)
    # A model that names the dataset all the same is told which relationships it could mean, and answers once more.
    vague = {**named, "count": {"group_by": ["producers.home_state"]}}
    fake = FakeChatModel([reply(vague), reply(named)])
    with ai.use(ai.Services(chat=fake)):
        answer = ask(question, model, DOMAIN, prefer_llm=True)
    assert len(fake.requests) == 2 and answer.get("error") is None
    assert ("2 relationships reach producers from Licenses. Name the one meant: licenses_held_by.home_state or "
            "licenses_written_by.home_state") in fake.requests[1].messages[-1].text
    assert answer["query"]["count"] == {"group_by": ["licenses_written_by.home_state"]}


def test_a_value_grouped_by_across_a_relationship_is_not_reported_as_left_out():
    model = store.published_model()
    question = "Contracts by the home state of their producer, Ohio among them"
    by_home = {"type": "rows", "dataset": "contracts", "count": {"group_by": ["contracts_held_by.home_state"]}}
    with ai.use(ai.Services(chat=FakeChatModel([reply(by_home)]))):
        planned = plan_question(question, model, DOMAIN, prefer_llm=True)
    assert planned["notes"] == ["Planned by LLM; validated by the compiler."]
    # A plan that neither filters nor groups on it is still told.
    with ai.use(ai.Services(chat=FakeChatModel([reply({"type": "rows", "dataset": "contracts", "count": {}})]))):
        planned = plan_question(question, model, DOMAIN, prefer_llm=True)
    assert planned["notes"][1] == 'The question says "Ohio", which is Ohio in Home state; this answer does not filter on it.'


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


# ---------------------------------------------------------------- values in a model's plan

def planned_with(question, *filters, **plan):
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "filters": list(filters), **plan})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question(question, store.published_model(), DOMAIN, prefer_llm=True)
    assert planned["planner"] == "llm" and len(fake.requests) == 1
    return planned


def test_a_label_or_synonym_written_as_a_filter_value_becomes_its_stored_codes():
    # Sent to the source as written, each of these matched no row and the answer was empty without a reason.
    for op, written in (("in", "Terminated"), ("in", "termed"), ("in", "TERMINATED"), ("eq", "Terminated"), ("in", "t")):
        planned = planned_with("termed licenses", {"field": "status", "op": op, "values": [written]})
        flt = planned["query"].filters[0]
        assert (flt.op, flt.values) == (op, ["T"]), written
        assert flt.resolved_from == f'"{written}" → Terminated (T)' and len(planned["notes"]) == 1
    # A stored code is left as the model wrote it.
    planned = planned_with("termed licenses", {"field": "status", "op": "in", "values": ["T"]})
    assert planned["query"].filters[0].values == ["T"] and planned["query"].filters[0].resolved_from is None
    answer = ask("termed licenses", store.published_model(), DOMAIN)  # what the rules answer
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "filters": [
        {"field": "status", "op": "ne", "values": ["Terminated"]}]})])
    with ai.use(ai.Services(chat=fake)):
        others = ask("licenses that are not termed", store.published_model(), DOMAIN, prefer_llm=True)
    assert others["query"]["filters"][0]["values"] == ["T"] and 0 < answer["row_count"] and 0 < others["row_count"]
    assert any('Status is not Terminated (T) ("Terminated" → Terminated (T))' in s["text"] for s in others["steps"])


def test_a_value_the_plan_names_across_a_relationship_is_resolved_too():
    fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "related": [
        {"relationship": "covers_product_line", "where": [{"field": "product_line", "op": "eq", "values": ["a&h"]}]}]})])
    with ai.use(ai.Services(chat=fake)):
        planned = plan_question("licenses with accident and health", store.published_model(), DOMAIN, prefer_llm=True)
    assert planned["query"].related[0].where[0].values == ["AH"] and len(planned["notes"]) == 1


def test_a_value_that_is_not_listed_is_used_as_written_and_said():
    planned = planned_with("revoked licenses", {"field": "status", "op": "in", "values": ["Revoked", "A"]})
    assert planned["query"].filters[0].values == ["Revoked", "A"]
    assert planned["notes"][1:] == ['"Revoked" is not a listed value of Status; it was used as written.']
    # A field without a mapping is not checked.
    free = planned_with("license L-1", {"field": "license_number", "op": "eq", "values": ["L-1"]})
    assert free["query"].filters[0].values == ["L-1"] and len(free["notes"]) == 1


def test_a_value_the_question_names_that_the_plan_does_not_filter_on_is_said():
    missing = planned_with("termed licenses in Ohio", {"field": "state", "op": "in", "values": ["OH"]})
    assert missing["notes"][1:] == [
        'The question says "termed", which is Terminated in Status; this answer does not filter on it.']
    wrong = planned_with("termed licenses", {"field": "status", "op": "in", "values": ["A"]})
    assert wrong["query"].filters[0].values == ["A"] and "does not filter on it" in wrong["notes"][1]
    # Grouping by the field uses the value; nothing is said.
    grouped = planned_with("how many termed and active licenses by status", count={"group_by": ["status"]})
    assert len(grouped["notes"]) == 1


def test_a_typed_query_is_held_to_stored_codes_as_well():
    answer = TestClient(app).post("/api/ask", json={"domain": DOMAIN, "query": {
        "type": "rows", "dataset": "licenses", "filters": [{"field": "status", "op": "eq", "values": ["termed"]},
                                                           {"field": "state", "op": "in", "values": ["Ohio", "ZZ"]}]}}).json()
    assert [f["values"] for f in answer["query"]["filters"]] == [["T"], ["OH", "ZZ"]]
    assert answer["notes"] == ['"ZZ" is not a listed value of License state; it was used as written.']


def test_an_empty_answer_says_which_text_the_model_compared_without_a_list_to_choose_from():
    def asked(*filters, **plan):
        fake = FakeChatModel([reply({"type": "rows", "dataset": "licenses", "filters": list(filters), **plan})])
        with ai.use(ai.Services(chat=fake)):
            return ask("licenses", store.published_model(), DOMAIN, prefer_llm=True)

    said = 'Nothing matched. Holder producer type lists no values in the catalog, so "People" was compared as written'
    empty = asked({"field": "holder_type", "op": "eq", "values": ["People"]})
    assert empty["row_count"] == 0 and empty["notes"][-1].startswith(said)
    counted = asked({"field": "holder_type", "op": "in", "values": ["People"]}, count={"group_by": []})
    assert counted["rows"] == [[0]] and counted["notes"][-1].startswith(said)
    # Rows were found, the field lists its values, or the value is a number or a key: nothing to say.
    for filters in ([{"field": "holder_type", "op": "eq", "values": ["Individual"]}],
                    [{"field": "status", "op": "eq", "values": ["Z"]}],
                    [{"field": "license_id", "op": "eq", "values": ["NOPE"]}],
                    [{"field": "license_number", "op": "eq", "values": ["000"]}]):
        assert not any(note.startswith("Nothing matched") for note in asked(*filters)["notes"]), filters


# ---------------------------------------------------------------- the answering evaluation

def test_the_answering_evaluation_passes_offline_without_touching_the_catalog():
    from ihub_semantic import evaluate_answers

    before = store.published_model().to_json()
    report = evaluate_answers.run_evaluation()
    assert report["passed"] and report["model"] == "rules", report
    ran = [case for case in report["cases"] if not case.get("skipped")]
    assert len(ran) == 7 and len(report["cases"]) == 10 and all(case["planner"] == "rules" for case in ran)
    # Asked as a full sentence, a question goes where its two-word form does: the words it is asked with
    # ("how many", "are there", "which", "have") are left out of the search.
    assert {"value-synonym-asked", "value-across-relationship-asked"} <= {case["id"] for case in ran}
    assert store.published_model().to_json() == before

    # A plan is scored on what it reads: the dataset, each filter's stored codes and which way it cuts.
    model = store.published_model()
    wanted = {"dataset": "licenses", "filters": [{"field": "status", "values": ["T"], "exclude": True}]}
    plan = {"type": "rows", "dataset": "licenses", "filters": [{"field": "status", "op": "not_in", "values": ["T"]}]}
    assert evaluate_answers.score(wanted, plan, model) == {"dataset": True, "codes_of_status": True}
    kept = {**plan, "filters": [{"field": "status", "op": "in", "values": ["T"]}]}
    assert evaluate_answers.score(wanted, kept, model) == {"dataset": True, "codes_of_status": False}
    across = {"dataset": "licenses", "filters": [{"field": "product_line", "values": ["AH"], "across": "covers_product_line"}]}
    related = {"type": "rows", "dataset": "licenses", "related": [{"relationship": "covers_product_line", "exists": True, "where": [
        {"field": "product_line", "op": "eq", "values": ["AH"]}]}]}
    assert evaluate_answers.score(across, related, model) == {"dataset": True, "codes_of_product_line": True}
    assert evaluate_answers.score({"metric": "active_licenses", "dataset": "licenses"},
                                  {"type": "metric", "metrics": [{"metric": "active_licenses"}]}, model) == {
        "dataset": True, "metric": True}
    # A label where a code belongs is an invented code; a value on a field that lists none is not judged.
    assert evaluate_answers.invents_no_code(plan, model) and evaluate_answers.invents_no_code(related, model)
    assert not evaluate_answers.invents_no_code({**plan, "filters": [{"field": "status", "op": "in", "values": ["Terminated"]}]}, model)
    assert evaluate_answers.invents_no_code({**plan, "filters": [{"field": "holder_type", "op": "eq", "values": ["Anything"]}]}, model)
