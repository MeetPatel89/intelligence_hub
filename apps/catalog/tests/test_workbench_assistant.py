"""Exercise the authoring loop through the assistant HTTP boundary and tool calls."""

import json

import pytest

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import AuthenticationError, ChatResponse, InvalidRequestError, Message, RateLimitError, ToolCall, UnavailableError
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, assistant, retrieval, store
from ihub_semantic.model import Model


def call(name, **arguments):
    return ChatResponse(Message("assistant", tool_calls=(ToolCall("call", name, json.dumps(arguments)),)))


def reply(text):
    return ChatResponse(Message.from_text("assistant", text))


def turn(fake, text, **context):
    # With no app lifespan the middleware binds the injected services for this request.
    with ai.use(ai.Services(chat=fake)):
        res = TestClient(app).post("/api/assistant", json={
            "messages": [{"role": "user", "content": text}], **context})
    assert res.status_code == 200, res.text
    return res.json()


def test_workbench_is_required_context_and_never_silently_shortened(monkeypatch):
    wb = {"sql": "SELECT COUNT(*) FROM PRODUCER_LICENSES", "dialect": "tsql", "question": "How many licenses?"}
    fake = FakeChatModel([reply("Counting licenses.")])
    out = turn(fake, "Explain this query", workbench=wb, selection={"domain": "contracting"})
    assert "Query workbench" in out["context_sections"]
    system = fake.requests[0].messages[0].text
    section = json.loads(system.split("## Query workbench\n")[1].split("\n\n")[0])
    assert section == {"domain": "contracting", **wb}

    monkeypatch.setenv("ASSISTANT_INPUT_TOKEN_BUDGET", "10000")
    wb["sql"] += " /* " + " ".join(f"field_{i}" for i in range(7000)) + " */"
    fake = FakeChatModel()
    blocked = turn(fake, "Explain", workbench=wb)
    assert blocked["context_budget"]["blocked"] and "Query workbench" in blocked["context_sections"]
    assert not fake.requests


def test_empty_catalog_can_propose_a_first_domain_even_when_source_is_unavailable(monkeypatch):
    monkeypatch.setattr(store, "published_model", lambda: Model(version=0))

    def unavailable():
        raise ValueError("private connection detail")

    monkeypatch.setattr(retrieval, "source_schema", unavailable)
    fake = FakeChatModel([
        call("propose_change", kind="domain", element_id="permits",
             edits=[{"op": "create", "value": {"name": "permits", "label": "Permits"}}],
             evidence=["The user named the domain Permits."], needs_confirmation_by="business_owner"),
        reply("Proposed the Permits domain.")])
    out = turn(fake, "Create a domain called Permits", workbench={"sql": "", "dialect": "tsql"})
    assert "Empty catalog" in out["context_sections"]
    assert "There is no domain" in fake.requests[0].messages[0].text
    assert [p["status"] for p in out["proposals"]] == ["pending"]
    assert store.get_model(out["change_set_id"]).get("domain", "permits")["label"] == "Permits"
    assert "private connection detail" not in json.dumps(out)


WB = {"sql": "SELECT TOP (4) a.APPOINTMENT_ID FROM dbo.PRODUCER_APPOINTMENTS AS a WHERE a.STATUS = 'A'",
      "dialect": "tsql", "question": "Which appointments are active?"}
DOMAIN = {"domain": "contracting"}


def test_parse_and_apply_workbench_options_against_successive_drafts():
    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            assert not result["errors"]
            finding = next(f for f in result["findings"] if f["kind"] in ("dataset", "filter") and f["options"])
            opt = finding["options"][0]
            assert set(opt) == {"label", "index", "needs_confirmation_by"}
            assert "detail" in finding and "evidence" in finding and finding["spans"]
            return call("apply_extraction_option", finding_id=finding["id"], title=finding["title"],
                        option_index=opt["index"], option={"proposals": ["untrusted body"]})
        assert result["proposals"], result
        if len(store.list_proposals(result["change_set_id"])) == 1:
            return call("parse_reference_query")
        return reply("Proposed the dataset and population filter.")

    out = turn(FakeChatModel(respond), "Draft the dataset and its population filter", workbench=WB, selection=DOMAIN)
    assert len(out["proposals"]) == 2
    ds, filtered = out["proposals"]
    assert ds["after"]["domain"] == "contracting" and ds["needs_confirmation_by"] == "developer"
    assert filtered["needs_confirmation_by"] == "business_owner"
    for p in out["proposals"]:
        assert p["status"] == "pending" and p["channel"] == "assistant"
        assert f"Reference query: {WB['question']}" in p["evidence"]
        assert any(e.startswith("SQL: ") for e in p["evidence"])
    assert store.published_model().dataset(ds["element_id"]) is None


