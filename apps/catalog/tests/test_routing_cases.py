"""Where a question goes, end to end through /api/ask: a verified query, a suggestion, or a dataset.

One approved verified query is published with its release receipt; each case asks a question and checks
the routing decision, the target and, through the developer trace, what retrieval considered.
"""
from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from ihub_core.testing import FakeEmbedder
from ihub_vectorstore import InMemoryVectorStore
from ihub_semantic import ai, config, store
from ihub_semantic.db import catalog_conn
from ihub_semantic.models import normalize
from ihub_semantic.sources import active_source
from ihub_semantic.storage.tables import studio_releases
from ihub_semantic.studio.provenance import schema_signature, signature

http = TestClient(app)
DEVELOPER = {"X-User": "j.doe", "X-Role": "developer"}
DOMAIN = "producer_licensing"
ACTIVE = normalize("verified_query", {
    "name": "active_license_count", "domain": DOMAIN, "connection": config.CONNECTION, "dialect": "sqlite",
    "label": "Active license count", "question": "How many active licenses are there?",
    "questions": ["Count the licenses that are active"], "status": "verified", "scope": "All states",
    "sql": "SELECT COUNT(*) AS total FROM PRODUCER_LICENSES WHERE LIC_STATUS = 'A'",
    "ai_context": {"synonyms": ["in-force licenses"], "instructions": "Use for headline license totals."}})


@pytest.fixture()
def approved():
    cs = store.create_change_set("Approved count", "steward")["id"]
    store.add_proposal(cs, "verified_query", ACTIVE["name"], after=ACTIVE, author="steward")
    for p in store.list_proposals(cs):
        store.decide_proposal(p["id"], "accept", "steward", "reviewer")
    version = store.publish_change_set(cs, "steward", waiver="test")
    model = store.published_model()
    meta = active_source().metadata({"PRODUCER_LICENSES"})
    with catalog_conn() as c:
        c.execute(studio_releases.insert().values(
            version=version, query_id=ACTIVE["name"], signature=signature(model, ACTIVE),
            schema_hash=schema_signature(meta), session_id="S-test"))
    return model


def ask(question, **extra):
    r = http.post("/api/ask", json={"domain": DOMAIN, "question": question, "trace": True, **extra}, headers=DEVELOPER)
    assert r.status_code == 200, r.text
    return r.json()


CASES = [
    # (case, question, decision, target)
    ("exact wording", "How many active licenses are there?", "verified_query", "verified_query:active_license_count"),
    ("other approved wording", "Count the licenses that are active", "verified_query", "verified_query:active_license_count"),
    ("near miss", "How many licenses are active in Ohio?", "suggestions", "verified_query:active_license_count"),
    ("dataset by rank", "Which product lines does license L-100231 cover?", "dataset", "dataset:license_product_lines"),
    ("named dataset", "How many producers by home state", "dataset", "dataset:producers"),
    ("date range", "licenses with a termination date between 1st September 2025 and 31st December 2025",
     "dataset", "dataset:licenses"),
]


@pytest.mark.parametrize("case,question,decision,target", CASES, ids=[c[0] for c in CASES])
def test_routing_cases(approved, case, question, decision, target):
    answer = ask(question)
    routing = answer["routing"]
    assert routing["decision"] == decision, (case, routing)
    if decision == "suggestions":
        assert [s["ref"] for s in answer["suggestions"]][:1] == [target]
        assert answer["trace"]["retrieval"][0]["purpose"] == "verified queries"
    else:
        assert routing["chosen"] == target, (case, routing)
    if decision == "dataset":
        purposes = [r["purpose"] for r in answer["trace"]["retrieval"]]
        assert purposes[-1] == "datasets" and answer["trace"]["planner"]["used"] == "rules"
    if case == "date range":
        assert answer["query"]["filters"][0]["values"] == ["2025-09-01", "2025-12-31"]


def test_ai_context_lets_meaning_find_a_verified_query(approved):
    # A toy embedder: texts that mention in-force licenses point one way, everything else another.
    embedder = FakeEmbedder(lambda text: (1.0, 0.0) if "in-force" in text.lower() else (0.0, 1.0))
    with ai.use(ai.Services(embedder=embedder, store=InMemoryVectorStore())):
        answer = ask("Show the in-force licenses total")
    assert answer["routing"]["decision"] == "suggestions"
    [suggestion] = answer["suggestions"]
    assert suggestion["name"] == "active_license_count" and suggestion["why"] == "Close in meaning"
    assert answer["trace"]["retrieval"][0]["mode"] == "hybrid"


def test_a_question_nothing_in_the_catalog_matches_is_declined_with_what_can_be_asked(approved):
    for question in ("xyzzy plugh", "Tell me a joke", "What is the weather in Paris tomorrow?"):
        answer = ask(question, planner="rules")
        assert answer["error"] == ("Nothing in the question matches the Producer Licensing catalog. "
                                   "The Producer Licensing catalog holds License product lines, Licenses and Producers.")
        assert answer["unanswerable"] is True and "rows" not in answer and "sql" not in answer
        assert answer["examples"] == store.published_model().get("domain", DOMAIN)["ai_context"]["examples"]
    run = http.get("/api/runs/" + answer["run_id"], headers=DEVELOPER).json()
    assert run["status"] == "unanswered" and run["meta"]["output"]["unanswerable"] is True
    planned = next(step for step in run["meta"]["steps"] if step["name"] == "Plan")
    assert (planned["detail"]["planner"], planned["detail"]["declined"], planned["status"]) == ("rules", True, "error")
    assert "Declined" in [step["name"] for step in run["meta"]["steps"]]


def test_a_question_with_only_an_identifier_or_only_a_dataset_name_is_still_answered(approved):
    # No catalog text matches a bare identifier, but it becomes a condition on the identifier dataset.
    bare = ask("Z1234567", planner="rules")
    assert bare["routing"]["fallback"] and bare["routing"]["chosen"] == "dataset:licenses"
    assert bare["notes"][0].startswith("No catalog text matched the question") and bare["query"]["filters"]
    listed = ask("show licenses", planner="rules")
    assert listed.get("error") is None and listed["routing"]["chosen"] == "dataset:licenses" and listed["row_count"] > 1


def test_declining_suggestions_answers_from_datasets(approved):
    answer = ask("How many licenses are active in Ohio?", route="catalog")
    assert answer["routing"]["decision"] == "dataset" and answer["planner"] == "rules"
    chosen = ask("How many licenses are active in Ohio?", verified_query="active_license_count")
    assert chosen["planner"] == "published_recipe" and chosen["approved"] is True
