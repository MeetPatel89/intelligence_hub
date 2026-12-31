"""A run as a person starts it, and their own investigations afterwards (`catalog_api.investigations`,
`ihub_semantic.investigation.history`). The chat model is scripted, and the team's files are put in use directly."""
import json
import threading

from fastapi.testclient import TestClient
import pytest

from catalog_api import checking, personal, repositories, runs
from catalog_api.app import app
from ihub_assets import read
from ihub_assets.testing import Repository
from ihub_copilot import Runtime
from ihub_copilot.testing import FakeSdk, listed
from ihub_core import AuthenticationError, ChatResponse, Message, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, asset_store, progress, seed, store
from ihub_semantic.investigation import history
from ihub_semantic.investigation import run as running

ADDRESS, ID = "https://github.example.com/data/agent-files", "github.example.com/data/agent-files"
AGENT, GENERAL = ".github/agents/steward.agent.md", ".github/copilot-instructions.md"
FILES = {AGENT: "---\nname: Data Steward\ndescription: Explains.\n---\nCite object IDs.\n", GENERAL: "Say what is unknown."}
METRIC, DATASET, STATUS, PRODUCERS = "metric:active_licenses", "dataset:licenses", "dataset:licenses/fields/status", "dataset:producers"
BOTH = {"catalog/get_metric": "definition", "catalog/get_lineage": "lineage"}
CHEN, PATEL = {"X-User": "m.chen", "X-Role": "viewer"}, {"X-User": "a.patel", "X-Role": "business_owner"}
DOE = {"X-User": "j.doe", "X-Role": "developer"}
CODES = "Code S appears in the data, and “License status” does not explain it."


@pytest.fixture(scope="module", autouse=True)
def fresh_catalog():
    """One catalog for the module, whose data has been checked. A test that publishes seeds it again."""
    seed.reset()
    checking.run(store.published_model(), ref=DATASET)


@pytest.fixture
def seeded():
    """The same again after a test that publishes. Name it before `team`: seeding deletes what was read of a
    repository."""
    yield
    seed.reset()
    checking.run(store.published_model(), ref=DATASET)


def asks(ref: str, tool: str = "read_definition") -> ChatResponse:
    return ChatResponse(Message("assistant", tool_calls=(ToolCall("c1", tool, json.dumps({"id": ref})),)))


def says(*statements, open_points=()) -> ChatResponse:
    return ChatResponse(Message.from_text("assistant", json.dumps({
        "statements": [{"text": text, "cites": list(cites)} for text, *cites in statements], "open_points": list(open_points)})))


COUNTED = says(("A license counts when its status code is A.", METRIC))


class Team:
    """A repository the deployment lists, with these files in use, and a chat model that replies as it is told."""

    def __init__(self, path, monkeypatch):
        self.path, self.http, self.keys = path, TestClient(app), 0
        monkeypatch.setenv(repositories.FILE, str(path))
        self.lists({"tools": BOTH})
        self.uses(FILES)
        self.replies(COUNTED)

    def lists(self, entry: dict | None) -> None:
        self.path.write_text(json.dumps({} if entry is None else {ADDRESS: {"branch": "main"} | entry}), encoding="utf-8")
        repositories._listing.cache_clear()  # two quick writes can have one time

    def uses(self, files: dict) -> None:
        held = Repository(files)
        asset_store.publish(ID, asset_store.begin(ID, "j.doe"), branch="main", inventory=read(held, held.branches["main"]), by="j.doe")

    def replies(self, *replies) -> None:
        """What the model says from now on: these in order, or what the one function given returns."""
        self.model = FakeChatModel(replies[0] if callable(replies[0]) else list(replies))

    def previewed(self, who=CHEN, **asked) -> dict:
        """A request to run exactly what a preview just showed."""
        body = {"ref": METRIC, "repository": ID, "agent": AGENT, "question": "What counts?"} | asked
        with ai.use(ai.Services(chat=self.model)):
            plan = self.http.post("/api/investigations/preview", json=body, headers=who)
        assert plan.status_code == 200, plan.text
        self.keys += 1
        return body | {"fingerprint": plan.json()["fingerprint"], "key": f"press-{self.keys}"}

    def run(self, body: dict | None = None, who=CHEN, status: int = 200, services: ai.Services | None = None, http=None, **asked):
        body = body or self.previewed(who, **asked)
        with ai.use(services or ai.Services(chat=self.model)):
            answer = (http or self.http).post("/api/investigations", json=body, headers=who)
        assert answer.status_code == status, answer.text
        return answer.json()

    def get(self, path: str = "", who=CHEN, status: int = 200, **params):
        answer = self.http.get(f"/api/investigations{path}", params=params, headers=who)
        assert answer.status_code == status, answer.text
        return answer.json()

    def ask(self, run: str, point: int, who=CHEN, status: int = 200, **more):
        answer = self.http.post(f"/api/investigations/{run}/questions", json={"point": point} | more, headers=who)
        assert answer.status_code == status, answer.text
        return answer.json()


