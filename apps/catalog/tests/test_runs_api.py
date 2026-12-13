"""Developers and reviewers read the recorded runs; nobody else does."""
import asyncio
import json

from fastapi.testclient import TestClient
import pytest

from catalog_api import runs
from catalog_api.app import app
from ihub_core import ChatResponse, Message, ToolCall, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, run_store, store

DOMAIN = "producer_licensing"
REVIEWER = {"X-User": "r.kim", "X-Role": "reviewer"}
WRITE = ToolCall("write", "propose_change", json.dumps({
    "kind": "dataset", "element_id": "licenses",
    "edits": [{"op": "set", "path": "row_meaning", "value": "One producer license line"}],
    "evidence": ["Definition supplied by owner."], "needs_confirmation_by": "business_owner"}))


def ask(http, question, user="j.doe", role="developer", **body):
    return http.post("/api/ask", json={"domain": DOMAIN, "question": question, **body},
                     headers={"X-User": user, "X-Role": role}).json()


def test_runs_are_listed_filtered_and_totalled_for_observers():
    http = TestClient(app)
    first = ask(http, "How many licenses", session="verify-1")
    ask(http, "How many producers", user="m.chen", role="viewer", session="verify-2")
    refused = ask(http, "How many licenses", parameters={"year": 2025}, session="verify-1")
    listed = http.get("/api/runs", headers=REVIEWER).json()
    assert listed["total"] == 3 and listed["authors"] == ["j.doe", "m.chen"]
    assert [r["id"] for r in listed["runs"]][::-1][0] == first["run_id"] and "meta" not in listed["runs"][0]
    assert listed["stats"] == {**listed["stats"], "runs": 3, "failed": 0, "tokens": 0}
    assert listed["stats"]["median_ms"] is not None

    def total(**params):
        return http.get("/api/runs", params=params).json()["total"]
    assert (total(author="m.chen"), total(q="producers"), total(session="verify-1")) == (1, 1, 2)
    assert (total(status="unanswered"), total(status="failed"), total(agent="assistant"), total(period="1h")) == (1, 0, 0, 3)
    assert [r["id"] for r in http.get("/api/runs", params={"status": "unanswered"}).json()["runs"]] == [refused["run_id"]]
    assert len(http.get("/api/runs", params={"limit": 2, "offset": 2}).json()["runs"]) == 1
    for params in ({"status": "nope"}, {"period": "year"}, {"limit": 0}, {"limit": 500}, {"agent": "indexing"}):
        assert http.get("/api/runs", params=params).status_code == 422


def test_a_run_opens_with_its_document_content_conversation_and_feedback():
    http = TestClient(app)
    answer = ask(http, "How many licenses", session="verify-1")
    later = ask(http, "How many producers", session="verify-1")
    report = http.post("/api/corrections", json={"question": "How many licenses", "trace": answer, "category": "wrong_filter",
                                                 "observed": "Counts ended licenses", "expected": "Active only"},
                       headers={"X-User": "m.chen", "X-Role": "viewer"}).json()
    run = http.get(f"/api/runs/{answer['run_id']}", headers=REVIEWER).json()
    assert (run["id"], run["agent"], run["status"], run["title"]) == (answer["run_id"], "answering", "ok", "How many licenses")
    assert run["content"][run["meta"]["output"]["sql"]["$text"]] == answer["sql"]
    assert run["content"][run["meta"]["output"]["rows"]["$json"]] == answer["rows"]
    assert [s["id"] for s in run["session"]] == [answer["run_id"], later["run_id"]]
    assert run["feedback"] == {"proposals": [], "questions": [], "corrections": [{
        "id": report["id"], "reported_by": "m.chen", "category": "wrong_filter", "observed": "Counts ended licenses",
        "expected": "Active only", "status": "new", "created_at": report["created_at"]}]}
    assert http.get(f"/api/runs/{later['run_id']}").json()["feedback"]["corrections"] == []
    assert http.get("/api/runs/RUN-NOPE").status_code == 404


def test_an_assistant_run_shows_what_became_of_its_proposals():
    http = TestClient(app)
    fake = FakeChatModel([ChatResponse(Message("assistant", tool_calls=(WRITE,)), Usage(20, 8)),
                          ChatResponse(Message.from_text("assistant", "Drafted."), Usage(30, 4))])
    with ai.use(ai.Services(chat=fake)):
        out = http.post("/api/assistant", json={"messages": [{"role": "user", "content": "Draft the supplied row meaning."}],
                                                "selection": {"domain": DOMAIN}, "session": "panel-1"}).json()
    proposal, = out["proposals"]
    run = http.get(f"/api/runs/{out['run_id']}").json()
    assert (run["agent"], run["session_id"], run["tool_calls"], run["change_set_id"]) == ("assistant", "panel-1", 1, proposal["change_set_id"])
    shown, = run["feedback"]["proposals"]
    assert (shown["id"], shown["status"], shown["element_id"]) == (proposal["id"], "pending", "licenses")
    store.decide_proposal(proposal["id"], "reject", "r.kim", "reviewer")
    assert http.get(f"/api/runs/{out['run_id']}").json()["feedback"]["proposals"][0]["status"] == "rejected"
    # A run whose record was never completed still opens.
    run_store.start({"id": "RUN-OPEN", "agent": "assistant", "status": "running", "started_at": run_store.timestamp(),
                     "content_state": "captured"})
    assert http.get("/api/runs/RUN-OPEN").json()["feedback"] == {"corrections": [], "proposals": [], "questions": []}


@pytest.mark.parametrize("role", ["business_owner", "viewer"])
def test_other_roles_cannot_read_runs(role):
    http = TestClient(app)
    answer = ask(http, "How many licenses", user="p.owner", role=role)
    for path in ("/api/runs", f"/api/runs/{answer['run_id']}"):
        refused = http.get(path, headers={"X-User": "p.owner", "X-Role": role})
        assert refused.status_code == 403 and "developers and reviewers" in refused.json()["detail"]


def test_startup_marks_interrupted_runs_and_prunes_only_when_retention_is_set():
    http = TestClient(app)
    old = ask(http, "How many licenses")["run_id"]
    with run_store._conn() as conn:
        conn.execute(run_store.runs.update().where(run_store.runs.c.id == old).values(started_at="2020-01-01T00:00:00.000Z"))
    run_store.start({"id": "RUN-OPEN", "agent": "assistant", "status": "running", "started_at": run_store.timestamp(),
                     "content_state": "captured"})

    async def serve(days):
        async with runs.housekeeping(days):
            await asyncio.sleep(.2)
    asyncio.run(serve(None))
    assert run_store.get("RUN-OPEN")["status"] == "interrupted" and run_store.get(old)["content_state"] == "captured"
    asyncio.run(serve(30))
    assert (run_store.get(old)["content_state"], run_store.get(old)["content"]) == ("pruned", None)


def test_the_server_marks_the_runs_it_was_stopped_under_when_it_starts():
    run_store.start({"id": "RUN-OPEN", "agent": "answering", "status": "running", "started_at": run_store.timestamp(),
                     "content_state": "captured"})
    with TestClient(app) as http:
        assert http.get("/api/runs/RUN-OPEN").json()["status"] == "interrupted"
        assert http.get("/api/runs", params={"status": "failed"}).json()["stats"]["failed"] == 1
