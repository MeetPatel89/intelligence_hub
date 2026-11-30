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
        c.execute("INSERT INTO studio_releases VALUES(?,?,?,?,?)",
                  (version, ACTIVE["name"], signature(model, ACTIVE), schema_signature(meta), "S-test"))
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


def test_nothing_matched_falls_back_to_the_identifier_dataset_with_a_note(approved):
    answer = ask("xyzzy plugh", planner="rules")
    assert answer["routing"]["fallback"] and answer["routing"]["chosen"] == "dataset:licenses"
    assert answer["notes"][0].startswith("No catalog text matched the question")


def test_declining_suggestions_answers_from_datasets(approved):
    answer = ask("How many licenses are active in Ohio?", route="catalog")
    assert answer["routing"]["decision"] == "dataset" and answer["planner"] == "rules"
    chosen = ask("How many licenses are active in Ohio?", verified_query="active_license_count")
    assert chosen["planner"] == "published_recipe" and chosen["approved"] is True
