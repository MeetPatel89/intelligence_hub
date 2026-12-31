"""A run of an investigation: what its agent may read, what its answer is checked against, and how it can end
(`ihub_semantic.investigation.run`). The chat model is scripted, and the team's files are put in use directly."""
from dataclasses import replace
import json
import threading

import pytest

from catalog_api import checking
from ihub_assets import read
from ihub_assets.testing import Repository
from ihub_core import (AuthenticationError, ChatCapabilities, ChatResponse, Message, ModelProfile, RateLimitError, ToolCall,
                       UnavailableError, Usage)
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, asset_store, progress, run_store, seed, store
from ihub_semantic.budgets import InvestigationBudget, RunBudget
from ihub_semantic.investigation import evidence, run
from ihub_semantic.investigation import plan as planning

ID, AGENT = "github.example.com/data/agent-files", ".github/agents/steward.agent.md"
FILES = {AGENT: "---\nname: Data Steward\ndescription: Explains.\n---\nCite object IDs.\n", "AGENTS.md": "Say what is unknown."}
METRIC, DATASET, PRODUCERS = "metric:active_licenses", "dataset:licenses", "dataset:producers"
BOTH = {"catalog/get_metric": "definition", "catalog/get_lineage": "lineage"}
CHEN = {"name": "m.chen", "role": "viewer"}
QUESTION = "What counts as an active license?"


@pytest.fixture(scope="module", autouse=True)
def fresh_catalog():
    """One catalog for the module, whose data has been checked, and one reading of a repository."""
    seed.reset()
    checking.run(store.published_model(), ref=DATASET)
    held = Repository(FILES)
    asset_store.publish(ID, asset_store.begin(ID, "j.doe"), branch="main", inventory=read(held, held.branches["main"]), by="j.doe")


def asks(*ids, tool="read_definition", text="", **given) -> ChatResponse:
    calls = tuple(ToolCall(f"c{n}", tool, one if one.startswith("{") else json.dumps({"id": one})) for n, one in enumerate(ids))
    return ChatResponse(replace(Message.from_text("assistant", text), tool_calls=calls, **given))


def says(*statements, open_points=()) -> ChatResponse:
    return ChatResponse(Message.from_text("assistant", json.dumps({
        "statements": [{"text": text, "cites": list(cites)} for text, *cites in statements], "open_points": list(open_points)})))


def go(replies, *, ref=METRIC, bound=BOTH, may=lambda read: True, model=None, question=QUESTION, services=None, **chat):
    """Run an investigation on a model that replies like this. Returns what came of it and the model."""
    fake = FakeChatModel(replies, **chat)
    model = model or store.published_model()
    snapshot = asset_store.standing([ID])[ID].snapshot
    with ai.use(replace(services or ai.Services(), chat=fake)):
        plan = planning.make(model, planning.Asked(ref, ID, AGENT), planning.Files(snapshot, bound))
        assert not plan.blocking, plan.blocking
        return run.run(plan, model, question, may, user=CHEN), fake


def results(fake) -> list[dict]:
    """What the model was told of its calls, in order."""
    return [json.loads(message.text) for message in fake.requests[-1].messages if message.role == "tool"]


def reads(outcome) -> list[tuple[str, str]]:
    return [(call.id, call.reason) for call in outcome.calls]


# ---------------------------------------------------------------- what may be read

def test_a_linked_definition_is_evidence_only_once_it_was_read():
    cited = ("Each license belongs to one producer.", PRODUCERS)
    unread, _ = go([says(cited)])
    assert [one.verified for one in unread.statements] == [False] and unread.calls == ()
    outcome, fake = go([asks(PRODUCERS), says(cited)])
    assert [one.verified for one in outcome.statements] == [True] and reads(outcome) == [(PRODUCERS, "")]
    told, = results(fake)
    assert told["definition"]["id"] == PRODUCERS and told["definition"]["row_meaning"] == "One producer profile" and told["reads_left"] == 2
    assert [item.id for item in outcome.read] == [PRODUCERS] and outcome.status == "ok"


