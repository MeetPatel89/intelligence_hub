"""Every assistant and answering run is stored: what it was given, what it did, how it ended and what it cost."""
import json

from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa

from catalog_api.app import app
from catalog_api.settings import Settings
from ihub_core import AuthenticationError, ChatResponse, Message, TextPart, ToolCall, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import accounting, ai, assistant, run_store, runlog, seed, store
from ihub_semantic.budgets import BudgetStop
from ihub_semantic.storage.tables import model_calls

DEV = {"name": "j.doe", "role": "developer"}
DOMAIN = "producer_licensing"
STATUS = {"kind": "dataset", "id": "licenses", "sub": "fields/status"}
READ = ToolCall("read", "get_element", '{"kind":"dataset","name":"licenses"}')
BROKEN = ToolCall("broken", "get_element", '{"kind":')
QUESTION = "Read the licenses dataset please"
REPLY = "Licenses holds one row per license line."


def tool_turn(**services):
    working = Message("assistant", (TextPart("Reading it now."),), (READ, BROKEN), provider_data={"opaque": "SEALED-STATE"},
                      reasoning=("The dataset answers this.",))
    fake = FakeChatModel([ChatResponse(working, Usage(30, 12)),
                          ChatResponse(Message.from_text("assistant", REPLY), Usage(40, 9), finish_reason="completed",
                                       response_id="resp_2")])
    with ai.use(ai.Services(chat=fake, **services)):
        out = assistant.chat([{"role": "user", "content": QUESTION}], STATUS, None, DEV, session="conv-1")
    return out, run_store.get(out["run_id"])


def text_of(run, stub):
    return run["content"][stub["$text"]]


def test_an_assistant_turn_is_stored_with_its_prompt_calls_tools_and_usage():
    out, run = tool_turn()
    assert {k: run[k] for k in ("agent", "status", "author", "role", "domain", "session_id", "model", "content_state")} == {
        "agent": "assistant", "status": "ok", "author": "j.doe", "role": "developer", "domain": DOMAIN,
        "session_id": "conv-1", "model": "fake:chat", "content_state": "captured"}
    assert (run["title"], run["model_calls"], run["tool_calls"], run["tool_errors"]) == (QUESTION, 2, 2, 1)
    assert (run["input_tokens"], run["output_tokens"], run["execution_tokens"]) == (70, 21, 91)
    assert run["duration_ms"] > 0 and run["started_at"].endswith("Z")
    meta = run["meta"]

    # The document holds no text: every body is a stub into the content.
    flat = json.dumps(meta)
    assert all(text not in flat for text in (QUESTION, REPLY, "Reading it now.", "## Current user", "The dataset answers this."))
    assert text_of(run, meta["input"]["text"]) == QUESTION and text_of(run, meta["output"]["reply"]) == REPLY
    assert meta["input"]["history"] == [{"role": "user", "content": meta["input"]["text"]}]
    assert (meta["input"]["mode"], meta["facts"]["mode"], meta["facts"]["llm"]) == ("chat", "chat", True)
    assert meta["facts"]["window"]["limit"] > 0 and meta["environment"]["limits"]["max_tool_calls"] == 24

    first, second = [c for c in meta["calls"] if c["operation"] == "chat"]
    assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "tool", "tool"]
    system = first["messages"][0]["text"]
    assert system == second["messages"][0]["text"] and "## Current user" in text_of(run, system)
    assert sum("## Current user" in str(body) for body in run["content"].values()) == 1  # stored once, sent twice
    assert first["tools"]["names"] == [t.name for t in assistant.TOOL_SPECS]
    assert run["content"][first["tools"]["specs"]["$json"]][0]["name"] == first["tools"]["names"][0]
    assert first["reply"]["tool_calls"][0] == {"id": "read", "name": "get_element", "arguments": first["reply"]["tool_calls"][0]["arguments"]}
    assert text_of(run, first["reply"]["reasoning"][0]) == "The dataset answers this."
    assert (second["finish_reason"], second["response_id"], second["usage"]["input_tokens"]) == ("completed", "resp_2", 40)
    assert (first["max_output_tokens"], first["json_output"]) == (4096, False)
    # A model's opaque continuation state is never kept, only its size.
    assert "SEALED-STATE" not in json.dumps(run) and first["reply"]["opaque_bytes"] > 0

    kinds = [(s["kind"], s["status"]) for s in meta["steps"] if s["depth"] == 0]
    assert kinds == [("context", "ok"), ("model", "ok"), ("tool", "ok"), ("tool", "error"), ("model", "ok")]
    read = meta["steps"][next(i for i, s in enumerate(meta["steps"]) if s["kind"] == "tool")]
    assert read["detail"]["tool"] == "get_element" and read["data"]["call_id"] == "read"
    assert run["content"][read["data"]["result"]["$json"]]["element"]["name"] == "licenses"
    thinking = [s["id"] for s in meta["steps"] if s["kind"] == "model"]
    assert [first["span"], second["span"]] == thinking and meta["usage"]["model_calls"] == 2 and "calls" not in meta["usage"]
    # The assistant's own run row and the usage ledger share the ID.
    assert out["run_id"] == run["id"] == meta["calls"][0]["usage"].get("run_id", run["id"])
    with store.catalog_conn() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(model_calls)
                           .where(model_calls.c.run_id == run["id"])) == 2


