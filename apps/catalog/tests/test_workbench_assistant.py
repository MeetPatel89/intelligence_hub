"""Exercise the authoring loop through the assistant HTTP boundary and tool calls."""

import json

import pytest

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import AuthenticationError, ChatResponse, InvalidRequestError, Message, RateLimitError, ToolCall, UnavailableError
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, assistant, retrieval, store
from ihub_semantic.extract import apply_option, extract
from ihub_semantic.model import Model
from ihub_semantic.validation import validate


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
            assert type(finding["id"]) is int  # a number the server gave it, nothing to copy wrongly
            return call("apply_extraction_option", finding_id=finding["id"], option_index=opt["index"],
                        title="a title is not asked for", option={"proposals": ["untrusted body"]})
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


def reads(monkeypatch):
    """Count how often the assistant reads a query, each of which measures its joins on the source."""
    made = []

    def counted(*args, **kwargs):
        made.append(kwargs.get("sql", args[0] if args else None))
        return extract(*args, **kwargs)

    monkeypatch.setattr(assistant, "extract", counted)
    return made


def after_parse(choose, done="Done."):
    """A model that reads the query, answers its findings with `choose(result)` once, then replies."""
    state = {}

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "parsed" not in state:
            state["parsed"] = result
            return choose(result)
        state["answer"] = result
        return reply(done)

    fake = FakeChatModel(respond)
    fake.state = state
    return fake


def test_apply_says_which_number_or_option_is_wrong_and_explain_mode_never_writes(monkeypatch):
    made = reads(monkeypatch)
    for overrides, expected in [
        ({"finding_id": 99}, "There is no finding 99: the findings with options are "),
        ({"finding_id": "f3-d26c71911a0d"}, "There is no finding f3-d26c71911a0d: "),  # an ID as an extraction writes it
        ({"finding_id": None}, "There is no finding (not a number): "),
        ({"option_index": -1}, "Unknown option index for finding "),
    ]:
        def choose(result, overrides=overrides):
            save = next(f for f in result["findings"] if f["kind"] == "save")
            return call("apply_extraction_option", **({"finding_id": save["id"], "option_index": 0} | overrides))

        made.clear()
        out = turn(after_parse(choose), "Save it", workbench=WB, selection=DOMAIN)
        refused = out["tool_log"][1]["result"]
        assert expected in refused["error"] and refused["error"].endswith("Nothing was staged.")
        # The refusal carries the findings to choose from, and was made from what the parse read.
        assert [f["id"] for f in refused["findings"]] and len(made) == 1
        assert not out["change_set_id"] and not out["proposals"]
    fake = FakeChatModel([call("apply_extraction_option", finding_id=1, option_index=0), reply("No proposal.")])
    out = turn(fake, "Explain this", workbench=WB, selection=DOMAIN)
    assert "read-only" in out["tool_log"][0]["result"]["error"] and not out["proposals"]


def test_a_number_means_a_finding_only_in_the_turn_that_read_it(monkeypatch):
    """An earlier turn's numbers were of a draft that may have changed since, so a turn that stages without
    reading is given the findings instead, and chooses from them."""
    made = reads(monkeypatch)

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("apply_extraction_option", finding_id=1, option_index=0)
        result = json.loads(last.text)
        if "error" in result:
            assert "none was read in this turn" in result["error"] and "Nothing was staged" in result["error"]
            save = next(f for f in result["findings"] if f["title"] == "Save this query")
            return call("apply_extraction_option", finding_id=save["id"], option_index=0)
        assert [s["title"] for s in result["staged"]] == ["Save this query"]
        return reply("Saved the query.")

    out = turn(FakeChatModel(respond), "Save it", workbench=LICENSES_WB)
    assert [p["kind"] for p in out["proposals"]] == ["verified_query"]
    assert len(made) == 2  # the reading the refusal made, and what remains once the query is saved


def test_a_dialect_is_read_as_people_name_it_and_an_unknown_one_says_what_to_do(monkeypatch):
    from ihub_semantic.sources import AzureSqlSource
    monkeypatch.setattr(assistant, "active_source", lambda: AzureSqlSource())
    fake = FakeChatModel([call("parse_reference_query", sql=WB["sql"], dialect="SQL Server"),
                          call("parse_reference_query", sql=WB["sql"], dialect="klingon"), reply("Parsed.")])
    out = turn(fake, "Inspect this source query", selection=DOMAIN)
    named, unknown = [entry["result"] for entry in out["tool_log"]]
    assert named["dialect"] == "tsql" and not named["errors"] and named["findings"]
    assert "Unknown SQL dialect “klingon”" in unknown["error"] and "Leave dialect out" in unknown["error"]
    assert "(tsql)" in unknown["error"]


