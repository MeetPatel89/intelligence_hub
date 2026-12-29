"""A person's own chat model: their GitHub Copilot in place of the deployment's model, for their calls alone."""
import json

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from catalog_api import personal
from catalog_api.app import app
from catalog_api.settings import Settings
from catalog_api.wiring import open_services
from ihub_copilot import Runtime
from ihub_copilot.testing import FakeSdk, listed
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_providers import HttpTransport
from ihub_semantic import ai, chat_choice
from ihub_semantic.budgets import RunBudget
from ihub_semantic.db import catalog_conn
from ihub_semantic.storage.tables import model_calls

DOMAIN = "producer_licensing"
LISTED = {"type": "rows", "dataset": "licenses", "limit": 100}
DOE, KIM = {"X-User": "j.doe", "X-Role": "developer"}, {"X-User": "r.kim", "X-Role": "reviewer"}
SMALL = {"provider": "copilot", "model": "small"}


@pytest.fixture
def copilot(tmp_path):
    """A Copilot runtime on a stand-in for the SDK, signed in as octo, whose model plans a list of licenses."""
    sdk = FakeSdk(script=lambda session, heard: ("text", json.dumps(LISTED)),
                  models=[listed("auto", window=None, prices=None, state=None), listed("small", "Small"),
                          listed("big", "Big", prices=(100.0, 500.0, 10.0)), listed("free", "Free", prices=None),
                          listed("mute", "Mute", tools=False), listed("held", "Held", state="disabled")])
    runtime = Runtime(tmp_path / "copilot-home", sdk=sdk, env={})
    personal.use_runtime(runtime)
    yield sdk
    personal.use_runtime(None)
    runtime.close()


@pytest.fixture(autouse=True)
def nothing_remembered():
    personal.forget()  # every test starts from a new catalog, where nobody has chosen
    yield
    personal.forget()


def http(method, path, headers=DOE, services=None, **options):
    with ai.use(services or ai.Services()):
        return TestClient(app).request(method, path, headers=headers, **options)


def ask(headers=DOE, services=None, **more):
    return http("POST", "/api/ask", headers, services,
                json={"domain": DOMAIN, "question": "List the licenses", "planner": "llm", **more})


def planned():
    return FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(LISTED)))])


def test_nobody_chose_so_a_request_runs_on_the_deployments_model():
    deployment = ai.Services(chat=planned())
    status = http("GET", "/api/status", services=deployment).json()
    assert status["llm"]["model"] == deployment.chat.model_id
    assert status["chat"] == http("GET", "/api/me/chat", services=deployment).json() == {
        "choice": {"provider": "deployment", "model": None}, "deployment": {"model": deployment.chat.model_id},
        # No runtime was given to this test, and a test never starts the one of the machine it runs on.
        "copilot": {"offered": False, "reason": "A test runs on no Copilot sign-in.", "how": None},
        "embedding": {"model": None, "provider": None, "provider_name": None, "local": False}}
    assert http("GET", "/api/me/chat/copilot").status_code == 409
    assert http("PUT", "/api/me/chat", json=SMALL).status_code == 409
    assert ask(services=deployment).json()["row_count"] == 100 and len(deployment.chat.requests) == 1


def test_a_deployment_without_the_copilot_runtime_offers_nobody_their_own_and_says_why(tmp_path, monkeypatch):
    from ihub_copilot.runtime import NO_RUNTIME

    # An image built without the runtime: none is kept where the SDK looks, and it may download none.
    monkeypatch.setenv("COPILOT_CLI_EXTRACT_DIR", str(tmp_path / "nothing-baked"))
    monkeypatch.setenv("COPILOT_SKIP_CLI_DOWNLOAD", "1")
    monkeypatch.delenv("COPILOT_CLI_PATH", raising=False)
    for mode, setting in (("demo", ""), ("demo", "connect"), ("trusted_proxy", "")):
        monkeypatch.setenv("CATALOG_IDENTITY_MODE", mode)
        monkeypatch.setenv("CATALOG_COPILOT", setting)
        assert personal.way() == (None, NO_RUNTIME)
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "demo")
    told = http("GET", "/api/me/chat").json()["copilot"]
    assert told == {"offered": False, "reason": NO_RUNTIME, "how": None}
    # Nothing can be asked of Copilot, chosen or connected there, and each refusal gives the same reason.
    for method, path, body in (("GET", "/api/me/chat/copilot", None), ("PUT", "/api/me/chat", SMALL),
                               ("POST", "/api/me/copilot/connect", None)):
        refused = http(method, path, json=body)
        assert (refused.status_code, refused.json()["detail"]) == (409, NO_RUNTIME)
    # Someone who chose a Copilot model before runs on the deployment's model, and their request does not fail.
    chat_choice.put("j.doe", "copilot", "small")
    deployment = ai.Services(chat=planned())
    assert ask(services=deployment).json()["row_count"] == 100 and len(deployment.chat.requests) == 1
    # Turned off is the plainer reason, where it is also that.
    monkeypatch.setenv("CATALOG_COPILOT", "off")
    assert personal.way() == (None, "GitHub Copilot is turned off for this deployment.")


