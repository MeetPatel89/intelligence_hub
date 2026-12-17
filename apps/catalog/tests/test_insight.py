"""The summary agent on its own: what it is told, what it may ask and how its reply is read."""
import json

from ihub_core import ChatResponse, Message, TextPart, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, frames, insight, store, tracing
from ihub_semantic.runtime import ask_query

WRITTEN = {"summary": "Licenses are held in five states. Pennsylvania accounts for the largest share of them.",
           "highlights": ["Pennsylvania holds 29 licenses"],
           "context": ["A license is one published license record."],
           "follow_ups": ["How many active licenses are there by state?", "Which producers hold licenses in Pennsylvania?"]}


def said(body):
    return ChatResponse(Message.from_text("assistant", json.dumps(body)))


def test_an_answer_is_summarized_outside_a_request_and_raises_nothing():
    model = store.published_model()
    answer = ask_query({"dataset": "licenses", "limit": 50}, model, "Which licenses are there?")
    largest = ToolCall("q1", "query_result", json.dumps({"group_by": ["status"], "measures": ["count"], "limit": 1}))
    fake = FakeChatModel([ChatResponse(Message("assistant", (TextPart(""),), (largest,))), said(WRITTEN)])
    with ai.use(ai.Services(chat=fake)), tracing.collect() as trace:
        summary = insight.summarize("Which licenses are there?", answer, model, "producer_licensing")
    assert summary["status"] == "ok" and summary["queries"] == 1 and summary["basis"]["total_rows"] == 136
    output = json.loads(fake.requests[1].messages[-1].text)
    assert output["rows"] == [["A", 28]] and output["of"] == 5 and "The first 1 of 5 groups" in output["note"]
    queried = next(s for s in trace.spans if s["name"] == "Querying the result")
    assert queried["shown"] == "count by status" and queried["data"]["result"]["rows"] == [["A", 28]]
    assert queried["data"]["arguments"] == {"group_by": ["status"], "measures": ["count"], "limit": 1}
    told = next(s for s in trace.spans if s["name"] == "Summarizing the result")["data"]
    assert told["datasets"][0] == "licenses" and told["profile"]["rows"] == 50 and told["summary"]["text"] == WRITTEN["summary"]
    # With no chat model there is nothing to write with, and that is an outcome, not an error.
    with ai.use(ai.Services()):
        assert not insight.available()
        assert insight.summarize("Which licenses are there?", answer, model) == {
            "status": "failed", "reason": "No chat model is configured."}


def test_an_answer_too_large_to_frame_is_described_by_its_first_rows(monkeypatch):
    model = store.published_model()
    answer = ask_query({"dataset": "licenses", "limit": 100}, model)
    monkeypatch.setattr(frames, "MAX_CELLS", 40 * len(answer["columns"]))
    fake = FakeChatModel([said(WRITTEN)])
    with ai.use(ai.Services(chat=fake)):
        summary = insight.summarize("", answer, model)
    assert summary["basis"] == {"rows": 100, "complete": False, "total_rows": 136, "profiled_rows": 40}
    user = fake.requests[0].messages[1].text
    assert "They are the first 100 of 136 rows the answer has, counted on the source. The profile and the queries " \
           "read the first 40 of the rows returned, no more." in user
    assert "Result profile:\n40 rows, 5 columns." in user


def test_what_the_model_writes_is_read_leniently_and_kept_short():
    fenced = insight.read('Here it is:\n```json\n' + json.dumps({**WRITTEN, "highlights": ["a", "a", 3, " "] + list("bcdefg")}) + '\n```')
    assert fenced["text"] == WRITTEN["summary"] and fenced["highlights"] == ["a", "b", "c", "d", "e"]
    assert insight.read("Licenses are held in five states.") == {
        "text": "Licenses are held in five states.", "highlights": [], "context": [], "follow_ups": []}
    long = insight.read(json.dumps({"summary": "word " * 1000, "follow_ups": [{"question": "Which  states\nlead?"}] * 9}))
    assert len(long["text"]) == insight.SUMMARY_CHARS and long["follow_ups"] == ["Which states lead?"]


def test_the_catalog_section_names_the_datasets_used_then_their_neighbours():
    model = store.published_model()
    used = insight.datasets_of({"steps": [{"element": "dataset:licenses"}, {"element": "dataset:licenses/fields/state"},
                                          {"element": "relationship:covers_product_line"}, {"text": "no element"},
                                          {"element": "metric:active_licenses"}, {"element": "dataset:gone"}]}, model)
    assert used[:2] == ["licenses", "license_product_lines"] and set(used[2:]) <= {d["name"] for d in model.datasets()}
    assert "producers" in used and len(used) == len(set(used))
    assert insight.datasets_of({"steps": [{"element": "verified_query:anything"}]}, model) == []