LICENSES_WB = {"sql": "SELECT l.LIC_STATUS FROM PRODUCER_LICENSES l JOIN PRODUCERS p ON p.PRODUCER_USERID_C = "
                      "l.PRODUCER_USERID_C WHERE l.LIC_STATUS = 'A'", "dialect": "sqlite",
               "question": "Which licenses are active?"}


def test_several_options_are_staged_in_one_call_which_answers_with_what_remains(monkeypatch):
    seen = {}
    made = reads(monkeypatch)

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            open_findings = [f for f in result["findings"] if f["options"]]
            seen["parsed"], seen["all"] = open_findings, result["findings"]
            assert len(open_findings) >= 2 and [f["id"] for f in result["findings"]] == list(range(1, len(result["findings"]) + 1))
            return call("apply_extraction_option", options=[
                {"finding_id": f["id"], "option_index": 0} for f in open_findings[:2]])
        seen["staged"] = result
        return reply("Staged both.")

    fake = FakeChatModel(respond)
    out = turn(fake, "Stage what this query needs", workbench=LICENSES_WB)
    staged, first, second = seen["staged"], *seen["parsed"][:2]
    assert len(fake.requests) == 3  # one parse, one call that stages both, the reply: no parse in between
    assert [(s["finding_id"], s["title"]) for s in staged["staged"]] == [(f["id"], f["title"]) for f in (first, second)]
    # The query was read at the parse and once more for what remains: staging read nothing, because the draft
    # stood where the parse left it.
    assert len(made) == 2
    assert staged["proposals"] == [p for s in staged["staged"] for p in s["proposals"]] and len(out["proposals"]) >= 2
    assert all(p["channel"] == "assistant" and p["status"] == "pending" for p in out["proposals"])
    # What remains is read against the draft that now holds both: neither staged finding offers its option again
    # under the number it had. A finding that is the same keeps its number, and one that changed has a number
    # no finding of this turn had before.
    remaining = staged["remaining"]
    assert remaining["more"] == 0 and not {first["id"], second["id"]} & {f["id"] for f in remaining["findings"]}
    before = {f["id"]: f["title"] for f in seen["all"]}
    assert all(before[f["id"]] == f["title"] if f["id"] in before else f["id"] > len(before) for f in remaining["findings"])
    assert all(set(f) == {"id", "title", "severity", "options"} for f in remaining["findings"])
    assert len(json.dumps(staged)) <= 6000


def test_one_bad_choice_refuses_the_whole_call_before_anything_is_written():
    for build, expected in [
        (lambda good, second: [good, {"finding_id": 99, "option_index": 0}], "There is no finding 99"),
        (lambda good, second: [good, {"finding_id": second["id"], "option_index": 9}], "Unknown option index"),
        (lambda good, second: [good, good], "Choose one option"),
        (lambda good, second: [], "1 to 8 choices"),
        (lambda good, second: [good] * 9, "1 to 8 choices"),
    ]:
        def choose(result, build=build):
            first, second = [f for f in result["findings"] if f["options"]][:2]
            return call("apply_extraction_option", options=build({"finding_id": first["id"], "option_index": 0}, second))

        out = turn(after_parse(choose, "Nothing staged."), "Stage them", workbench=LICENSES_WB)
        assert expected in out["tool_log"][1]["result"]["error"]
        assert not out["change_set_id"] and not out["proposals"]