@pytest.fixture
def team(tmp_path, monkeypatch):
    history.clear()
    return Team(tmp_path / "repositories.json", monkeypatch)


def publish(kind: str, eid: str, body: dict | None) -> None:
    """Publish this definition as it should be, or its deletion."""
    cs = store.create_change_set("Change", "j.doe")["id"]
    store.add_proposal(cs, kind, eid, after=body, author="j.doe", channel="ui")
    for proposal in store.list_proposals(cs):
        store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    store.publish_change_set(cs, "r.kim")


@pytest.fixture
def copilot(team, tmp_path):
    """The GitHub Copilot of m.chen, on a stand-in for its SDK. Its model reads one definition and answers."""
    def script(session, heard):
        return ("tools", [("c1", "read_definition", {"id": PRODUCERS})]) if isinstance(heard, str) else (
            "text", says(("Each belongs to one producer.", PRODUCERS)).message.text)

    sdk = FakeSdk(script=script, models=[listed("small", "Small")])
    runtime = Runtime(tmp_path / "copilot-home", sdk=sdk, env={})
    personal.use_runtime(runtime)

    def choose(**choice):
        assert team.http.put("/api/me/chat", json=choice, headers=CHEN).status_code == 200
    choose(provider="copilot", model="small")
    yield sdk
    choose(provider="deployment")
    personal.use_runtime(None)
    runtime.close()


# ---------------------------------------------------------------- one press, one run

def test_the_copilot_a_person_chose_answers_their_investigations_and_nobody_else_s(team, copilot):
    out = team.run()
    assert out["status"] == "ok" and out["model"] == {"id": "copilot:small", "whose": "own"} and team.model.requests == []
    assert [(one["id"], one["status"]) for one in out["reads"]] == [(PRODUCERS, "read")] and out["statements"][0]["verified"]
    # The session that asked for the read goes on with what it returned. It has the run's tools alone, and is gone afterwards.
    session, = copilot.sessions
    assert [tool.name for tool in session.options["tools"]["definitions"]] == ["read_definition", "read_lineage"]
    assert len(session.heard) == 2 and session.disconnected
    assert team.run(who=PATEL)["model"] == {"id": "fake:chat", "whose": "deployment"} and len(copilot.sessions) == 1


def test_an_investigation_reads_the_same_when_it_is_opened_again(team):
    team.replies(asks(PRODUCERS), says(("Each belongs to one producer.", PRODUCERS), ("By policy 7.", "policy:7")))
    out = team.run()
    assert team.get(f"/{out['id']}") == out and out["status"] == "ok" and out["model"] == {"id": "fake:chat", "whose": "deployment"}
    assert [(one["id"], one["how"], one["now"]) for one in out["evidence"]] == [
        (METRIC, "given", "same"), (DATASET, "given", "same"), ("value_mapping:license_status", "given", "same"), (PRODUCERS, "read", "same")]
    assert [(one["verified"], one["missing"]) for one in out["statements"]] == [(True, []), (False, ["policy:7"])]
    assert out["files"][0] == {"path": AGENT, "commit": out["repository"]["commit"], "kind": "agent", "name": "Data Steward",
                               "link": f"{ADDRESS}/blob/{out['repository']['commit']}/{AGENT}", "reason": "You picked it"}
    # Neither a file's text nor what a read returned is in it.
    assert "Cite object IDs" not in json.dumps(out) and "One producer profile" not in json.dumps(out)