def test_with_capture_off_a_run_keeps_its_shape_and_none_of_its_text():
    _, run = tool_turn(run_content=False)
    assert (run["content"], run["title"], run["content_state"]) == (None, None, "off")
    assert all(text not in json.dumps(run) for text in (QUESTION, REPLY, "licenses.status", "## Current user"))
    meta = run["meta"]
    assert meta["input"]["text"] == {"$text": meta["input"]["text"]["$text"], "chars": len(QUESTION)}
    assert (run["model_calls"], run["tool_calls"], run["execution_tokens"]) == (2, 2, 91)
    assert [m["role"] for m in meta["calls"][-1]["messages"]] == ["system", "user", "assistant", "tool", "tool"]


def test_a_turn_the_provider_refused_is_stored_as_failed_with_the_reason_in_its_content():
    fake = FakeChatModel([AuthenticationError("key rejected for tenant 42")])
    with ai.use(ai.Services(chat=fake)):
        out = assistant.chat([{"role": "user", "content": QUESTION}], STATUS, None, DEV)
    run = run_store.get(out["run_id"])
    assert (run["status"], run["error"], run["model_calls"]) == ("error", "AuthenticationError", 1)
    assert "tenant 42" not in json.dumps(run["meta"]) and "tenant 42" not in out["reply"]
    assert text_of(run, run["meta"]["error"]["message"]) == "key rejected for tenant 42"
    assert text_of(run, run["meta"]["calls"][0]["error"]["message"]) == "key rejected for tenant 42"


def recorded(work, **kwargs):
    with accounting.run("planner", author="j.doe") as meter:
        try:
            with runlog.record("answering", meter, user=DEV, input={"text": "q"}, **kwargs) as run:
                work(run)
        finally:
            run_id = meter.run_id
    return run_store.get(run_id)


def test_a_run_is_on_record_from_its_start_and_however_it_ends():
    seen = {}

    def stopped(run):
        seen["running"] = run_store.get(run.id)["status"]
        raise BudgetStop("stopped", "Stopped at your request.")

    def limited(run):
        raise BudgetStop("iterations", "The run reached its time limit.")

    def crashed(run):
        raise RuntimeError("connection string leaked")

    statuses = []
    for work, error in ((stopped, BudgetStop), (limited, BudgetStop), (crashed, RuntimeError)):
        with pytest.raises(error):
            recorded(work)
    runs = run_store.list_runs()["runs"]
    statuses = sorted((r["status"], r["error"]) for r in runs)
    assert seen["running"] == "running"
    assert statuses == [("error", "RuntimeError"), ("limit", "BudgetStop"), ("stopped", "BudgetStop")]
    crash = run_store.get(next(r["id"] for r in runs if r["status"] == "error"))
    assert "leaked" not in json.dumps(crash["meta"]) and crash["meta"]["error"]["type"] == "RuntimeError"
    # A run with no outcome set that ends normally completed.
    assert recorded(lambda run: None)["status"] == "ok"
    # One still running when the server stops is marked at the next start.
    with accounting.run("planner") as meter:
        run_store.start({"id": meter.run_id, "agent": "answering", "status": "running",
                         "started_at": run_store.timestamp(), "content_state": "captured"})
    assert run_store.interrupt() == 1 and run_store.get(meter.run_id)["status"] == "interrupted"


def test_a_run_inside_a_recorded_run_is_part_of_it():
    def outer(run):
        with accounting.run("planner") as meter, runlog.record("answering", meter, user=DEV) as inner:
            assert inner.id is None
            inner.finish("error")
        run.finish("ok", {"reply": "done"})
    assert recorded(outer)["status"] == "ok" and run_store.list_runs()["total"] == 1