def test_a_run_makes_at_most_three_calls_whatever_the_model_asks_for():
    many = [f"dataset:licenses/fields/{name}" for name in ("license_number", "state", "termination_date", "holder_key", "holder_type")]
    outcome, fake = go([asks(*many, *["dataset:contracts"] * 30), says(("Done.", METRIC))])
    assert [reason for _, reason in reads(outcome)[:4]] == ["", "", "", "No reads are left."]
    assert len(outcome.read) == 3 and len(outcome.calls) == run.CALLS_KEPT and len(results(fake)) == 35
    assert results(fake)[2]["reads_left"] == 0 and "Answer now" in results(fake)[2]["then"]
    # Nothing is left to read with, so the next request asks for the answer and offers no call.
    assert fake.requests[1].tool_choice == "none" and run.CLOSING in fake.requests[1].messages[-1].text and len(fake.requests) == 2


def test_a_call_that_is_refused_counts_and_says_why():
    outcome, fake = go([asks("dataset:nobody"), asks("{not json"), asks("{}", tool="read_definition"), says(("Done.", METRIC))])
    assert [reason for _, reason in reads(outcome)] == [run.UNPUBLISHED] * 3 and outcome.read == ()
    # The model is told what to do about it. The person who reads the reason is not.
    assert [(told["reads_left"], told["then"]) for told in results(fake)] == [
        (2, run.THEN[run.UNPUBLISHED]), (1, run.THEN[run.UNPUBLISHED]), (0, "That was the last read. Answer now.")]


@pytest.mark.parametrize("tool", ["run_shell", "execute", "catalog/get_metric", "read_lineage", "Read_definition", ""])
def test_a_tool_that_was_not_granted_does_not_exist(tool, monkeypatch):
    monkeypatch.setattr(evidence, "lineage", None)  # and is not reached
    outcome, fake = go([asks(DATASET, tool=tool), says(("Done.", METRIC))], bound={"catalog/get_metric": "definition"})
    assert reads(outcome) == [(DATASET, "This run has no tool of that name.")] and outcome.read == ()
    assert [spec.name for spec in fake.requests[0].tools] == ["read_definition"]


def test_a_draft_is_refused_like_a_name_that_never_was():
    cs = store.create_change_set("Draft", "j.doe")["id"]
    body = {**store.published_model().dataset("licenses"), "name": "licenses_draft", "label": "Secret licenses"}
    store.add_proposal(cs, "dataset", "licenses_draft", after=body, author="j.doe", channel="ui")
    outcome, fake = go([asks("dataset:licenses_draft", "dataset:licenses_drafted"), says(("Done.", METRIC))])
    draft, unknown = results(fake)
    assert draft["error"] == unknown["error"] == run.UNPUBLISHED and [call.label for call in outcome.calls] == ["", ""]
    assert "Secret licenses" not in json.dumps([message.text for request in fake.requests for message in request.messages])


def test_what_a_run_has_is_not_read_again():
    outcome, fake = go([asks(METRIC), asks(PRODUCERS), asks(PRODUCERS), says(("Done.", METRIC))])
    assert [reason for _, reason in reads(outcome)] == [run.HAD, "", run.HAD]
    # One it was given only in part can be read whole, and then says what its other fields mean.
    outcome, _ = go([asks(DATASET), says(("The state is the jurisdiction.", f"{DATASET}/fields/state"))])
    assert reads(outcome) == [(DATASET, "")] and outcome.statements[0].verified and not outcome.read[0].partly


