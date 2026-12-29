"""A person sees the conversations they had again: their list, one opened, and an answer as its run recorded it."""
import json

from fastapi.testclient import TestClient

from catalog_api import conversations as api
from catalog_api.app import app
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, config, progress, run_store, storage
from ihub_semantic.conversation_store import current
from ihub_semantic.storage.tables import agent_runs, conversation_turns

DOMAIN = "producer_licensing"
DOE = {"X-User": "j.doe", "X-Role": "developer"}
CHEN = {"X-User": "m.chen", "X-Role": "viewer"}
ROWS = "Terminated licenses in Pennsylvania"  # answered with several rows by the rule-based planner
PLAN = {"type": "rows", "dataset": "licenses", "filters": [{"field": "termination_date", "op": "gte", "values": ["2020-01-01"]}]}


def reply(body):
    return ChatResponse(Message.from_text("assistant", json.dumps(body)))


def ask(http, question, session, turn, who=DOE, **more):
    return http.post("/api/ask", json={"domain": DOMAIN, "question": question, "session": session, "turn": turn, **more},
                     headers=who).json()


def shown(http, session, turn, who=DOE):
    return http.get(f"/api/conversations/{session}/turns/{turn}", headers=who).json()


def ids(http, who=DOE, **params):
    return [one["id"] for one in http.get("/api/conversations", params=params, headers=who).json()["items"]]


def test_a_person_lists_the_conversations_they_had_a_page_at_a_time():
    http = TestClient(app)
    ask(http, "How many licenses", "c-1", "t1")
    ask(http, "How many producers", "c-1", "t2")
    ask(http, "How many producers", "c-2", "t1")
    ask(http, "How many licenses", "c-9", "t1", who=CHEN)
    listed = http.get("/api/conversations", headers=DOE).json()
    # The one added to last comes first, and each is called by its first question.
    assert [(one["id"], one["title"]) for one in listed["items"]] == [("c-2", "How many producers"), ("c-1", "How many licenses")]
    assert (listed["total"], listed["next"]) == (2, None)
    assert set(listed["items"][0]) == {"id", "title", "started_at", "updated_at"}
    page = http.get("/api/conversations", params={"limit": 1}, headers=DOE).json()
    then = http.get("/api/conversations", params={"limit": 1, "cursor": page["next"]}, headers=DOE).json()
    assert [one["id"] for one in page["items"] + then["items"]] == ["c-2", "c-1"]
    assert (page["total"], then["total"], then["next"]) == (2, 2, None)
    # Narrowed to the words of any of its questions, and to the domain they were asked of.
    assert ids(http, q="LICENSES") == ["c-1"] and ids(http, q="producers") == ["c-2", "c-1"] and ids(http, q="100%") == []
    assert ids(http, domain=DOMAIN) == ["c-2", "c-1"] and ids(http, domain="clinvar") == []
    # Everyone has their own list, whatever their role.
    assert ids(http, CHEN) == ["c-9"]
    for params in ({"limit": 0}, {"limit": 51}, {"q": "x" * 201}):
        assert http.get("/api/conversations", params=params, headers=DOE).status_code == 422
    assert http.get("/api/conversations", params={"cursor": "nope"}, headers=DOE).status_code == 400


