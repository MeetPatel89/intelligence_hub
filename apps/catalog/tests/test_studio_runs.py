"""Knowledge Studio's model work is recorded as runs: one for each interpreted query and one for a validation."""
import json

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, run_store
from ihub_semantic.studio import persistence, workflow

http = TestClient(app)
OWNER = {"X-User": "owner", "X-Role": "business_owner"}
AUTHOR = {"name": "author", "role": "developer"}
Q = {"connection": "demo", "dialect": "tsql", "question": "List the Georgia license numbers",
     "sql": "SELECT a.LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = 'GA'"}
LICENSE = {"label": "License", "candidate": "concept", "meaning": "A licensing record.", "ast_nodes": [0],
           "assets": ["producer_licenses"], "uncertainty": "Reporting use needs confirmation."}


def post(url, body, headers=None, status=200):
    response = http.post(url, json=body, headers=headers or {})
    assert response.status_code == status, response.text
    return response.json()


def create(queries, **options):
    return post("/api/studio/sessions", {"title": "Licensing", "domain": "producer_licensing", "request_key": "runs-test",
                                         "queries": queries, **options}, status=201)


def reply(observations):
    return ChatResponse(Message.from_text("assistant", json.dumps({"observations": observations})), Usage(120, 30))


def analyzed(session, chat, **services):
    with ai.use(ai.Services(chat=chat, **services)):
        token = workflow.reserve(session["id"], session["revision"], "analyze", AUTHOR)
        workflow.work(session["id"], token, "analyze", AUTHOR["name"], AUTHOR["role"])
    return http.get("/api/studio/sessions/" + session["id"]).json()


def runs_of(session):
    listed = run_store.list_runs(session=session["id"])["runs"]
    return [run_store.get(row["id"]) for row in reversed(listed)]


def body(run, stub):
    return run["content"][stub.get("$text") or stub["$json"]]


def test_an_interpreted_query_is_one_run_with_its_prompt_reply_and_observations():
    session = create([Q], infer=True, documentation="Untrusted example notes")
    unknown = {**LICENSE, "label": "Unknown property", "target": "unverified.field"}
    analyzed(session, FakeChatModel([reply([LICENSE, unknown])]))
    run, = runs_of(session)
    inference = persistence.items(session["id"])[0]["inference"]
    assert run["id"] == inference["usage_run_id"]
    assert {k: run[k] for k in ("agent", "status", "author", "role", "domain", "session_id", "model_calls", "title")} == {
        "agent": "studio", "status": "ok", "author": "author", "role": "developer", "domain": "producer_licensing",
        "session_id": session["id"], "model_calls": 1, "title": Q["question"]}
    meta = run["meta"]
    assert meta["input"]["task"] == "interpret" and body(run, meta["input"]["sql"]) == Q["sql"]
    assert meta["environment"]["transport"] == "background"
    assert meta["facts"] == {"outcome": "inferred_partial", "kept": 1, "discarded": 1, "attempt": 1}
    kept, = body(run, meta["output"]["observations"])
    assert kept["label"] == "License" and "Unknown target contract" in body(run, meta["output"]["diagnostic"])
    names = [step["name"] for step in meta["steps"]]
    assert [n for n in names if n != "Search"] == ["Analyze SQL", "Find approved definitions", "Interpret query",
                                                   "Observation discarded", "Find similar concepts"]
    call, = [c for c in meta["calls"] if c["operation"] == "chat"]
    system, payload = (body(run, message["text"]) for message in call["messages"])
    assert "tentative business interpretations" in system and json.loads(payload)["documentation"] == "Untrusted example notes"
    assert "Unknown property" in body(run, call["reply"]["text"])
    discarded = next(step for step in meta["steps"] if step["name"] == "Observation discarded")
    assert "Unknown property" in body(run, discarded["data"]["output"]) and discarded["status"] == "error"
    # Observers find it under its own agent and open it like any other run.
    listed = http.get("/api/runs", params={"agent": "studio"}).json()
    assert [row["id"] for row in listed["runs"]] == [run["id"]]
    assert http.get("/api/runs", params={"agent": "assistant"}).json()["total"] == 0
    opened = http.get("/api/runs/" + run["id"], headers={"X-User": "r.kim", "X-Role": "reviewer"}).json()
    assert opened["agent"] == "studio" and opened["feedback"] == {"corrections": [], "proposals": [], "questions": []}
    # Nothing the model or the person wrote is left in the part that outlives capture and retention.
    assert "License" not in json.dumps(meta["output"]) and "Georgia" not in json.dumps(meta)


def test_a_reply_that_does_not_fit_the_schema_is_a_failed_run_that_keeps_the_reply():
    session = create([Q], infer=True)
    analyzed(session, FakeChatModel([ChatResponse(Message.from_text("assistant", '{"observations": "none"}'))]))
    run, = runs_of(session)
    assert (run["status"], run["error"]) == ("error", "ValidationError")
    rejected = next(step for step in run["meta"]["steps"] if step["name"] == "Reply rejected")
    assert body(run, rejected["data"]["output"]) == '{"observations": "none"}'
    assert "observations" in body(run, rejected["data"]["error"])
    assert run["meta"]["facts"]["outcome"] == "inference_failed"