def test_a_further_page_and_the_same_query_again_are_what_was_read(monkeypatch):
    made = reads(monkeypatch)
    counts = [f"COUNT(*) AS n{i}" for i in range(40)] + ["COUNT(TERMINATION_DATE) AS dated"]
    wb = {"sql": "SELECT " + ", ".join(counts) + " FROM PRODUCER_LICENSES", "dialect": "sqlite"}
    pages = []

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        pages.append(json.loads(last.text))
        if pages[-1]["next_offset"]:
            return call("parse_reference_query", offset=pages[-1]["next_offset"])
        if len(pages) < 4:
            return call("parse_reference_query", title="Aggregate COUNT(TERMINATION_DATE)")
        return reply("Read.")

    turn(FakeChatModel(respond), "Inspect", workbench=wb)
    numbers = [f["id"] for page in pages[:-1] for f in page["findings"]]
    assert len(pages) >= 3 and numbers[:pages[0]["total"]] == list(range(1, pages[0]["total"] + 1))
    assert [f["title"] for f in pages[-1]["findings"]] == ["Aggregate COUNT(TERMINATION_DATE)"]
    assert pages[-1]["findings"][0]["id"] in numbers and len(made) == 1


def test_a_profile_that_failed_at_the_parse_does_not_make_its_findings_stale(monkeypatch):
    from ihub_semantic import extract as extraction
    from ihub_semantic.db import QueryRejected
    measure = extraction.dataset_match_stats
    state = {"fail": True}

    def flaky(*args, **kwargs):
        if state["fail"]:
            raise QueryRejected("The source did not answer in time")
        return measure(*args, **kwargs)

    monkeypatch.setattr(extraction, "dataset_match_stats", flaky)

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            titles = [f["title"] for f in result["findings"]]
            save = next(f for f in result["findings"] if f["kind"] == "save")
            assert titles.index("Could not profile the join") < titles.index(save["title"])
            state["fail"] = False  # the source answers again: the warning goes, and the findings after it move up
            return call("apply_extraction_option", finding_id=save["id"], option_index=0)
        assert result.get("proposals"), result
        return reply("Saved the query.")

    out = turn(FakeChatModel(respond), "Save this query", workbench=LICENSES_WB)
    assert [p["kind"] for p in out["proposals"]] == ["verified_query"]


def test_a_query_written_in_the_chat_is_what_the_tools_read_when_given_none():
    asked = "help me save this\n" + LICENSES_WB["sql"]

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            assert not result["errors"] and result["dialect"] == "sqlite"
            save = next(f for f in result["findings"] if f["kind"] == "save")
            return call("apply_extraction_option", finding_id=save["id"], option_index=0)
        return reply("Saved the query.")

    fake = FakeChatModel(respond)
    out = turn(fake, asked)
    assert "Named in your SQL dataset:licenses" in out["context_sections"] and "Query workbench" not in out["context_sections"]
    assert "Named in your SQL dataset:licenses" in fake.requests[0].messages[0].text
    assert [p["kind"] for p in out["proposals"]] == ["verified_query"]
    assert out["proposals"][0]["after"]["sql"] == LICENSES_WB["sql"]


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
    response = TestClient(app).post("/api/extract/apply", json={
        "draft_revision": store.draft_revision(None), "choices": [{"option": option}]})
    assert response.status_code == 400
    assert store.list_change_sets() == before


def test_the_sql_page_stages_its_choices_in_one_request_onto_the_draft_they_were_read_from():
    client = TestClient(app)
    found = client.post("/api/extract", json={**LICENSES_WB, "domain": "contracting"}).json()
    revision = found["draft_revision"]
    options = [f["options"][0] for f in found["findings"] if f["options"]]
    assert revision == store.draft_revision(None) and len(options) > 1
    apply = "/api/extract/apply"
    # The revision the findings came with is required, and so is something to stage.
    assert client.post(apply, json={"choices": [{"option": options[0]}]}).status_code == 422
    assert client.post(apply, json={"draft_revision": revision, "choices": []}).status_code == 422

    # One choice that cannot be staged: none of them is, and the answer says which it was.
    before = store.list_change_sets()
    broken = {"label": "A broken option", "proposals": [{"kind": "dataset", "element_id": "bad", "after": {"name": "bad"}}]}
    refused = client.post(apply, json={"draft_revision": revision, "choices": [{"option": options[0]}, {"option": broken}]})
    assert refused.status_code == 400 and "“A broken option” could not be staged, so nothing was" in refused.json()["detail"]
    assert store.list_change_sets() == before

    # A write to another change set leaves this draft what it was: every choice is staged, in one change set.
    other = store.create_change_set("Someone else's work", "a.lee")["id"]
    producers = store.get_model(other).dataset("producers")
    store.add_proposal(other, "dataset", "producers", after={**producers, "description": "Edited meanwhile"}, author="a.lee")
    staged = client.post(apply, json={"draft_revision": revision, "choices": [
        {"option": option, "evidence": ["Reference query: licenses"]} for option in options]})
    assert staged.status_code == 200, staged.text
    cs, proposals = staged.json()["change_set_id"], staged.json()["proposals"]
    assert proposals and {p["change_set_id"] for p in proposals} == {cs} and len(store.list_proposals(cs)) == len(proposals)
    assert all("Reference query: licenses" in p["evidence"] for p in proposals)

    # The draft has moved on from what those findings were read from: nothing more is staged.
    again = client.post(apply, json={"cs_id": cs, "draft_revision": revision, "choices": [{"option": options[0]}]})
    assert again.status_code == 409 and "The draft changed after these suggestions were read" in again.json()["detail"]
    assert len(store.list_proposals(cs)) == len(proposals)
    fresh = client.post("/api/extract", json={**LICENSES_WB, "domain": "contracting", "cs_id": cs}).json()
    assert fresh["draft_revision"] == store.draft_revision(cs) != revision