def test_a_read_that_is_withdrawn_while_a_run_is_under_way_is_not_made(monkeypatch):
    allowed, made = {"definition", "lineage"}, []
    for name in ("definition", "lineage"):
        real = getattr(evidence, name)
        monkeypatch.setattr(evidence, name, lambda model, ref, room, real=real, **only: made.append(ref) or real(model, ref, room, **only))
    replies = iter([asks(DATASET, tool="read_lineage"), asks(PRODUCERS), says(("Each belongs to one producer.", PRODUCERS))])

    def reply(request):
        if any(message.role == "tool" for message in request.messages):
            allowed.clear()  # an administrator takes the binding away after the first read
        else:
            made.clear()  # what the plan read is not of interest
        return next(replies)
    outcome, fake = go(reply, may=lambda read: read in allowed)
    assert made == [DATASET] and [reason for _, reason in reads(outcome)] == ["", "This read is no longer allowed."]
    assert outcome.statements[0].verified is False and "One producer profile" not in fake.requests[-1].messages[-1].text


def test_lineage_is_cited_by_an_id_of_its_own():
    outcome, fake = go([asks(DATASET, tool="read_lineage"), says(("Active licenses is counted from it.", f"lineage:{DATASET}"),
                                                                 ("It holds producers.", PRODUCERS))])
    assert [one.verified for one in outcome.statements] == [True, False]
    assert results(fake)[0]["lineage"]["used_by"] == [{"id": METRIC, "label": "Active licenses"}]


@pytest.mark.parametrize("limit", [900, 2_000, 6_000])
def test_a_read_fits_the_limit_of_a_tool_result(limit):
    model = store.published_model()
    field = model.field("licenses", "state")
    model.put("dataset", "wide", {**model.dataset("licenses"), "name": "wide", "label": "Größe", "fields": [
        {**field, "name": f"f{n}", "label": f"Fläche {n}", "description": "Übergröße äöü. " * 8} for n in range(200)], "primary_key": ["f7"]})
    outcome, fake = go([asks("dataset:wide"), says(("Done.", "dataset:wide/fields/f7", "dataset:wide/fields/f199"))], model=model,
                       services=ai.Services(budget=RunBudget(tool_result_bytes=limit)))
    told = fake.requests[-1].messages[3].text
    assert len(told.encode()) <= limit and "of 200 fields in full" in outcome.read[0].partly
    assert not outcome.statements[0].verified and "f7" in told  # a field told by its name only is no evidence


def test_a_result_that_cannot_fit_is_refused():
    outcome, fake = go([asks(PRODUCERS), says(("Done.", PRODUCERS))], services=ai.Services(budget=RunBudget(tool_result_bytes=200)))
    assert reads(outcome) == [(PRODUCERS, run.NO_ROOM)] and not outcome.statements[0].verified
    assert outcome.read == () and "One producer profile" not in fake.requests[-1].messages[3].text


def test_a_small_model_reads_what_there_is_room_for_and_still_answers():
    model = store.published_model()
    field = model.field("licenses", "state")
    for name in ("one", "two"):
        model.put("dataset", name, {**model.dataset("licenses"), "name": name, "label": name.title(), "primary_key": ["f0"], "fields": [
            {**field, "name": f"f{n}", "label": f"Field {n}", "description": "What it means. " * 10} for n in range(200)]})
    profile = ModelProfile(context_window=6_000, max_output_tokens=700)
    outcome, fake = go([asks("dataset:one", "dataset:two", DATASET), says(("Done.", "dataset:one"))], model=model, profile=profile,
                       services=ai.Services(budget=RunBudget(tool_result_bytes=50_000)))
    assert outcome.status == "ok" and outcome.statements[0].verified
    # Each read takes most of the room that is left, so the next is told less, and the answer still fits.
    told = [len(item.text) for item in outcome.read]
    assert len(told) == 3 and told[0] > 3 * told[1] > 9 * told[2] and outcome.read[0].partly
    assert all(fake.count_tokens(request).tokens <= 6_000 - 700 for request in fake.requests)


# ---------------------------------------------------------------- what is open