def test_a_conversation_is_opened_with_its_turns_and_none_of_their_rows(monkeypatch):
    http = TestClient(app)
    first = ask(http, ROWS, "c-1", "t1")
    refused = ask(http, "How many licenses", "c-1", "t2", parameters={"year": 2025})
    ask(http, "How many producers", "c-1", "t3")
    opened = http.get("/api/conversations/c-1", headers=DOE).json()
    assert (opened["id"], opened["title"], opened["total"]) == ("c-1", ROWS, 3)
    assert [(turn["key"], turn["seq"], turn["status"], turn["outcome"]) for turn in opened["turns"]] == [
        ("t1", 1, "ok", "ok"), ("t2", 2, "unanswered", "error"), ("t3", 3, "ok", "ok")]
    one, two = opened["turns"][:2]
    assert set(one) == {"key", "seq", "asked_at", "domain", "question", "status", "outcome", "row_count", "plan", "continued", "said"}
    assert (one["question"], one["domain"], one["row_count"], one["said"]) == (ROWS, DOMAIN, first["row_count"], None)
    # The plan is named in a line, and a turn that was not answered keeps what was said instead.
    assert one["plan"].startswith("rows of licenses") and "filtered on" in one["plan"] and first["row_count"] > 2
    assert refused["error"] and (two["said"], two["row_count"], two["plan"]) == (refused["error"], None, None)
    # A page of turns at a time: the latest, then those before the earliest already read.
    latest = http.get("/api/conversations/c-1", params={"limit": 2}, headers=DOE).json()
    before = http.get("/api/conversations/c-1", params={"limit": 2, "before": latest["turns"][0]["seq"]}, headers=DOE).json()
    assert [turn["key"] for turn in latest["turns"]] == ["t2", "t3"] and [turn["key"] for turn in before["turns"]] == ["t1"]
    assert latest["total"] == before["total"] == 3
    # A page carries a bounded amount of text: long questions end it early, and it always has a turn.
    monkeypatch.setattr(api, "PAGE_CHARS", sum(len(turn[part] or "") for turn in opened["turns"][1:]
                                               for part in ("question", "said", "plan")))
    assert [turn["key"] for turn in http.get("/api/conversations/c-1", headers=DOE).json()["turns"]] == ["t2", "t3"]
    monkeypatch.setattr(api, "PAGE_CHARS", 1)
    assert [turn["key"] for turn in http.get("/api/conversations/c-1", headers=DOE).json()["turns"]] == ["t3"]
    for params in ({"limit": 0}, {"limit": 51}, {"before": 0}):
        assert http.get("/api/conversations/c-1", params=params, headers=DOE).status_code == 422


def test_an_answer_is_shown_again_as_its_run_recorded_it():
    http = TestClient(app)
    override = [{"element": "relationship:license_has_product_lines", "use": "exclude"}]
    with ai.use(ai.Services(chat=FakeChatModel(lambda request: reply({**PLAN, "uses_conversation": True})))):
        first = ask(http, ROWS, "c-1", "t1", planner="rules")
        answer = ask(http, "those terminated since 2020", "c-1", "t2", overrides=override)
    again = shown(http, "c-1", "t2")
    assert again["state"] == "recorded" and again["turn"]["key"] == "t2" and again["turn"]["continued"]
    kept = again["answer"]
    assert {"sql", "params", "rows", "columns", "steps", "notes", "row_count", "grain", "planner", "model_version",
            "conversation", "run_id", "question", "query"} <= set(kept)
    # Every part the run kept is the part the person was sent: the table whole, the SQL, how it was read.
    for part, value in kept.items():
        if part not in ("steps", "rows_kept", "query"):
            assert value == answer[part], part
    assert [(step["text"], step["element"], step["use"]) for step in kept["steps"]] == [
        (step["text"], step.get("element"), step.get("use")) for step in answer["steps"]]
    assert kept["rows_kept"] == len(kept["rows"]) == answer["row_count"] > 2 and kept["columns"][0].keys() == {"key", "label"}
    assert kept["conversation"]["used"] and kept["conversation"]["sent"] == 1
    # The typed query is the plan the turn keeps: what was planned, without its defaults.
    assert kept["query"] == PLAN and answer["query"]["limit"] == 200
    # What it was asked with, for asking it again in place.
    assert again["asked"] == {"question": "those terminated since 2020", "target": "published", "cs_id": None,
                              "parameters": {}, "dimension": None, "overrides": override, "verified_query": None, "route": "auto"}
    assert again["answered_at"] == run_store.get(answer["run_id"])["started_at"]
    # None of the run's prompts or steps comes with it.
    assert set(again) == {"turn", "state", "answer", "asked", "answered_at"} and "Conversation so far" not in str(again)
    # What an answer rests on is worked out again from the catalog as it stands, here as it stood: the
    # definitions its steps and its plan name, and the fields its columns show where the plan named none.
    rested = shown(http, "c-1", "t1")["answer"]["trust"]
    assert rested == first["trust"] and "dataset:licenses/fields/license_number" in [one["ref"] for one in rested["definitions"]]