def test_two_choices_that_create_the_same_element_are_staged_together():
    domain = {"kind": "domain", "element_id": "permits", "base": None, "after": {"name": "permits", "label": "Permits"}}
    dataset = {"kind": "dataset", "element_id": "permit_types", "base": None, "after": {
        **store.published_model().dataset("licenses"), "name": "permit_types", "domain": "permits", "label": "Permit types"}}
    first = {"label": "Create the domain", "proposals": [domain]}
    second = {"label": "Create the domain and its dataset", "proposals": [domain, dataset]}
    response = TestClient(app).post("/api/extract/apply", json={
        "draft_revision": store.draft_revision(None), "choices": [{"option": first}, {"option": second}]})
    assert response.status_code == 200, response.text
    out = response.json()
    assert [(p["kind"], p["element_id"]) for p in out["proposals"]][:2] == [("domain", "permits"), ("dataset", "permit_types")]
    assert [p["kind"] for p in out["proposals"]].count("domain") == 1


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


def test_a_draft_edit_that_changes_a_finding_refuses_it_and_says_what_it_is_now(monkeypatch):
    made = reads(monkeypatch)
    cs = store.create_change_set("Check concurrent edits", "j.doe")["id"]
    wb = {"sql": "SELECT l.LIC_STATUS FROM PRODUCER_LICENSES l WHERE l.LIC_STATUS = 'A'", "dialect": "sqlite"}

    def choose(result):
        f = next(f for f in result["findings"] if f["kind"] == "filter")
        ds = store.get_model(cs).dataset("licenses")
        store.add_proposal(cs, "dataset", "licenses", after={**ds, "filter": {"sql": "LIC_STATUS = 'T'"}})
        return call("apply_extraction_option", finding_id=f["id"], option_index=0)

    fake = after_parse(choose, "The dataset filter changed. Review the new findings.")
    out = turn(fake, "Apply the filter", workbench=wb, cs_id=cs)
    chosen = next(f for f in fake.state["parsed"]["findings"] if f["kind"] == "filter")
    refused = fake.state["answer"]
    assert f"Finding {chosen['id']} “{chosen['title']}”" in refused["error"] and "the draft changed" in refused["error"]
    assert "Stale" not in refused["error"] and refused["error"].endswith("Nothing was staged.")
    # The findings of the draft as it is now come with the refusal: the one that was chosen is not among them
    # under its number, and no parse is needed to choose again.
    assert chosen["id"] not in [f["id"] for f in refused["findings"]] and len(made) == 2
    assert not out["proposals"] and len(store.list_proposals(cs)) == 1
    assert store.get_model(cs).dataset("licenses")["filter"] == {"sql": "LIC_STATUS = 'T'", "dialects": []}


def test_a_write_to_another_change_set_costs_no_reading(monkeypatch):
    made = reads(monkeypatch)
    cs = store.create_change_set("Check edits elsewhere", "j.doe")["id"]

    def choose(result):
        save = next(f for f in result["findings"] if f["kind"] == "save")
        other = store.create_change_set("Someone else's work", "a.lee")["id"]
        ds = store.get_model(other).dataset("producers")
        store.add_proposal(other, "dataset", "producers", after={**ds, "description": "Edited meanwhile"}, author="a.lee")
        return call("apply_extraction_option", finding_id=save["id"], option_index=0)

    fake = after_parse(choose, "Saved the query.")
    out = turn(fake, "Save it", workbench=LICENSES_WB, cs_id=cs)
    assert [p["kind"] for p in out["proposals"]] == ["verified_query"] and "error" not in fake.state["answer"]
    # The draft holds what it held, so the finding is staged as it was read: one reading, and one for what remains.
    assert len(made) == 2