def test_what_is_open_about_a_read_joins_what_the_plan_found():
    outcome, fake = go([asks(PRODUCERS), says(("Done.", METRIC), open_points=[
        {"text": "Whether a producer can hold two is not stated.", "about": PRODUCERS}, {"text": "What is policy 7?", "about": "policy:7"},
        {"text": "What is in a draft?", "about": "dataset:licenses_draft"}])])
    assert [(point.kind, point.about, point.role) for point in outcome.points] == [
        ("codes", f"{DATASET}/fields/status", "business_owner"), ("unchecked", PRODUCERS, "developer"),
        ("model", PRODUCERS, "business_owner"), ("model", "", "business_owner"), ("model", "", "business_owner")]
    assert "has not been checked" in results(fake)[0]["open"][0]
    assert outcome.points[0].label == "Licenses › Status" and outcome.points[3].label == ""


def test_codes_of_the_data_are_told_to_the_model_only_where_values_may_be():
    told = "Code S appears in the data"
    for allowed in (True, False):
        outcome, fake = go([asks(f"{DATASET}/fields/status"), says(("Done.", METRIC))], services=ai.Services(answer_summary=allowed))
        assert outcome.points[0].text.startswith(told)  # the person sees it either way
        assert (told in json.dumps([message.text for message in fake.requests[-1].messages], ensure_ascii=False)) == allowed


# ---------------------------------------------------------------- what is checked

def test_a_statement_is_verified_by_what_the_run_had():
    outcome, _ = go([says(("Known.", METRIC, "value_mapping:license_status"), ("Its status.", f"{DATASET}/fields/status"),
                          ("By name only.", f"{DATASET}/fields/holder_key"), ("Made up.", "policy:7"), ("Half made up.", METRIC, "policy:7"),
                          ("Nothing cited.",), ("Another case.", "Metric:active_licenses"), ("Quoted.", " `metric:active_licenses` "))])
    assert [(one.text, one.verified) for one in outcome.statements] == [
        ("Known.", True), ("Its status.", True), ("By name only.", False), ("Made up.", False), ("Half made up.", False),
        ("Nothing cited.", False), ("Another case.", False), ("Quoted.", True)]
    assert outcome.statements[-1].cites == (METRIC,)
    # And what the run did not have is named, for the person who wonders why.
    assert [one.missing for one in outcome.statements] == [
        (), (), (f"{DATASET}/fields/holder_key",), ("policy:7",), ("policy:7",), (), ("Metric:active_licenses",), ()]


@pytest.mark.parametrize("text, statements", [
    ('```json\n{"statements": [{"text": "Fenced.", "cites": ["metric:active_licenses"]}]}\n```', [("Fenced.", True)]),
    ('Here it is: {"statements": [{"text": "Within.", "cites": "metric:active_licenses"}]} Done.', [("Within.", True)]),
    ('{"statements": ["Only text.", {"text": "  "}, {"cites": []}, 7, {"text": 5}]}', [("Only text.", False)]),
    ("A license counts when its status is A.", [("A license counts when its status is A.", False)]),
    ('{"answer": "Another form."}', [('{"answer": "Another form."}', False)]),
    ('{"statements": [{"text": "' + "x" * 5_000 + '", "cites": []}]}', [("x" * 599 + "…", False)]),
], ids=["in a fence", "within text", "odd parts", "text", "another object", "long"])
def test_an_answer_in_another_form_is_read_as_far_as_it_can_be(text, statements):
    outcome, _ = go([ChatResponse(Message.from_text("assistant", text))])
    assert [(one.text, one.verified) for one in outcome.statements] == statements and outcome.status == "ok"