def test_a_person_chooses_a_model_of_their_copilot_and_their_calls_alone_run_on_it(copilot):
    assert http("GET", "/api/me/chat").json()["copilot"] == {"offered": True, "reason": None, "how": "machine"}
    assert copilot.clients == []  # saying that Copilot may be chosen starts nothing

    found = http("GET", "/api/me/chat/copilot").json()
    assert (found["signed_in"], found["login"]) == (True, "octo")
    # What the subscription lists, the ones that can be used first; `auto` names no model and is left out.
    assert [(m["id"], m["usable"]) for m in found["models"]] == [
        ("big", True), ("free", True), ("small", True), ("held", False), ("mute", False)]
    small = found["models"][2]
    # Ten credits for a million input tokens are ten cents.
    assert (small["name"], small["input_usd"], small["output_usd"], small["context_window"]) == ("Small", 0.1, 0.5, 1_000_000)
    assert [m["why"] for m in found["models"][3:]] == ["Not enabled for your subscription", "It cannot call the app's tools"]

    chosen = http("PUT", "/api/me/chat", json=SMALL).json()
    assert chosen["choice"] == SMALL and chosen["deployment"] == {"model": None}
    assert chat_choice.get("j.doe") == chat_choice.Choice("copilot", "small") and chat_choice.get("r.kim") is None

    # The deployment has no chat model. Their question is planned by their Copilot; a colleague's is not.
    assert http("GET", "/api/status").json()["llm"] == {
        "configured": True, "model": "copilot:small", "embeddings_configured": False, "tools": True, "json_output": True}
    answer = ask().json()
    assert answer["row_count"] == 100 and answer["notes"] == ["Planned by LLM; validated by the compiler."]
    (session,) = copilot.sessions
    assert session.options["model"] == "small" and "List the licenses" in session.heard[0]
    assert http("GET", "/api/status", KIM).json()["llm"]["configured"] is False
    theirs = ask(KIM).json()  # planned by the rules, as for anyone on a deployment with no chat model
    assert "Planned by LLM; validated by the compiler." not in theirs.get("notes", []) and len(copilot.sessions) == 1

    with catalog_conn() as c:
        calls = c.all(sa.select(model_calls.c.author, model_calls.c.model, model_calls.c.input_tokens,
                                model_calls.c.cost_micro_usd).order_by(model_calls.c.id))
    assert [tuple(call) for call in calls] == [("j.doe", "copilot:small", 10, 2)]  # ten tokens in and two out, in micro dollars
    by_model = http("GET", "/api/usage?group_by=author").json()["groups"]
    assert [(group["name"], group["calls"], group["unpriced_calls"]) for group in by_model] == [("j.doe", 1, 0)]


def test_a_streamed_run_keeps_the_model_of_the_person_who_started_it(copilot):
    http("PUT", "/api/me/chat", json=SMALL)
    res = ask({**DOE, "Accept": "text/event-stream"})
    assert res.headers["content-type"].startswith("text/event-stream") and '"row_count":100' in res.text.replace(" ", "")
    assert [session.options["model"] for session in copilot.sessions] == ["small"]


def test_choosing_the_deployment_again_forgets_the_choice(copilot):
    deployment = ai.Services(chat=planned())
    http("PUT", "/api/me/chat", json=SMALL, services=deployment)
    assert http("GET", "/api/status", services=deployment).json()["llm"]["model"] == "copilot:small"
    back = http("PUT", "/api/me/chat", json={"provider": "deployment"}, services=deployment).json()
    assert back["choice"] == {"provider": "deployment", "model": None} and chat_choice.get("j.doe") is None
    assert http("GET", "/api/status", services=deployment).json()["llm"]["model"] == deployment.chat.model_id
    assert ask(services=deployment).json()["row_count"] == 100 and copilot.sessions == []


def test_what_cannot_be_chosen_says_why(copilot, monkeypatch):
    assert http("PUT", "/api/me/chat", json={"provider": "copilot", "model": "nothing"}).json() == {
        "detail": "Your GitHub Copilot lists no model named nothing"}
    assert http("PUT", "/api/me/chat", json={"provider": "copilot", "model": "mute"}).json() == {
        "detail": "Mute cannot be used here: It cannot call the app's tools"}
    assert http("PUT", "/api/me/chat", json={"provider": "copilot", "model": "auto"}).status_code == 400
    assert http("PUT", "/api/me/chat", json={"provider": "openai", "model": "x"}).status_code == 422
    # A deployment that caps what a run may cost takes no model without a price.
    capped = ai.Services(budget=RunBudget(max_cost_micro_usd=50_000))
    refused = http("PUT", "/api/me/chat", json={"provider": "copilot", "model": "free"}, services=capped)
    assert (refused.status_code, refused.json()) == (400, {"detail": "A run cost cap requires configured prices for copilot:free"})
    assert http("PUT", "/api/me/chat", json=SMALL, services=capped).status_code == 200
    assert chat_choice.get("j.doe") == chat_choice.Choice("copilot", "small")

    copilot.login = None
    personal.runtime()._catalogs.clear()
    assert http("GET", "/api/me/chat/copilot").json() == {"how": "machine", "signed_in": False, "login": None, "models": []}
    assert http("PUT", "/api/me/chat", json={"provider": "copilot", "model": "big"}).json() == {
        "detail": "GitHub Copilot is not signed in"}

    # Turned off for the deployment: it is not offered, and a choice made before is not followed.
    monkeypatch.setenv("CATALOG_COPILOT", "off")
    told = http("GET", "/api/status").json()
    assert told["chat"]["copilot"] == {"offered": False, "reason": "GitHub Copilot is turned off for this deployment.", "how": None}
    assert told["chat"]["choice"]["provider"] == "deployment" and told["llm"]["configured"] is False
    assert http("GET", "/api/me/chat/copilot").status_code == 409