def test_one_press_of_run_runs_once(team):
    body, during = team.previewed(), []

    def reply(request):
        during.append(team.run(body, status=409))  # the same press arrives again while the model is writing
        return COUNTED
    team.replies(reply)
    out = team.run(body)
    assert [(one["kind"], one["id"]) for one in during] == [("running", out["id"])] and len(team.model.requests) == 1
    # And once more after it ended: the answer, and no other run.
    assert team.run(body) == out and len(team.model.requests) == 1 and team.get()["total"] == 1


def test_two_servers_that_get_one_press_together_run_it_once(team, monkeypatch):
    # Neither has seen the key when it looks, so the store decides.
    monkeypatch.setattr(history, "sent", lambda author, key, real=history.sent, seen=[]: seen.append(key) or (real(author, key) if len(seen) > 2 else None))
    body = team.previewed()
    first = team.run(body)
    assert team.run(body) == first and len(team.model.requests) == 1


def test_a_key_stands_for_one_request_of_one_person(team):
    body = team.previewed()
    out = team.run(body)
    assert team.run(body | {"question": "Something else?"}, status=409)["kind"] == "used" and len(team.model.requests) == 1
    team.replies(COUNTED)
    assert team.run(body, who=PATEL)["id"] != out["id"]


@pytest.mark.parametrize("wrong", [{"key": ""}, {"key": "a b"}, {"key": "x" * 65}, {"question": ""}, {"question": " \n "}, {"question": "x" * 2_001}, {"question": "a\0b"},
                                   {"fingerprint": None}, {"tools": ["read_lineage"]}, {"skills": ["a", "b", "c", "d", "e", "f"]}])
def test_a_request_in_another_form_is_refused(team, wrong):
    team.run(team.previewed() | wrong, status=422)
    assert team.model.requests == [] and team.get()["items"] == []


# ---------------------------------------------------------------- what a preview showed

def test_a_run_uses_what_the_preview_showed_or_does_not_start(seeded, team):
    body = team.previewed()
    team.uses(FILES | {GENERAL: "Say what is unknown, and what is assumed."})
    refused = team.run(body, status=409)
    assert (refused["kind"], refused["changed"]) == ("changed", ["the team's files"])
    assert team.model.requests == [] and team.get()["items"] == []
    # A colleague's unrelated change does not stand in the way.
    body = team.previewed()
    publish("dataset", "contracts", store.published_model().dataset("contracts") | {"description": "Changed."})
    assert team.run(body)["statements"][0]["verified"]


def test_nothing_runs_without_a_chat_model(team):
    refused = team.run(status=409, services=ai.Services())
    assert refused["kind"] == "blocked" and refused["detail"] == "No chat model is set up, so nothing can run." and team.get()["total"] == 0


@pytest.mark.parametrize("entry, status", [(None, 404), ({"access": "developers", "tools": BOTH}, 404),
                                           ({"tools": {"catalog/get_metric": "definition"}}, 409), ({"tools": BOTH, "branch": "next"}, 409)],
                         ids=["taken off", "for developers", "a read withdrawn", "another branch"])
def test_what_a_person_lost_since_the_preview_is_not_used(team, entry, status):
    body = team.previewed()
    team.lists(entry)
    team.run(body, status=status)
    assert team.model.requests == [] and team.get()["items"] == []


@pytest.mark.parametrize("entry", [None, {"access": "developers", "tools": BOTH}, {"tools": {}}], ids=["taken off", "for developers", "unbound"])
def test_what_a_person_loses_while_a_run_is_under_way_is_not_read(team, monkeypatch, entry):
    made = []

    def reply(request):
        if len(team.model.requests) > 1:
            return says(("Each belongs to one producer.", PRODUCERS))
        team.lists(entry)
        monkeypatch.setattr(running.evidence, "definition", lambda *a, **k: made.append(a))
        return asks(PRODUCERS)
    team.replies(reply)
    out = team.run()
    assert made == [] and "no longer allowed" in json.dumps([message.text for message in team.model.requests[-1].messages])
    team.lists({"tools": BOTH})
    kept = team.get(f"/{out['id']}")
    assert [(one["status"], one["reason"]) for one in kept["reads"]] == [("refused", "This read is no longer allowed.")]
    assert not kept["statements"][0]["verified"]