@pytest.mark.parametrize("odd", ["\\ud83d", "\\u0000"], ids=["half a character", "nul"])
def test_what_is_no_character_does_not_cost_the_answer(odd):
    asked = ChatResponse(Message("assistant", tool_calls=(ToolCall("c", "read_definition", '{"id": "' + odd + PRODUCERS + '"}'),)))
    outcome, _ = go([asked, ChatResponse(Message.from_text("assistant", json.dumps(
        {"statements": [{"text": "It XX counts.", "cites": ["XX" + METRIC]}], "open_points": [{"text": "Why XX?", "about": "XX" + METRIC}]}).replace("XX", odd)))])
    assert [(one.text, one.cites, one.verified) for one in outcome.statements] == [("It counts.", (METRIC,), True)]
    assert (outcome.points[-1].text, outcome.points[-1].about) == ("Why ?", METRIC) and reads(outcome) == [(PRODUCERS, "")]


def test_a_model_that_writes_nothing_is_asked_once_more_and_offered_no_tool():
    empty, answer = ChatResponse(Message("assistant")), says(("Done.", METRIC))
    outcome, fake = go([empty, answer])
    assert outcome.status == "ok" and fake.requests[1].tools == () and fake.requests[1].json_output
    # The last reply may not call a tool. Where one does all the same, nothing is read.
    outcome, fake = go([asks(PRODUCERS), asks(DATASET), asks(DATASET), asks(DATASET), answer], bound={"catalog/get_metric": "definition"},
                       services=ai.Services(investigating=InvestigationBudget(reads=1)))
    assert reads(outcome) == [(PRODUCERS, "")] and outcome.status == "unanswered" and len(fake.requests) == 3
    assert "One producer profile" in fake.requests[2].messages[1].text and fake.requests[2].tools == ()
    outcome, _ = go([empty, empty])
    assert (outcome.status, outcome.reason) == ("unanswered", "The chat model did not answer the question.")
    assert outcome.points[0].kind == "codes"  # what the app found stands on its own
    outcome, _ = go([says()])
    assert outcome.status == "unanswered"


# ---------------------------------------------------------------- how it can end

def test_json_is_asked_for_only_where_no_tool_is_offered():
    # Anthropic refuses the two together.
    _, fake = go([asks(PRODUCERS), says(("Done.", METRIC))])
    assert [request.json_output for request in fake.requests] == [False, False]
    _, fake = go([says(("Done.", METRIC))], bound={})
    assert fake.requests[0].json_output and fake.requests[0].tools == () and "You have no tool in this run." in fake.requests[0].messages[0].text
    _, fake = go([says(("Done.", METRIC))], bound={}, capabilities=ChatCapabilities(tools=True))
    assert not fake.requests[0].json_output


@pytest.mark.parametrize("error, reason", [
    (AuthenticationError, "Provider authentication failed. Check the configured credentials."),
    (RateLimitError, "The provider rate limit was reached. Retry later."),
    (UnavailableError, "The provider was unreachable or timed out. Retry when the connection is available."),
])
def test_a_provider_failure_ends_a_run_in_words_that_repeat_nothing_of_it(error, reason):
    outcome, _ = go([asks(PRODUCERS), error("key sk-fixture was refused")])
    assert (outcome.status, outcome.reason, outcome.statements) == ("error", reason, ()) and reads(outcome) == [(PRODUCERS, "")]
    assert [point.kind for point in outcome.points] == ["codes", "unchecked"]


@pytest.mark.parametrize("budget, replies, status, reason", [
    (RunBudget(max_run_tokens=2_600), [asks("dataset:nobody"), says(("Done.", METRIC))], "limit", "token limit"),
    (RunBudget(max_model_calls=1), [asks(PRODUCERS)], "unanswered", "did not answer"),
    (RunBudget(max_seconds=1e-9), [], "limit", "time limit"),
    (RunBudget(max_request_bytes=500), [], "limit", "payload limit"),
], ids=["tokens", "calls", "time", "bytes"])
def test_the_limits_of_every_run_hold(budget, replies, status, reason):
    outcome, fake = go(replies, services=ai.Services(budget=budget))
    assert outcome.status == status and reason in outcome.reason and outcome.read == ()