def test_a_draft_edit_elsewhere_does_not_refuse_a_finding_that_is_still_the_same(monkeypatch):
    made = reads(monkeypatch)
    cs = store.create_change_set("Check edits elsewhere", "j.doe")["id"]

    def choose(result):
        save = next(f for f in result["findings"] if f["kind"] == "save")
        ds = store.get_model(cs).dataset("producers")
        store.add_proposal(cs, "dataset", "producers", after={**ds, "description": "Edited meanwhile"}, author="a.lee")
        return call("apply_extraction_option", finding_id=save["id"], option_index=0)

    fake = after_parse(choose, "Saved the query.")
    out = turn(fake, "Save it", workbench=LICENSES_WB, cs_id=cs)
    assert [p["kind"] for p in out["proposals"]] == ["verified_query"] and "error" not in fake.state["answer"]
    # This draft was written, so the query was read again before staging, and once for what remains.
    assert len(made) == 3


def test_offline_ask_about_a_finding_beyond_first_page():
    counts = [f"COUNT(*) AS n{i}" for i in range(40)] + ["COUNT(TERMINATION_DATE) AS dated"]
    wb = {"sql": "SELECT " + ", ".join(counts) + " FROM PRODUCER_LICENSES", "dialect": "sqlite"}
    title = "Aggregate COUNT(TERMINATION_DATE)"
    parsed = turn(FakeChatModel([call("parse_reference_query"), reply("Parsed.")]), "Inspect", workbench=wb)
    first = parsed["tool_log"][0]["result"]
    assert first["next_offset"] and title not in {f["title"] for f in first["findings"]}
    out = turn(None, f"Explain the finding “{title}” in my query.", workbench=wb)
    assert not out["llm"] and title in out["reply"] and "empty (NULL)" in out["reply"]


FOUR_TABLES = """help me add this relationship in catalog
select c.PROMPT_BUS_CODE, a.LICENSE_NUMBER, d.ProductLine from PRODUCER_LICENSES a
join PRODUCERS b on a.PRODUCER_USERID_C = b.PRODUCER_USERID_C
join PRODUCER_LOA c on a.AGENT_AGENCY_LIC_ID_C = c.AGENT_AGENCY_LIC_ID_C
join RegEd_LOA_Codes_Licenses d on c.PROMPT_BUS_CODE = d.RegEd_LOA_Codes and a.LIC_JURIS_ID_C = d.State
 and d.Producer_Type = case when b.HOME_STATE = 'PA' then 'Agent' when b.HOME_STATE = 'OH' then 'Agency' end"""


def test_a_join_keyed_by_three_tables_and_a_calculated_value_is_staged_as_fields_and_relationships():
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    for table in ("PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"):
        found = extract(f'SELECT * FROM "{table}"', store.get_model(cs))
        apply_option(cs, next(f for f in found["findings"] if f["options"])["options"][0], ["Onboarding"], "j.doe")
    seen = {}

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            seen["findings"] = result["findings"]
            keyed = next(f for f in result["findings"] if "takes its key from" in f["title"])
            return call("apply_extraction_option", finding_id=keyed["id"], option_index=0)
        return reply("Staged the calculated field, the lookup fields and the relationship.")

    fake = FakeChatModel(respond)
    out = turn(fake, FOUR_TABLES, cs_id=cs, selection={"kind": "domain", "id": "producer_licensing", "domain": "producer_licensing"})
    # The assistant is told what a lookup is, and the query is not one that needs reviewed SQL.
    assert "or a `lookup`" in fake.requests[0].messages[0].text
    assert not any("depends on" in f["title"] for f in seen["findings"])
    assert next(f for f in seen["findings"] if f["kind"] == "save")["severity"] == "info"
    staged = [(p["kind"], p["element_id"]) for p in out["proposals"]]
    assert [kind for kind, _ in staged] == ["dataset", "relationship", "dataset", "relationship"]
    assert "verified_query" not in dict(staged) and staged[0] == ("dataset", "producers")
    draft = store.get_model(cs)
    home = draft.dataset(staged[2][1])
    assert [f["lookup"]["field"] for f in home["fields"] if f.get("lookup")] == ["state", "producer_type"]
    assert draft.field("producers", "producer_type")["expression"]["sql"].startswith("CASE WHEN HOME_STATE = 'PA'")