# ---------------------------------------------------------------- how a run ends

def test_a_failure_is_kept_with_its_reason_and_another_press_runs_again(team):
    team.replies(AuthenticationError("key sk-fixture was refused"), COUNTED)
    body = team.previewed()
    out = team.run(body)
    assert (out["status"], out["reason"]) == ("error", "Provider authentication failed. Check the configured credentials.")
    assert out["statements"] == [] and out["open_points"][0]["text"] == CODES  # what the app found needs no model
    assert team.run(body) == team.get(f"/{out['id']}") == out and "sk-fixture" not in json.dumps(out)
    assert team.run(body | {"key": "press-again"})["status"] == "ok"


def test_an_error_of_the_app_ends_an_investigation_without_its_words(team, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("the path /srv/private")
    monkeypatch.setattr(running, "run", broken)
    body = team.previewed()
    http = TestClient(app, raise_server_exceptions=False)
    with ai.use(ai.Services(chat=team.model)):
        assert http.post("/api/investigations", json=body, headers=CHEN).status_code == 500
    kept = team.run(body)
    assert (kept["status"], kept["reason"]) == ("error", "The app could not finish this run.") and "private" not in json.dumps(kept)


def test_an_answer_that_could_not_be_kept_is_still_given(team, monkeypatch):
    def full(*args):
        raise OSError("disk full")
    monkeypatch.setattr(history, "finish", full)
    out = team.run()
    assert out["statements"][0]["verified"] and team.get(f"/{out['id']}")["status"] == "running"
    # It is not said to run for ever: past its time it was interrupted.
    monkeypatch.setattr(history, "GRACE_S", -600)
    team.replies(COUNTED)
    body = team.previewed()
    lost = team.run(body)
    assert team.get(f"/{lost['id']}")["status"] == "interrupted" and team.run(body)["status"] == "interrupted"
    assert [one["status"] for one in team.get()["items"]] == ["interrupted", "running"]


def test_a_person_who_stops_a_run_has_what_was_found_until_then(team):
    stop = threading.Event()

    def reply(request):
        stop.set()
        return asks(PRODUCERS)
    team.replies(reply)
    with progress.listen(lambda event: None, stop):
        out = team.run()
    assert (out["status"], out["reason"]) == ("stopped", "Stopped at your request.") and team.get(f"/{out['id']}") == out


def test_a_run_can_be_followed_as_it_works(team):
    team.replies(asks(PRODUCERS), COUNTED)
    with ai.use(ai.Services(chat=team.model)):
        answer = team.http.post("/api/investigations", json=team.previewed(), headers=CHEN | {"Accept": "text/event-stream"})
    events = [(frame.split("\n")[0][7:], json.loads(frame.split("\n")[1][6:])) for frame in answer.text.split("\n\n") if frame.startswith("event")]
    assert [event["label"] for kind, event in events if kind == "progress" and event.get("state") == "start"] == [
        "Thinking", "Reading a definition", "Thinking"]
    assert events[-1][0] == "result" and team.get(f"/{events[-1][1]['id']}") == events[-1][1]
    # What stops it from starting is said the same way as without a stream.
    team.uses(FILES | {GENERAL: "Another rule."})
    refused = team.http.post("/api/investigations", json={"ref": METRIC, "repository": ID, "agent": AGENT, "question": "What counts?",
                                                          "fingerprint": "old", "key": "press-old"}, headers=CHEN | {"Accept": "text/event-stream"})
    assert refused.status_code == 409


def test_a_deleted_run_stays_deleted_when_it_ends(team):
    def reply(request):
        run, = team.get()["items"]
        assert run["status"] == "running" and team.http.delete(f"/api/investigations/{run['id']}", headers=CHEN).json() == {"deleted": run["id"]}
        return COUNTED
    team.replies(reply)
    assert team.run()["statements"] and team.get()["total"] == 0


# ---------------------------------------------------------------- a person's own

def test_a_person_has_their_own_investigations_and_nobody_elses(team):
    out = team.run()
    for who in (PATEL, DOE):
        assert team.get(who=who) == {"items": [], "next": None, "total": 0}
        assert team.get(f"/{out['id']}", who=who, status=404) == team.get("/RUN-none", who=who, status=404)
        assert team.ask(out["id"], 0, who=who, status=404) and store.page_questions("open", None, DATASET)["items"] == []
        assert team.http.delete(f"/api/investigations/{out['id']}", headers=who).status_code == 404
    assert team.get()["items"] == [{"id": out["id"], "ref": METRIC, "label": "Active licenses", "question": "What counts?", "status": "ok",
                                    "asked_at": out["asked_at"], "agent": "Data Steward", "repository": ID}]
    assert team.http.delete(f"/api/investigations/{out['id']}", headers=CHEN).status_code == 200
    assert team.get()["total"] == 0 and team.get(f"/{out['id']}", status=404)
    # The run is the deployment's record, which developers read and the person who asked does not.
    assert team.http.get(f"/api/runs/{out['id']}", headers=DOE).json()["agent"] == "investigation"
    assert [run["id"] for run in team.http.get("/api/runs", params={"agent": "investigation"}, headers=DOE).json()["runs"]][0] == out["id"]
    assert team.http.get(f"/api/runs/{out['id']}", headers=CHEN).status_code == 403


@pytest.mark.parametrize("entry", [None, {"access": "developers", "tools": BOTH}], ids=["taken off", "for developers"])
def test_what_a_closed_repository_told_is_withheld(team, entry):
    out = team.run()
    team.lists(entry)
    head = {"id": out["id"], "ref": METRIC, "label": "Active licenses", "question": "What counts?", "status": "ok", "asked_at": out["asked_at"]}
    withheld = team.get(f"/{out['id']}")
    assert withheld.pop("withheld").startswith("The repository this investigation used is no longer open to you") and withheld == head
    listed, = team.get()["items"]
    assert listed.pop("withheld") and listed == head and team.ask(out["id"], 0, status=404)
    # The person can still delete it, and has it again when the repository is open to them again.
    team.lists({"tools": BOTH})
    assert team.get(f"/{out['id']}") == out


def test_each_citation_is_named_as_people_call_it(team):
    team.replies(says(("One.", METRIC, STATUS), ("Two.", "lineage:" + METRIC, "policy:7", "metric:", "licenses")))
    assert team.run()["names"] == {
        METRIC: "Active licenses", STATUS: "Licenses › Status", "lineage:" + METRIC: "Active licenses"}


def test_a_definition_that_changed_since_is_marked(seeded, team):
    out = team.run()
    assert METRIC in out["names"]
    publish("dataset", "licenses", store.published_model().dataset("licenses") | {"row_meaning": "One license"})
    publish("metric", "active_licenses", None)
    kept = team.get(f"/{out['id']}")
    assert [(one["id"], one["now"]) for one in kept["evidence"]] == [
        (METRIC, "gone"), (DATASET, "changed"), ("value_mapping:license_status", "same")]
    assert kept["names"] == {}  # what was cited is no longer published
    assert kept["statements"] == out["statements"] and kept["catalog_version"] == out["catalog_version"]


def test_a_list_of_investigations_is_paged_and_searched(team):
    team.replies(lambda request: COUNTED)
    for n in range(5):
        team.run(ref=METRIC if n % 2 else DATASET, question=f"Question {n}: 100%_sure?")
    first = team.get(limit=2)
    then = team.get(limit=2, cursor=first["next"])
    last = team.get(limit=2, cursor=then["next"])
    assert [one["question"][9] for page in (first, then, last) for one in page["items"]] == list("43210")
    assert first["total"] == 5 and last["next"] is None
    assert [one["question"][9] for one in team.get(ref=METRIC)["items"]] == list("31")
    assert [one["question"][9] for one in team.get(q="question 2")["items"]] == ["2"] and team.get(q="100%_")["total"] == 5
    assert team.get(q="active LIC")["total"] == 2 and team.get(q="100_%")["total"] == 0


def test_investigations_are_kept_as_long_as_conversations(team, monkeypatch):
    out = team.run()
    assert history.prune(30) == 0 and team.get()["total"] == 1
    monkeypatch.setattr(history, "timestamp", lambda moment=None, real=history.timestamp: "2099-01-01T00:00:00.000Z")
    assert runs._quietly(history.prune, 30) == 1 and team.get()["total"] == 0 and team.get(f"/{out['id']}", status=404)


# ---------------------------------------------------------------- asking the owner

def test_an_open_point_is_sent_to_who_can_settle_it_and_the_answer_comes_back(seeded, team):
    team.replies(says(("It counts A.", METRIC), open_points=[{"text": "Is a\nsuspended license active?", "about": METRIC}, {"text": "What is policy 7?"}]))
    out = team.run()
    assert [(one["kind"], one["about"], one["question"]) for one in out["open_points"]] == [
        ("codes", STATUS, None), ("model", METRIC, None), ("model", "", None)]
    sent = team.ask(out["id"], 0, note="Needed for\nthe yearly report.")
    question = store.get_question(sent["id"])
    assert (question["about"], question["text"], question["ask_role"], question["asked_by"]) == (STATUS, CODES, "business_owner", "m.chen")
    assert question["background"] == ("m.chen asked “What counts?” about “Active licenses”, and this was left open. "
                                      "They add: Needed for the yearly report.")
    assert sent == {"id": question["id"], "status": "open", "answer": None, "created": True}
    # What is about nothing the run had is asked about what the investigation started from.
    assert store.get_question(team.ask(out["id"], 2)["id"])["about"] == METRIC
    store.answer_question(question["id"], "S means suspended.", "a.patel")
    assert team.get(f"/{out['id']}")["open_points"][0]["question"] == {"id": question["id"], "status": "answered", "answer": "S means suspended."}


def test_one_question_is_asked_once_however_many_come_to_it(seeded, team):
    team.replies(COUNTED, COUNTED)
    mine, theirs = team.run(), team.run(who=PATEL)
    first = team.ask(mine["id"], 0)
    assert team.ask(mine["id"], 0) == first | {"created": False} == team.ask(theirs["id"], 0, who=PATEL)
    assert len(store.page_questions("open", None, STATUS)["items"]) == 1
    # Both see the one question on their own investigation.
    assert team.get(f"/{theirs['id']}", who=PATEL)["open_points"][0]["question"]["id"] == first["id"]


def test_only_an_open_point_about_something_published_can_be_asked(seeded, team):
    team.replies(says(("It counts A.", METRIC), open_points=[{"text": "Is a suspended license active?", "about": METRIC}]))
    out = team.run()
    assert "no such open point" in team.ask(out["id"], 7, status=404)["detail"] and team.ask(out["id"], -1, status=422)
    publish("metric", "active_licenses", None)
    assert "no longer published" in team.ask(out["id"], 1, status=409)["detail"] and team.ask("RUN-none", 0, status=404)


# ---------------------------------------------------------------- behind a gateway

def test_a_viewer_behind_a_gateway_has_their_investigations_and_nothing_else(seeded, team, monkeypatch):
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "gateway-fixture")
    chen = CHEN | {"X-Catalog-Gateway-Key": "gateway-fixture"}
    out = team.run(who=chen)
    assert team.get(f"/{out['id']}", who=chen) == out and team.ask(out["id"], 0, who=chen)["created"]
    assert team.http.delete(f"/api/investigations/{out['id']}", headers=chen).status_code == 200
    team.run(team.previewed(chen), who=CHEN, status=403)
    for method, path in (("PUT", f"/api/investigations/{out['id']}"), ("POST", "/api/investigationsx"), ("DELETE", "/api/runs/x"),
                         ("GET", f"/api/runs/{out['id']}"), ("POST", "/api/questions")):
        assert team.http.request(method, path, json={}, headers=chen).status_code == 403, path