def test_a_run_stops_reading_while_there_is_time_left_to_answer(monkeypatch):
    monkeypatch.setattr(run, "READING", 0)
    outcome, fake = go([says(("Done.", METRIC))])
    assert outcome.status == "ok" and fake.requests[0].tool_choice == "none" and outcome.calls == ()


def test_reasoning_that_fills_the_model_is_left_behind_for_the_answer():
    # Each reply carries reasoning only the provider reads, which counts for as much as the longest reply so far.
    thinking = {"provider_data": {"reasoning": "opaque"}}
    chat = FakeChatModel([], profile=ModelProfile(context_window=12_000, max_output_tokens=1_000, opaque_reserve=3_500))
    outcome, fake = go([asks(PRODUCERS, **thinking), asks("dataset:contracts", **thinking), says(("Each has one.", PRODUCERS))], profile=chat.profile)
    assert outcome.status == "ok" and outcome.statements[0].verified and len(fake.requests) == 3
    last = fake.requests[2]
    assert last.tools == () and [message.role for message in last.messages] == ["system", "user"] and last.json_output
    # What was read goes with it, as the run was told it, and so does the question.
    assert "One producer profile" in last.messages[1].text and QUESTION in last.messages[1].text
    assert "You have no tool in this run." in last.messages[0].text and "Cite object IDs." in last.messages[0].text


def test_a_person_can_stop_a_run():
    stop = threading.Event()

    def reply(request):
        stop.set()
        return asks(PRODUCERS)
    with progress.listen(lambda event: None, stop):
        outcome, _ = go(reply)
    assert (outcome.status, outcome.reason, outcome.read) == ("stopped", "Stopped at your request.", ())


def test_a_run_is_shown_step_by_step_without_what_it_reads():
    events = []
    with progress.listen(events.append):
        go([asks(PRODUCERS, "dataset:nobody", text="I will read the producers.", reasoning=("A summary the provider wrote.",)), says(("Done.", METRIC))])
    steps = [(event["label"], event.get("detail")) for event in events if event["type"] == "step" and event["state"] == "start"]
    assert steps == [("Thinking", None), ("Reading a definition", "Producers"), ("Reading a definition", "dataset:nobody"), ("Thinking", None)]
    assert {event["text"] for event in events if event["type"] == "thought"} == {"I will read the producers.", "A summary the provider wrote."}
    assert "One producer profile" not in json.dumps(events) and any(event.get("error") == run.UNPUBLISHED for event in events)


def test_the_record_of_a_run_keeps_no_reasoning_and_no_text_among_its_facts():
    given = {"reasoning": ("A private thought.",)}
    before = {row["id"] for row in run_store.list_runs(agent="investigation")["runs"]}
    outcome, _ = go([asks(PRODUCERS, text="A note.", **given), says(("A license counts when its status is A.", METRIC))])
    row, = [row for row in run_store.list_runs(agent="investigation")["runs"] if row["id"] not in before]
    kept = run_store.get(row["id"])
    facts, content = json.dumps(kept["meta"], ensure_ascii=False), json.dumps(kept["content"], ensure_ascii=False)
    assert (row["status"], row["author"], row["domain"], row["title"], row["tool_calls"]) == ("ok", "m.chen", "producer_licensing", QUESTION, 1)
    for text in (QUESTION, "Cite object IDs.", "A license counts", "One producer profile", "A note."):
        assert text not in facts and text in content
    assert "A private thought." not in facts + content
    files = kept["meta"]["input"]["files"]
    assert files["names"] == [AGENT, "AGENTS.md"] and files["name"] == ID and files["id"]
    assert outcome.usage["model_calls"] == 2


def test_what_a_run_spent_is_said():
    outcome, _ = go([replace(says(("Done.", METRIC)), usage=Usage(1_000, 50))])
    assert (outcome.usage["model_calls"], outcome.usage["tokens"], outcome.usage["cost_micro_usd"]) == (1, 1_050, None)