def test_a_question_that_was_not_answered_is_shown_with_what_was_said():
    http = TestClient(app)
    refused = ask(http, "How many licenses", "c-1", "t1", parameters={"year": 2025})
    again = shown(http, "c-1", "t1")
    assert again["state"] == "recorded" and again["answer"]["error"] == refused["error"] and "trust" not in again["answer"]
    assert again["answer"]["run_id"] == refused["run_id"] and again["asked"]["parameters"] == {"year": 2025}
    assert again["turn"]["status"] == "unanswered" and again["turn"]["said"] == refused["error"]


def test_an_answer_keeps_as_many_rows_as_the_deployment_keeps_of_one():
    http = TestClient(app)
    with ai.use(ai.Services(run_result_rows=2)):
        answer = ask(http, ROWS, "c-1", "t1")
    with ai.use(ai.Services(run_result_rows=0)):
        ask(http, ROWS, "c-1", "t2")
    some, none = shown(http, "c-1", "t1")["answer"], shown(http, "c-1", "t2")["answer"]
    assert some["rows"] == answer["rows"][:2] and (some["rows_kept"], some["row_count"]) == (2, answer["row_count"])
    # With no rows kept the rest of the answer is still shown: how many there were, the columns, the SQL.
    assert (none["rows"], none["rows_kept"], none["row_count"]) == ([], 0, answer["row_count"])
    assert none["columns"] == answer["columns"] and none["sql"] == answer["sql"]


def test_a_turn_whose_record_is_gone_says_why_and_keeps_its_question():
    http = TestClient(app)
    with ai.use(ai.Services(run_content=False)):
        answer = ask(http, ROWS, "c-1", "t1")
    off = shown(http, "c-1", "t1")
    # No content was kept: the turn is still there, with its question, its plan in a line and how many rows it had.
    assert off["state"] == "off" and set(off) == {"turn", "state"}
    assert (off["turn"]["question"], off["turn"]["row_count"]) == (ROWS, answer["row_count"]) and off["turn"]["plan"]
    ask(http, ROWS, "c-2", "t1")
    assert shown(http, "c-2", "t1")["state"] == "recorded"
    run_store.prune(0)
    assert shown(http, "c-2", "t1")["state"] == "pruned" and shown(http, "c-1", "t1")["state"] == "off"
    run_store.clear()
    assert shown(http, "c-2", "t1") == {"turn": shown(http, "c-2", "t1")["turn"], "state": "missing"}
    assert [turn["key"] for turn in http.get("/api/conversations/c-2", headers=DOE).json()["turns"]] == ["t1"]


def test_a_turn_that_was_never_answered_or_is_being_answered_has_no_answer_yet():
    http = TestClient(app)
    current().begin("j.doe", "answering", "c-1", "t1", question="How many licenses", domain=DOMAIN, run_id="RUN-NOPE")
    opened = http.get("/api/conversations/c-1", headers=DOE).json()
    assert [(turn["status"], turn["outcome"], turn["row_count"]) for turn in opened["turns"]] == [("pending", None, None)]
    assert shown(http, "c-1", "t1")["state"] == "pending"
    # A turn is stored before its summary is written: until the run has ended there is no record to read.
    answer = ask(http, "How many licenses", "c-1", "t2")
    with storage.database("runs", config.RUNS_DB).connect(write=True) as c:
        c.execute(agent_runs.update().where(agent_runs.c.id == answer["run_id"]).values(status="running"))
    assert shown(http, "c-1", "t2") == {"turn": shown(http, "c-1", "t2")["turn"], "state": "running"}


def test_a_refinement_that_was_stopped_leaves_the_answer_shown_before_it(monkeypatch):
    http = TestClient(app)
    first = ask(http, "How many licenses", "c-1", "t1")
    with monkeypatch.context() as patched:
        patched.setattr(progress, "cancelled", lambda: True)
        stopped = ask(http, "How many licenses", "c-1", "t1", route="catalog")
    assert stopped["run_id"] != first["run_id"] and not stopped["conversation"]["stored"]
    again = shown(http, "c-1", "t1")
    assert again["answer"]["run_id"] == first["run_id"] and again["asked"]["route"] == "auto"