def test_explicit_sql_and_source_dialect_work_without_a_workbench(monkeypatch):
    from ihub_semantic.sources import AzureSqlSource
    monkeypatch.setattr(assistant, "active_source", lambda: AzureSqlSource())
    fake = FakeChatModel([call("parse_reference_query", sql=WB["sql"]), reply("Parsed T-SQL.")])
    out = turn(fake, "Inspect this source query", selection=DOMAIN)
    parsed = out["tool_log"][0]["result"]
    assert parsed["dialect"] == "tsql" and parsed["domain"] == "contracting" and not parsed["errors"]
    assert any(f["title"] == "PRODUCER_APPOINTMENTS is not published yet" for f in parsed["findings"])


def test_apply_refuses_stale_finding_title_index_and_explain_writes():
    parsed = turn(FakeChatModel([call("parse_reference_query"), reply("Parsed.")]), "Inspect", workbench=WB, selection=DOMAIN)
    save = next(f for f in parsed["tool_log"][0]["result"]["findings"] if f["kind"] == "save")
    args = {"finding_id": save["id"], "title": save["title"], "option_index": 0}
    for current, overrides, text, expected in [
        (WB, {}, "Explain this", "read-only"),
        (WB, {"title": "different title"}, "Save it", "Stale finding"),
        (WB, {"finding_id": "unknown"}, "Save it", "Stale finding"),
        (WB, {"option_index": -1}, "Save it", "option index"),
        ({**WB, "question": "A different query purpose"}, {}, "Save it", "Stale finding"),
    ]:
        fake = FakeChatModel([call("apply_extraction_option", **(args | overrides)), reply("No proposal.")])
        out = turn(fake, text, workbench=current, selection=DOMAIN)
        assert expected in out["tool_log"][0]["result"]["error"]
        assert not out["change_set_id"] and not out["proposals"]


def test_discovery_tools_list_and_describe_without_exposing_source_rows():
    fake = FakeChatModel([call("list_source_tables"), call("describe_table", table="producer_licenses"),
                          call("describe_table", table="unknown"), reply("Inspected the source.")])
    out = turn(fake, "Explain the source tables")
    tables, details, missing = [entry["result"] for entry in out["tool_log"]]
    assert any(t["dataset"] == "licenses" and t["row_count"] for t in tables["tables"])
    assert all(t["row_count_estimated"] is False for t in tables["tables"])  # SQLite counts exactly
    assert details["dataset"] == "licenses" and details["name"] == "PRODUCER_LICENSES" and details["row_count"]
    assert any(c["pk"] for c in details["columns"])
    assert "foreign_keys" in details and "rows" not in details
    assert "Unknown source table" in missing["error"]


@pytest.mark.parametrize("error, category", [
    (AuthenticationError, "authentication"), (RateLimitError, "rate limit"),
    (InvalidRequestError, "rejected the request"), (UnavailableError, "unreachable"),
])
def test_provider_failure_is_categorized_and_detail_stays_in_log(error, category, caplog):
    fake = FakeChatModel([error("private provider detail")])
    out = turn(fake, "Explain this", workbench=WB)
    assert category in out["reply"] and "private provider detail" not in json.dumps(out)
    assert "private provider detail" in caplog.text


