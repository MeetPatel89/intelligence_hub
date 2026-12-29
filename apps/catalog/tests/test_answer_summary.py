"""An answer's summary: written by the model from figures of the result, after the answer and never at its cost."""
import json

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app
from catalog_api.settings import Settings
from ihub_core import AuthenticationError, ChatCapabilities, ChatResponse, Message, TextPart, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, insight, run_store
from ihub_semantic.budgets import BudgetStop
from ihub_semantic.conversation_store import current
from ihub_semantic.db import QueryRejected, run_source_query

DOMAIN = "producer_licensing"
STREAM = {"Accept": "text/event-stream"}
LISTED = {"type": "rows", "dataset": "licenses", "limit": 100}
BY_STATE = {"type": "rows", "dataset": "licenses", "count": {"group_by": ["state"]}}
WRITTEN = {"summary": "Licenses are held in five states. Pennsylvania accounts for the largest share of them.",
           "highlights": ["Pennsylvania holds 29 licenses"],
           "context": ["A license is one published license record."],
           "follow_ups": ["How many active licenses are there by state?", "Which producers hold licenses in Pennsylvania?"]}
SHARES = {"group_by": ["state"], "share": True}


def said(body):
    return ChatResponse(Message.from_text("assistant", json.dumps(body) if isinstance(body, dict) else body))


def asks(*queries, name="query_result"):
    calls = tuple(ToolCall(f"q{n}", name, q if isinstance(q, str) else json.dumps(q)) for n, q in enumerate(queries, 1))
    return ChatResponse(Message("assistant", (TextPart("Looking at how the rows divide."),), calls))


def ask(fake=None, question="List the licenses", headers=None, services=None, **more):
    body = {"domain": DOMAIN, "question": question, "summary": True, **more}
    with ai.use(services or ai.Services(chat=fake)):
        return TestClient(app).post("/api/ask", json=body, headers=headers or {})


def frames(res):
    out = []
    for block in res.text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            event = next(line[7:] for line in lines if line.startswith("event: "))
            out.append((event, json.loads("".join(line[6:] for line in lines if line.startswith("data: ")))))
    return out


def licenses():
    return run_source_query("SELECT COUNT(*) FROM PRODUCER_LICENSES", max_rows=1)["rows"][0][0]


def test_an_answer_is_summarized_from_its_profile_and_queries_of_its_rows():
    asked = asks(SHARES)
    fake = FakeChatModel([said(LISTED), asked, said(WRITTEN)])
    answer = ask(fake).json()
    assert answer["row_count"] == 100 and len(answer["rows"]) == 100
    total = licenses()
    assert answer["summary"] == {"status": "ok", "text": WRITTEN["summary"], "highlights": WRITTEN["highlights"],
                                 "context": WRITTEN["context"], "follow_ups": WRITTEN["follow_ups"], "queries": 1,
                                 "basis": {"rows": 100, "complete": False, "total_rows": total}}
    first, second = fake.requests[1], fake.requests[2]
    assert [t.name for t in first.tools] == ["query_result"] and not first.json_output
    system, user = (m.text for m in first.messages)
    assert system.startswith(insight.SYSTEM)
    assert "Question: List the licenses" in user and "1. Start from Licenses" in user
    assert f"Basis: 100 rows returned. They are the first 100 of {total:,} rows the answer has" in user
    assert "- state (License state): text; 5 distinct; most frequent: NY (26), PA (21), " in user
    # The catalog section describes the dataset the answer used and names the ones a relationship away.
    assert "Catalog:" in user and "licenses" in user.split("Catalog:")[1] and "producers" in user.split("Catalog:")[1]
    # The model is told what the rows hold. It is not given them.
    assert "The result, whole:" not in user
    identifiers = {row[0] for row in answer["rows"]}
    assert len(identifiers) == 100 and not any(value in user for value in identifiers)
    # The model's own message goes back as it was returned, then the query's output.
    assert second.messages[2] is asked.message and second.messages[3].tool_call_id == "q1"
    output = json.loads(second.messages[3].text)
    assert output["columns"] == ["state", "count", "count_share"] and output["of"] == 5 and output["queries_left"] == 5
    assert sum(row[1] for row in output["rows"]) == 100