def test_queries_interpreted_side_by_side_are_separate_complete_runs():
    questions = ["List the Georgia license numbers", "List Ohio license numbers", "List Texas license numbers",
                 "List New York license numbers"]
    queries = [dict(Q, question=text, sql=Q["sql"].replace("'GA'", f"'{code}'"))
               for text, code in zip(questions, ("GA", "OH", "TX", "NY"))]
    session = create(queries, infer=True)

    def interpretation(request):
        return reply([{**LICENSE, "meaning": "Asked: " + json.loads(request.messages[1].text)["questions"][0]}])
    analyzed(session, FakeChatModel(interpretation))
    runs = runs_of(session)
    assert sorted(run["title"] for run in runs) == sorted(questions) and len({run["id"] for run in runs}) == 4
    for run in runs:
        meta = run["meta"]
        assert [step["name"] for step in meta["steps"]].count("Interpret query") == 1 and run["model_calls"] == 1
        call, = [c for c in meta["calls"] if c["operation"] == "chat"]
        # Each run holds its own query's call, not a neighbour's.
        assert json.loads(body(run, call["messages"][1]["text"]))["questions"] == [run["title"]]
        assert body(run, meta["output"]["observations"])[0]["meaning"] == "Asked: " + run["title"]
    assert {sibling["id"] for sibling in runs[0]["session"]} == {run["id"] for run in runs}


def test_a_query_analysed_without_interpretation_is_not_a_run():
    session = create([Q])
    post(f"/api/studio/sessions/{session['id']}/analyze", {"revision": session["revision"]}, status=202)
    assert http.get("/api/studio/sessions/" + session["id"]).json()["state"] == "awaiting_review"
    assert runs_of(session) == []


def test_with_capture_off_a_studio_run_keeps_its_steps_and_none_of_its_text():
    session = create([Q], infer=True)
    analyzed(session, FakeChatModel([reply([LICENSE])]), run_content=False)
    run, = runs_of(session)
    assert run["content"] is None and run["title"] is None and run["content_state"] == "off"
    assert "Interpret query" in [step["name"] for step in run["meta"]["steps"]]
    assert not any(text in json.dumps(run["meta"]) for text in ("Georgia", "LICENSE_NUMBER", "licensing record"))


def test_a_validation_is_one_run_with_a_step_for_each_query_and_held_out_question():
    held_out = Q["question"] + " by issuer classification"
    session = create([{**Q, "holdouts": [{"question": held_out, "expect": "clarify"}]}])
    post(f"/api/studio/sessions/{session['id']}/analyze", {"revision": session["revision"]}, status=202)
    session = http.get("/api/studio/sessions/" + session["id"]).json()
    for decision in session["decisions"]:
        session = post(f"/api/studio/sessions/{session['id']}/decisions/{decision['id']}",
                       {"revision": session["revision"], "choice": next(iter(decision["options"]))}, OWNER)
    post(f"/api/studio/sessions/{session['id']}/validate", {"revision": session["revision"]},
         {"X-User": "steward", "X-Role": "reviewer"}, status=202)
    session = http.get("/api/studio/sessions/" + session["id"]).json()
    assert session["state"] == "ready", (session["error"], session["report"])
    run, = runs_of(session)
    meta = run["meta"]
    assert (run["agent"], run["status"], run["author"], run["role"]) == ("studio", "ok", "steward", "reviewer")
    assert run["title"] == "Validate Licensing" and meta["input"]["task"] == "validate"
    assert meta["output"]["passed"] is True and meta["facts"] == {"outcome": "passed", "checked": 1}
    checked, = meta["output"]["queries"]
    assert checked["outcome"] == "passed" and checked["name"] == session["report"]["queries"][0]["query"]
    names = [step["name"] for step in meta["steps"]]
    assert names[:2] == ["Check the draft against the source", "Run regression tests"]
    query = next(step for step in meta["steps"] if step["name"] == "Check a verified query")
    assert query["detail"]["outcome"] == "passed" and query["data"]["statements"]
    routed = next(step for step in meta["steps"] if step["name"] == "Route a held-out question")
    assert routed["detail"] == {"outcome": "clarify", "passed": True} and body(run, routed["data"]["question"]) == held_out
    assert routed["depth"] == query["depth"] + 1


def test_a_validation_that_cannot_start_is_a_failed_run():
    session = create([Q], infer=True)
    session = analyzed(session, FakeChatModel([reply([LICENSE])]))
    token = "stale"
    workflow.work(session["id"], token, "validate", "author", "developer")
    failed = [run for run in runs_of(session) if run["meta"]["input"]["task"] == "validate"]
    assert [(run["status"], run["error"]) for run in failed] == [("error", "Stale")]