def test_compound_extraction_option_rolls_back_on_a_later_error():
    before = store.list_change_sets()
    option = {"proposals": [
        {"kind": "domain", "element_id": "permits", "after": {"name": "permits", "label": "Permits"}},
        {"kind": "dataset", "element_id": "bad", "after": {"name": "bad"}}]}
    response = TestClient(app).post("/api/extract/apply", json={"option": option})
    assert response.status_code == 400
    assert store.list_change_sets() == before


def test_count_findings_explain_star_nulls_and_other_aggregates():
    from ihub_semantic.db import run_source_query

    wb = {"sql": """SELECT COUNT(*), COUNT(l.TERMINATION_DATE), COUNT(l.AGENT_AGENCY_LIC_ID_C),
                           COUNT(DISTINCT l.LIC_JURIS_ID_C), SUM(1), AVG(1)
                    FROM PRODUCER_LICENSES l WHERE l.LIC_STATUS = 'A'""", "dialect": "sqlite"}
    out = turn(FakeChatModel([call("parse_reference_query"), reply("Explained the counts.")]),
               "Explain the counts", workbench=wb)
    findings = {f["title"]: f for f in out["tool_log"][0]["result"]["findings"] if f["kind"] == "measure"}
    total, present = run_source_query("SELECT COUNT(*), COUNT(TERMINATION_DATE) FROM PRODUCER_LICENSES")["rows"][0]
    assert 0 < present < total
    star = findings["Aggregate COUNT(*)"]
    assert "counting Licenses dataset rows" in star["detail"] and str(total) in star["evidence"][0]
    nullable = findings["Aggregate COUNT(l.TERMINATION_DATE)"]
    assert "excludes NULL" in nullable["detail"] and f"{total - present} of {total}" in nullable["evidence"][0]
    assert f"0 of {total}" in findings["Aggregate COUNT(l.AGENT_AGENCY_LIC_ID_C)"]["evidence"][0]
    for name in ("COUNT(DISTINCT l.LIC_JURIS_ID_C)", "SUM(1)", "AVG(1)"):
        assert "kept only with the saved reference query" in findings["Aggregate " + name]["detail"]
    assert "fan-out" in findings["Aggregate COUNT(DISTINCT l.LIC_JURIS_ID_C)"]["detail"]


def test_concurrent_draft_edit_invalidates_a_previously_parsed_option():
    cs = store.create_change_set("Check concurrent edits", "j.doe")["id"]
    wb = {"sql": "SELECT l.LIC_STATUS FROM PRODUCER_LICENSES l WHERE l.LIC_STATUS = 'A'", "dialect": "sqlite"}

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            f = next(f for f in result["findings"] if f["kind"] == "filter")
            ds = store.get_model(cs).dataset("licenses")
            store.add_proposal(cs, "dataset", "licenses", after={**ds, "filter": {"sql": "LIC_STATUS = 'T'"}})
            return call("apply_extraction_option", finding_id=f["id"], title=f["title"], option_index=0)
        assert "Stale finding" in result["error"]
        return reply("The dataset filter changed. Review the new findings.")

    out = turn(FakeChatModel(respond), "Apply the filter", workbench=wb, cs_id=cs)
    assert not out["proposals"] and len(store.list_proposals(cs)) == 1
    assert store.get_model(cs).dataset("licenses")["filter"] == {"sql": "LIC_STATUS = 'T'", "dialects": []}


def test_offline_ask_about_a_finding_beyond_first_page():
    counts = [f"COUNT(*) AS n{i}" for i in range(40)] + ["COUNT(TERMINATION_DATE) AS dated"]
    wb = {"sql": "SELECT " + ", ".join(counts) + " FROM PRODUCER_LICENSES", "dialect": "sqlite"}
    title = "Aggregate COUNT(TERMINATION_DATE)"
    parsed = turn(FakeChatModel([call("parse_reference_query"), reply("Parsed.")]), "Inspect", workbench=wb)
    first = parsed["tool_log"][0]["result"]
    assert first["next_offset"] and title not in {f["title"] for f in first["findings"]}
    out = turn(None, f"Explain the finding “{title}” in my query.", workbench=wb)
    assert not out["llm"] and title in out["reply"] and "empty (NULL)" in out["reply"]