def test_a_small_result_is_shown_whole_and_needs_no_query():
    fake = FakeChatModel([said(BY_STATE), said(WRITTEN)])
    answer = ask(fake, "How many licenses by state").json()
    assert answer["summary"]["queries"] == 0
    assert answer["summary"]["basis"] == {"rows": 5, "complete": True, "total_rows": None}
    user = fake.requests[1].messages[1].text
    assert "Basis: 5 rows returned. They are all the rows of the answer." in user
    shown = json.loads(user.split("The result, whole:\n")[1].split("\n")[0])
    assert shown["columns"] == ["state", "count"] and sorted(shown["rows"]) == sorted(answer["rows"])


def test_an_answer_at_its_limit_counts_what_is_behind_it_in_one_statement(monkeypatch):
    fake = FakeChatModel([said({**LISTED, "limit": 5}), said(WRITTEN)] * 2)
    answer = ask(fake).json()
    assert answer["summary"]["basis"] == {"rows": 5, "complete": False, "total_rows": licenses()}
    run = run_store.get(answer["run_id"])
    counted = next(s for s in run["meta"]["steps"] if s["name"] == "Counting the rows behind the limit")
    statement, = run["content"][counted["data"]["statements"]["$json"]] if "$json" in counted["data"]["statements"] \
        else counted["data"]["statements"]
    assert "COUNT(*)" in json.dumps(run["content"]) and counted["detail"]["total"] == licenses() and statement

    # A count the source does not give in time costs the total, not the summary.
    def too_slow(*args, **kwargs):
        raise QueryRejected("Query exceeded the 5s time budget")
    monkeypatch.setattr(insight, "run_source_query", too_slow)
    slow = ask(fake).json()
    assert slow["summary"]["status"] == "ok"
    assert slow["summary"]["basis"] == {"rows": 5, "complete": False, "total_rows": None,
                                        "uncounted": "Query exceeded the 5s time budget"}
    assert "The answer has more rows than these. How many was not counted." in fake.requests[3].messages[1].text


def test_a_stream_sends_the_answer_first_and_its_rows_once():
    fake = FakeChatModel([said(LISTED), asks(SHARES), said(WRITTEN)])
    streamed = frames(ask(fake, headers=STREAM))
    kinds = [kind for kind, _ in streamed]
    assert kinds.count("partial") == 1 and kinds[-1] == "result" and kinds.index("partial") < kinds.index("result")
    partial, result = streamed[kinds.index("partial")][1], streamed[-1][1]
    assert len(partial["rows"]) == 100 and partial["summary"] == {"status": "pending"} and partial["run_id"]
    assert "rows" not in result and result["summary"]["status"] == "ok" and result["run_id"] == partial["run_id"]
    # Laid over the partial, the result is the body a request that does not stream gets.
    plain = ask(FakeChatModel([said(LISTED), asks(SHARES), said(WRITTEN)])).json()
    merged = {**partial, **result}
    assert {k: v for k, v in merged.items() if k != "run_id"} == {k: v for k, v in plain.items() if k != "run_id"}
    # The summary's steps are told as they happen, after the answer was sent.
    labels = [(kind, e.get("label")) for kind, e in streamed if kind == "partial" or e.get("state") == "start"]
    after = [label for _, label in labels[labels.index(("partial", None)) + 1:]]
    assert after == ["Summarizing the result", "Counting the rows behind the limit", "Writing the summary",
                     "Querying the result", "Writing the summary"]
    shown = next(e for kind, e in streamed if kind == "progress" and e.get("label") == "Querying the result")
    assert shown["detail"] == "count by state"