def test_a_join_and_the_lookup_that_follows_it_are_staged_in_one_call_in_either_order():
    """The relationship of the license join and the join keyed through it both write that relationship."""
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    for table in ("PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"):
        found = extract(f'SELECT * FROM "{table}"', store.get_model(cs))
        apply_option(cs, next(f for f in found["findings"] if f["options"])["options"][0], ["Onboarding"], "j.doe")

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "findings" in result:
            keyed = next(f for f in result["findings"] if "takes its key from" in f["title"])
            license_join = next(f for f in result["findings"] if f["title"].startswith("New relationship: Licenses → Producer Loa"))
            # The join keyed through the license first, then the license join itself.
            return call("apply_extraction_option", options=[
                {"finding_id": f["id"], "option_index": 0} for f in (keyed, license_join)])
        assert "error" not in result, result
        return reply("Staged both.")

    out = turn(FakeChatModel(respond), FOUR_TABLES, cs_id=cs,
               selection={"kind": "domain", "id": "producer_licensing", "domain": "producer_licensing"})
    staged = out["tool_log"][-1]["result"]
    # Written in the order of the findings: the license join makes the relationship, and the keyed join, which
    # needs the same one, adds the rest.
    assert [s["title"].split(" ")[0] for s in staged["staged"]] == ["New", "Join"]
    made = [(p["kind"], p["element_id"]) for p in out["proposals"]]
    assert made.count(("relationship", "producer_loa_to_licenses")) == 1 and len(made) == 4
    draft = store.get_model(cs)
    assert draft.relationship("producer_loa_to_licenses")["cardinality"] == "many_to_one"
    assert not [i for i in validate(draft, data=False) if i["level"] == "error"]


def test_a_finding_that_staging_changed_has_a_new_number_and_its_old_one_says_so():
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    for table in ("PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"):
        found = extract(f'SELECT * FROM "{table}"', store.get_model(cs))
        apply_option(cs, next(f for f in found["findings"] if f["options"])["options"][0], ["Onboarding"], "j.doe")
    seen = {}

    def respond(request):
        last = request.messages[-1]
        if last.role == "user":
            return call("parse_reference_query")
        result = json.loads(last.text)
        if "keyed" not in seen:
            seen["all"] = {f["id"]: f["title"] for f in result["findings"]}
            seen["keyed"] = next(f for f in result["findings"] if "takes its key from" in f["title"])
            license_join = next(f for f in result["findings"] if f["title"].startswith("New relationship: Licenses → Producer Loa"))
            return call("apply_extraction_option", finding_id=license_join["id"], option_index=0)
        if "remaining" in result and "now" not in seen:
            seen["now"] = next(f for f in result["remaining"]["findings"] if f["title"] == seen["keyed"]["title"])
            # The number read before the license join was staged: the finding no longer writes that relationship.
            return call("apply_extraction_option", finding_id=seen["keyed"]["id"], option_index=0)
        if "error" in result:
            seen["refused"] = result["error"]
            return call("apply_extraction_option", finding_id=seen["now"]["id"], option_index=0)
        return reply("Staged both.")

    out = turn(FakeChatModel(respond), FOUR_TABLES, cs_id=cs,
               selection={"kind": "domain", "id": "producer_licensing", "domain": "producer_licensing"})
    was, now = seen["keyed"]["id"], seen["now"]["id"]
    assert now not in seen["all"] and now > len(seen["all"])
    assert f"Finding {was} “{seen['keyed']['title']}” changed after it was read" in seen["refused"]
    assert f"It is now finding {now}. It would have written " in seen["refused"]
    assert "relationship producer_loa_to_licenses" in seen["refused"].split("it now writes")[0]
    assert "relationship producer_loa_to_licenses" not in seen["refused"].split("it now writes")[1]
    made = [(p["kind"], p["element_id"]) for p in out["proposals"]]
    assert made.count(("relationship", "producer_loa_to_licenses")) == 1 and len(made) == 4
    assert not [i for i in validate(store.get_model(cs), data=False) if i["level"] == "error"]