def test_a_server_that_takes_identities_from_a_gateway_never_uses_its_own_sign_in(copilot, monkeypatch):
    chat_choice.put("m.chen", "copilot", "small")  # as if chosen where it was offered
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "gateway-fixture")
    chen = {"X-Catalog-Gateway-Key": "gateway-fixture", "X-User": "m.chen", "X-Role": "viewer"}
    deployment = ai.Services(chat=planned())
    told = http("GET", "/api/status", chen, deployment).json()
    assert told["llm"]["model"] == deployment.chat.model_id and told["chat"]["choice"]["provider"] == "deployment"
    assert told["chat"]["copilot"]["offered"] is False
    # Someone who may only ask questions may still choose what their questions run on: refused here because
    # nothing is offered, not because of their role.
    refused = http("PUT", "/api/me/chat", chen, deployment, json=SMALL)
    assert (refused.status_code, refused.json()["detail"]) == (
        409, "This deployment is not set up for people to connect their GitHub Copilot.")
    assert ask(chen, deployment).json()["row_count"] == 100
    assert copilot.clients == [] and len(deployment.chat.requests) == 1


def test_a_choice_is_read_once_in_a_while_and_another_instances_is_followed(copilot, monkeypatch):
    reads, clock = [], [1000.0]
    get = chat_choice.get
    monkeypatch.setattr(chat_choice, "get", lambda name: reads.append(name) or get(name))
    monkeypatch.setattr(personal.time, "monotonic", lambda: clock[0])
    for _ in range(3):
        assert http("GET", "/api/status").json()["llm"]["configured"] is False
    assert reads == ["j.doe"]
    chat_choice.put("j.doe", "copilot", "big")  # written by another instance of the app
    assert http("GET", "/api/status").json()["llm"]["configured"] is False
    clock[0] += personal.CACHE_S + 1
    assert http("GET", "/api/status").json()["llm"]["model"] == "copilot:big" and reads == ["j.doe", "j.doe"]
    # What this instance writes is followed at once.
    http("PUT", "/api/me/chat", json={"provider": "deployment"})
    assert http("GET", "/api/status").json()["llm"]["configured"] is False and reads == ["j.doe", "j.doe"]


def test_the_deployments_embeddings_with_a_persons_copilot(copilot, tmp_path):
    """The pair a deployment with an embedding model and no chat model runs on: the question's vector comes
    from the model the deployment was configured with, on its account, and the plan from the person's own
    Copilot."""
    embedded = []

    def handle(request):
        assert request.headers["authorization"] == "Bearer api-fixture"
        assert str(request.url) == "https://gateway.invalid/v1/embeddings"
        sent = json.loads(request.content)
        assert sent["model"] == "text-embedding-3-small"
        embedded.extend(sent["input"])
        lowered = [text.lower() for text in sent["input"]]
        return httpx.Response(200, json={
            "data": [{"index": index, "embedding": [1.0, float("home" in text or "live" in text), float("license" in text)]}
                     for index, text in enumerate(lowered)],
            "usage": {"prompt_tokens": 3 * len(lowered)}})

    env = {"OPENAI_API_KEY": "api-fixture", "OPENAI_BASE_URL": "https://gateway.invalid/v1"}
    settings = Settings(None, "openai:text-embedding-3-small", {}, env)
    transport = HttpTransport(transport=httpx.MockTransport(handle))
    copilot.script = lambda session, heard: ("text", json.dumps({"type": "rows", "dataset": "producers", "limit": 5}))
    try:
        with open_services(settings, directory=tmp_path / "vectors", transport=transport) as deployment:
            told = http("PUT", "/api/me/chat", json=SMALL, services=deployment).json()
            # The provider is named as its plug-in says it is called, and a plug-in that says nothing by the
            # name it is selected with.
            assert told["embedding"] == {"model": "openai:text-embedding-3-small", "provider": "openai",
                                         "provider_name": "OpenAI", "local": False}
            answer = http("POST", "/api/ask", services=deployment, json={
                "domain": DOMAIN, "question": "where does each agent live", "planner": "llm", "trace": True}).json()
    finally:
        transport.close()
    assert answer["row_count"] == 5 and answer["trace"]["retrieval"][0]["mode"] == "hybrid"
    assert embedded.count("where does each agent live") == 1 and len(embedded) > 10  # the question, and the cards
    assert [session.options["model"] for session in copilot.sessions] == ["small"]