def test_a_summary_that_fails_leaves_the_answer_as_it_was():
    failed = ask(FakeChatModel([said(LISTED), AuthenticationError("sk-secret rejected")])).json()
    assert failed["row_count"] == 100 and len(failed["rows"]) == 100 and not failed.get("error")
    assert failed["summary"] == {"status": "failed", "reason": "The model could not be reached to write the summary.",
                                 "basis": {"rows": 100, "complete": False, "total_rows": licenses()}}
    assert "sk-secret" not in json.dumps(failed)
    # The same over a stream: the answer was sent before the model was called.
    streamed = frames(ask(FakeChatModel([said(LISTED), AuthenticationError("sk-secret rejected")]), headers=STREAM))
    assert [kind for kind, _ in streamed if kind != "progress"] == ["partial", "result"]
    assert streamed[-1][1]["summary"]["status"] == "failed" and "sk-secret" not in json.dumps(streamed)
    empty = ask(FakeChatModel([said(LISTED), said({"summary": "  ", "highlights": ["x"]})])).json()
    assert empty["summary"]["status"] == "failed" and empty["summary"]["reason"] == "The model returned no summary."


def test_a_summary_takes_a_bounded_number_of_calls_and_queries():
    replies = iter([said(LISTED)])

    def never_done(request):
        return next(replies, None) or asks(SHARES, SHARES, SHARES)
    fake = FakeChatModel(never_done)
    answer = ask(fake).json()
    assert answer["summary"]["status"] == "failed"
    assert answer["summary"]["reason"] == "The model did not finish the summary within its calls."
    assert len(fake.requests) == 1 + insight.MODEL_CALLS
    outputs = [json.loads(m.text) for m in fake.requests[-1].messages if m.role == "tool"]
    assert len(outputs) == 9 and sum("columns" in o for o in outputs) == insight.QUERIES
    assert [o["error"] for o in outputs if "error" in o] == ["No queries are left for this summary. Write it from what you have."] * 3
    # The model is told when it has asked its last.
    assert [o.get("queries_left") for o in outputs[:6]] == [5, 4, 3, 2, 1, 0] and "last query" in outputs[5]["then"]


def test_a_query_the_frame_cannot_answer_says_why_and_the_model_goes_on():
    fake = FakeChatModel([said(LISTED), asks({"group_by": ["region"]}, '{"measures": [', {"sql": "SELECT 1"}),
                          asks(SHARES, name="run_sql"), said(WRITTEN)])
    answer = ask(fake).json()
    assert answer["summary"]["status"] == "ok" and answer["summary"]["queries"] == 4
    told = [json.loads(m.text) for m in fake.requests[-1].messages if m.role == "tool"]
    assert told[0]["error"].startswith("There is no column 'region'. The columns are: license_id, ")
    assert told[2]["error"] == "Invalid query: sql: Extra inputs are not permitted"
    assert told[3]["error"] == "There is no tool run_sql. Use query_result." and all("columns" not in t for t in told)
    run = run_store.get(answer["run_id"])
    queried = [s for s in run["meta"]["steps"] if s["name"] == "Querying the result"]
    assert [s["status"] for s in queried] == ["error"] * 4 and run["tool_errors"] == 4


@pytest.mark.parametrize("why", ["not asked for", "turned off", "no model", "no tools"])
def test_a_summary_is_written_only_when_asked_for_and_allowed(why):
    if why == "no model":
        answer = ask(services=ai.Services(), planner="rules", question="How many licenses are there?").json()
        assert answer["row_count"] == 1 and "summary" not in answer
        return
    if why == "no tools":
        fake = FakeChatModel([said(LISTED), said(WRITTEN)], capabilities=ChatCapabilities(json_output=True))
        answer = ask(fake).json()
        assert answer["summary"]["status"] == "ok" and answer["summary"]["queries"] == 0
        assert not fake.requests[1].tools and "write from the profile alone" in fake.requests[1].messages[0].text
        return
    fake = FakeChatModel([said(LISTED)])
    answer = (ask(fake, summary=False) if why == "not asked for"
              else ask(services=ai.Services(chat=fake, answer_summary=False))).json()
    assert answer["row_count"] == 100 and "summary" not in answer and len(fake.requests) == 1