def test_storing_a_run_never_fails_the_run(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(run_store, "start", broken)
    monkeypatch.setattr(run_store, "finish", broken)
    with ai.use(ai.Services(chat=FakeChatModel([ChatResponse(Message.from_text("assistant", REPLY))]))):
        out = assistant.chat([{"role": "user", "content": QUESTION}], STATUS, None, DEV)
    assert out["reply"] == REPLY and run_store.get(out["run_id"]) is None


def test_answers_carry_their_run_and_are_stored_with_what_they_returned():
    http = TestClient(app)
    answer = http.post("/api/ask", json={"domain": DOMAIN, "question": "How many licenses", "session": "verify-1"},
                       headers={"X-User": "m.chen", "X-Role": "viewer"}).json()
    run = run_store.get(answer["run_id"])
    assert {k: run[k] for k in ("agent", "status", "author", "role", "session_id", "model", "model_calls", "title")} == {
        "agent": "answering", "status": "ok", "author": "m.chen", "role": "viewer", "session_id": "verify-1",
        "model": None, "model_calls": 0, "title": "How many licenses"}
    meta = run["meta"]
    assert (meta["input"]["planner"], meta["input"]["target"], meta["output"]["planner"]) == ("auto", "published", "rules")
    assert text_of(run, meta["output"]["sql"]) == answer["sql"] and meta["output"]["row_count"] == answer["row_count"]
    assert run["content"][meta["output"]["rows"]["$json"]] == answer["rows"]
    assert meta["output"]["routing"]["chosen"] == "dataset:licenses"
    names = [s["name"] for s in meta["steps"]]
    assert names[0] == "Match verified queries" and names[-2:] == ["Compile", "Run SQL"]
    statement = meta["steps"][-1]["data"]["statements"][0]
    assert text_of(run, statement["sql"]) == answer["sql"] and statement["rows"] == answer["row_count"]
    assert "trace" not in answer

    # An answer that asks for something else answered nothing yet.
    refused = http.post("/api/ask", json={"domain": DOMAIN, "question": "How many licenses", "parameters": {"year": 2025},
                                          "session": "verify-1"}).json()
    assert refused["error"] and run_store.get(refused["run_id"])["status"] == "unanswered"
    assert [r["id"] for r in run_store.get(refused["run_id"])["session"]] == [answer["run_id"], refused["run_id"]]
    # A developer's inline trace is the same record, without the bodies.
    traced = http.post("/api/ask", json={"domain": DOMAIN, "question": "How many licenses", "trace": True}).json()
    assert [s["name"] for s in traced["trace"]["spans"]] == names and "data" not in traced["trace"]["spans"][-1]
    assert http.post("/api/ask", json={"question": "x", "session": "not a valid id"}).status_code == 422


def asked(**services):
    body = {"domain": DOMAIN, "question": "Terminated licenses in Pennsylvania", "planner": "rules"}
    with ai.use(ai.Services(**services)):
        answer = TestClient(app).post("/api/ask", json=body).json()
    return answer, run_store.get(answer["run_id"])


def test_an_answer_keeps_the_rows_the_person_saw_as_content_under_the_row_setting():
    answer, run = asked()
    output, cell = run["meta"]["output"], str(answer["rows"][0][0])
    assert answer["row_count"] > 2 and output["rows_kept"] == output["row_count"] == answer["row_count"]
    assert run["content"][output["rows"]["$json"]] == answer["rows"] and cell not in json.dumps(run["meta"])

    answer, run = asked(run_result_rows=2)
    output = run["meta"]["output"]
    assert (output["rows_kept"], output["row_count"]) == (2, answer["row_count"]) and len(answer["rows"]) > 2
    assert run["content"][output["rows"]["$json"]] == answer["rows"][:2]

    answer, run = asked(run_result_rows=0)
    assert "rows" not in run["meta"]["output"] and run["meta"]["output"]["rows_kept"] == 0
    assert cell not in json.dumps(run["content"]) and answer["rows"]

    answer, run = asked(run_content=False)
    output = run["meta"]["output"]
    assert run["content"] is None and output["rows_kept"] == answer["row_count"] and output["rows"]["bytes"] > 2
    assert cell not in json.dumps(run["meta"])


def test_a_result_too_large_to_keep_whole_keeps_its_leading_rows_as_a_table(monkeypatch):
    monkeypatch.setattr(runlog, "ROWS_LIMIT", 100)
    rows = [[n, "x" * 30] for n in range(10)]
    summary = runlog.answer_summary({"rows": rows, "row_count": 10, "columns": ["n", "text"]})
    assert summary["rows_kept"] == 2 and summary["rows"] == rows[:2]
    content = runlog.Content(True)
    sealed = content.seal(summary)
    assert content.bodies[sealed["rows"]["$json"]] == rows[:2] and sealed["rows_kept"] == 2
    # An answer without a result, such as a refusal, says nothing about rows.
    assert "rows_kept" not in runlog.answer_summary({"error": "No such dataset"})


def test_listing_filters_runs_and_totals_them():
    http = TestClient(app)
    for question, user in (("How many licenses", "j.doe"), ("How many producers", "r.kim")):
        http.post("/api/ask", json={"domain": DOMAIN, "question": question}, headers={"X-User": user, "X-Role": "developer"})
    tool_turn()
    everything = run_store.list_runs()
    assert everything["total"] == 3 and everything["authors"] == ["j.doe", "r.kim"]
    assert [r["agent"] for r in everything["runs"]] == ["assistant", "answering", "answering"]  # newest first
    assert "meta" not in everything["runs"][0]
    assert everything["stats"] == {**everything["stats"], "runs": 3, "failed": 0, "tokens": 91, "unpriced": 1}
    assert everything["stats"]["median_ms"] <= everything["stats"]["p95_ms"]
    assert run_store.list_runs(agent="answering", author="r.kim")["total"] == 1
    assert [r["title"] for r in run_store.list_runs(q="producers")["runs"]] == ["How many producers"]
    assert run_store.list_runs(q="100%")["total"] == 0 and run_store.list_runs(status="failed")["total"] == 0
    assert len(run_store.list_runs(limit=1, offset=1)["runs"]) == 1
    assert run_store.list_runs(since="2999-01-01T00:00:00.000Z")["total"] == 0


def test_pruning_drops_the_content_of_old_runs_and_keeps_the_runs():
    _, old = tool_turn()
    _, recent = tool_turn()
    with run_store._conn() as conn:
        conn.execute(run_store.runs.update().where(run_store.runs.c.id == old["id"]).values(started_at="2020-01-01T00:00:00.000Z"))
    assert run_store.prune(30) == 1 and run_store.prune(30) == 0
    pruned = run_store.get(old["id"])
    assert (pruned["content"], pruned["title"], pruned["content_state"]) == (None, None, "pruned")
    assert pruned["meta"]["calls"] and pruned["execution_tokens"] == 91
    assert run_store.get(recent["id"])["content"] and run_store.get(recent["id"])["title"] == QUESTION


def test_a_catalog_reset_clears_the_runs():
    tool_turn()
    seed.reset()
    assert run_store.list_runs()["total"] == 0


@pytest.mark.parametrize("value,runs,logs", [("", True, False), ("true", True, True), ("YES", True, True),
                                              ("false", False, False), ("0", False, False), (" Off ", False, False)])
def test_content_is_captured_unless_turned_off_and_logged_only_when_turned_on(value, runs, logs):
    settings = Settings.from_env({"IHUB_CAPTURE_CONTENT": value})
    assert (settings.run_content, settings.capture_content, settings.run_retention_days) == (runs, logs, None)


def test_retention_is_a_number_of_days_or_never_and_a_mistyped_setting_stops_startup():
    assert Settings.from_env({"IHUB_RUN_RETENTION_DAYS": "NEVER"}).run_retention_days is None
    assert Settings.from_env({"IHUB_RUN_RETENTION_DAYS": " 30 "}).run_retention_days == 30
    for key, value in (("IHUB_CAPTURE_CONTENT", "flase"), ("IHUB_RUN_RETENTION_DAYS", "0"),
                       ("IHUB_RUN_RETENTION_DAYS", "-3"), ("IHUB_RUN_RETENTION_DAYS", "a week")):
        with pytest.raises(ValueError, match=key):
            Settings.from_env({key: value})


def test_kept_result_rows_are_all_or_a_whole_number_and_a_mistyped_setting_stops_startup():
    assert Settings.from_env({}).run_result_rows is None and Settings.from_env({"IHUB_RUN_RESULT_ROWS": " "}).run_result_rows is None
    assert Settings.from_env({"IHUB_RUN_RESULT_ROWS": " 50 "}).run_result_rows == 50
    assert Settings.from_env({"IHUB_RUN_RESULT_ROWS": "0"}).run_result_rows == 0
    for value in ("all", "-1", "1.5"):
        with pytest.raises(ValueError, match="IHUB_RUN_RESULT_ROWS"):
            Settings.from_env({"IHUB_RUN_RESULT_ROWS": value})


def test_status_says_what_is_captured_and_for_how_long():
    http = TestClient(app)
    assert http.get("/api/status").json()["observability"] == {
        "capture_content": True, "retention_days": None, "result_rows": None}
    with ai.use(ai.Services(run_content=False, run_retention_days=14, run_result_rows=100)):
        assert http.get("/api/status").json()["observability"] == {
            "capture_content": False, "retention_days": 14, "result_rows": 100}