def test_nobody_is_shown_another_persons_conversation_or_answer():
    http = TestClient(app)
    mine = ask(http, "How many licenses", "c-1", "t1")
    for path in ("/api/conversations/c-1", "/api/conversations/c-1/turns/t1"):
        assert http.get(path, headers=CHEN).status_code == 404
    assert http.delete("/api/conversations/c-1", headers=CHEN).status_code == 404
    assert http.get("/api/conversations/c-1/turns/t9", headers=DOE).status_code == 404
    assert http.get("/api/conversations/c-7", headers=DOE).status_code == 404
    assert http.get("/api/conversations/c 1", headers=DOE).status_code == 422
    # The same ids from someone else are a conversation of their own.
    theirs = ask(http, "How many producers", "c-1", "t1", who=CHEN)
    other = ask(http, "How many licenses", "c-2", "t1", who=CHEN)
    assert shown(http, "c-1", "t1", CHEN)["answer"]["run_id"] == theirs["run_id"]
    assert shown(http, "c-1", "t1")["answer"]["run_id"] == mine["run_id"]

    def names(run_id):
        with current()._conn(write=True) as c:
            c.execute(conversation_turns.update().where(conversation_turns.c.run_id == theirs["run_id"]).values(run_id=run_id))
        theirs["run_id"] = run_id
        return shown(http, "c-1", "t1", CHEN)
    # A turn shows the run it names only as that person's answer to that conversation: never another person's
    # run, nor one of their own from another conversation.
    for run_id in (mine["run_id"], other["run_id"], "RUN-NOPE"):
        crossed = names(run_id)
        assert crossed["state"] == "missing" and set(crossed) == {"turn", "state"}


def test_a_viewer_deletes_a_conversation_of_their_own_and_its_runs_stay(monkeypatch):
    # Behind a gateway a viewer may change only what is their own. Their conversations are.
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "gateway-fixture")
    chen, doe = ({**who, "X-Catalog-Gateway-Key": "gateway-fixture"} for who in (CHEN, DOE))
    http = TestClient(app)
    asked = ask(http, "How many licenses", "c-1", "t1", who=chen)
    ask(http, "How many producers", "c-1", "t1", who=doe)
    assert ids(http, chen) == ["c-1"] and shown(http, "c-1", "t1", chen)["answer"]["run_id"] == asked["run_id"]
    assert http.delete("/api/conversations/c-1", headers=chen).json() == {"deleted": "c-1"}
    assert http.get("/api/conversations", headers=chen).json() == {"items": [], "next": None, "total": 0}
    assert http.get("/api/conversations/c-1", headers=chen).status_code == 404
    assert http.delete("/api/conversations/c-1", headers=chen).status_code == 404
    # Someone else's conversation under the same id is untouched, and so is the record of what was asked.
    assert http.get("/api/conversations/c-1", headers=doe).json()["total"] == 1
    assert run_store.get(asked["run_id"])["status"] == "ok"
    # Deleting is all of it: nothing else under that path, and no other deletion, is open to a viewer.
    assert http.post("/api/conversations/c-1", headers=chen).status_code == 403
    assert http.delete("/api/changesets/CS-1", headers=chen).status_code == 403
    assert http.delete("/api/conversations/c-1").status_code == 403


def test_a_deployment_that_keeps_no_conversations_lists_none(monkeypatch):
    http = TestClient(app)
    ask(http, "How many licenses", "c-1", "t1")
    assert ids(http) == ["c-1"]
    monkeypatch.setenv("ANSWERING_HISTORY_TURNS", "0")
    assert http.get("/api/conversations", headers=DOE).json() == {"items": [], "next": None, "total": 0}
    assert http.get("/api/conversations/c-1", headers=DOE).status_code == 404
    assert http.get("/api/conversations/c-1/turns/t1", headers=DOE).status_code == 404
    assert http.delete("/api/conversations/c-1", headers=DOE).status_code == 404