def test_an_answer_with_no_rows_to_describe_has_no_summary():
    declined = ask(FakeChatModel([said({"type": "none", "reason": "The catalog holds licensing records, not weather"})]),
                   "What will the weather be?").json()
    assert declined["unanswerable"] and "summary" not in declined
    # A typed query is summarized like a planned one, with no question to go by.
    typed = ask(FakeChatModel([said(WRITTEN)]), question="", query=BY_STATE).json()
    assert typed["summary"]["status"] == "ok"


def test_the_setting_is_true_unless_it_is_turned_off():
    assert Settings.from_env({}).answer_summary and Settings.from_env({"ANSWERING_SUMMARY": "yes"}).answer_summary
    assert not Settings.from_env({"ANSWERING_SUMMARY": "off"}).answer_summary
    with pytest.raises(ValueError, match="ANSWERING_SUMMARY must be true or false"):
        Settings.from_env({"ANSWERING_SUMMARY": "sometimes"})


def test_the_run_keeps_the_summary_as_content_and_counts_as_facts():
    answer = ask(FakeChatModel([said(LISTED), asks(SHARES), said(WRITTEN)])).json()
    run = run_store.get(answer["run_id"])
    meta = run["meta"]
    assert meta["facts"]["summary"] == {"status": "ok", "queries": 1} and meta["output"]["summary"]["status"] == "ok"
    assert meta["output"]["summary"]["queries"] == 1 and meta["output"]["summary"]["basis"]["rows"] == 100
    assert (run["model_calls"], run["tool_calls"], run["tool_errors"]) == (3, 1, 0)
    names = [s["name"] for s in meta["steps"]]
    assert names[names.index("Summarizing the result"):] == [
        "Summarizing the result", "Counting the rows behind the limit", "Writing the summary", "Querying the result",
        "Writing the summary"]
    step = next(s for s in meta["steps"] if s["name"] == "Summarizing the result")
    assert step["detail"] == {"queries": 1, "follow_ups": 2}
    # What the model wrote, and what a query returned, are bodies: the record names them and holds none.
    recorded, bodies = json.dumps(meta), json.dumps(run["content"])
    assert "Pennsylvania" not in recorded and "Pennsylvania" in bodies
    assert "count_share" not in recorded and "count_share" in bodies


def test_the_conversation_keeps_the_turn_and_none_of_the_summary(monkeypatch):
    answer = ask(FakeChatModel([said(LISTED), said(WRITTEN)]), session="verify-3", turn="1").json()
    assert answer["summary"]["status"] == "ok" and answer["conversation"]["stored"]
    turn = current().get("j.doe", "answering", "verify-3", "1")
    assert (turn.outcome, turn.row_count, turn.answer) == ("ok", 100, None) and turn.plan == LISTED

    # Stopped while the summary is written, the person keeps the answer they were shown and its turn.
    def stop():
        raise BudgetStop("stopped", "Stopped at your request.")
    monkeypatch.setattr(insight.progress, "check", stop)
    stopped = ask(FakeChatModel([said(BY_STATE)]), "How many licenses by state", session="verify-3", turn="2").json()
    assert stopped["row_count"] == 5 and stopped["conversation"]["stored"]
    assert stopped["summary"] == {"status": "stopped", "reason": "Stopped at your request.",
                                  "basis": {"rows": 5, "complete": True, "total_rows": None}}
    assert current().get("j.doe", "answering", "verify-3", "2").outcome == "ok"
    assert run_store.get(stopped["run_id"])["meta"]["facts"]["summary"] == {"status": "stopped", "queries": 0}
