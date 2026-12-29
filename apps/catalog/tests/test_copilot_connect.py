"""Connect GitHub Copilot: each person's own GitHub token on a server many people share, with a stand-in for
GitHub and for the Copilot SDK. No test here reaches GitHub, signs in or starts a runtime."""
import base64
from datetime import timedelta
import hashlib
import json
import os
import threading
import time
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from catalog_api import connect, personal
from catalog_api.app import app
from ihub_copilot import Runtime
from ihub_copilot.testing import FakeSdk, listed
from ihub_core import AuthenticationError, ChatResponse, Message, UnavailableError
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, chat_choice, connections
from ihub_semantic.db import catalog_conn
from ihub_semantic.storage import tables as T

DOMAIN = "producer_licensing"
LISTED = {"type": "rows", "dataset": "licenses", "limit": 100}
GATE = {"X-Catalog-Gateway-Key": "gateway-fixture"}
CHEN, KIM = {**GATE, "X-User": "m.chen", "X-Role": "viewer"}, {**GATE, "X-User": "r.kim", "X-Role": "reviewer"}
HOME = "https://catalog.test"
SMALL = {"provider": "copilot", "model": "small"}


class GitHub:
    """What GitHub answers a GitHub App: a code for a token pair, a refresh token for the next pair (ending the
    pair before it), who a token acts for, and the end of a token."""

    def __init__(self):
        self.codes, self.live, self.refreshes, self.calls, self.revoked = {}, {}, {}, [], []
        self.issued, self.down, self.slow, self.lasts = 0, False, 0.0, 28_800
        self.lock = threading.Lock()

    def authorize(self, url: str, login: str) -> str:
        """The person approves at GitHub: the address GitHub returns them to, on the app."""
        asked = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        assert url.startswith("https://github.com/login/oauth/authorize?") and asked["client_id"] == "Iv1.fixture"
        assert asked["redirect_uri"] == HOME + connect.CALLBACK and asked["code_challenge_method"] == "S256"
        code = f"code-{len(self.codes) + 1}"
        self.codes[code] = (login, asked["code_challenge"])
        return f"{connect.CALLBACK}?code={code}&state={asked['state']}"

    def _pair(self, login: str) -> dict:
        self.issued += 1
        access, refresh = f"ghu_{login}_{self.issued}", f"ghr_{login}_{self.issued}"
        self.live[access], self.refreshes[refresh] = login, (login, access)
        return {"access_token": access, "expires_in": self.lasts, "refresh_token": refresh,
                "refresh_token_expires_in": 15_897_600, "token_type": "bearer", "scope": ""}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if self.down:
            raise httpx.ConnectError("no route to GitHub")
        if request.url.path == "/login/oauth/access_token":
            sent = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
            assert (sent["client_id"], sent["client_secret"]) == ("Iv1.fixture", "app-secret-fixture")
            if sent.get("grant_type") == "refresh_token":
                time.sleep(self.slow)
                with self.lock:
                    found = self.refreshes.pop(sent["refresh_token"], None)
                    if found is None:
                        return httpx.Response(200, json={"error": "bad_refresh_token", "error_description": "no"})
                    self.live.pop(found[1], None)  # the pair before it ends with it
                    return httpx.Response(200, json=self._pair(found[0]))
            login, challenge = self.codes.pop(sent["code"], (None, None))
            proof = base64.urlsafe_b64encode(hashlib.sha256(sent.get("code_verifier", "").encode()).digest()).rstrip(b"=")
            if login is None or proof.decode() != challenge or sent["redirect_uri"] != HOME + connect.CALLBACK:
                return httpx.Response(200, json={"error": "bad_verification_code"})
            return httpx.Response(200, json=self._pair(login))
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if request.url.path == "/user":
            return (httpx.Response(200, json={"login": self.live[token]}) if token in self.live
                    else httpx.Response(401, json={"message": "Bad credentials"}))
        if request.method == "DELETE" and request.url.path == "/applications/Iv1.fixture/token":
            assert request.headers["Authorization"].startswith("Basic ")
            self.revoked.append(json.loads(request.content)["access_token"])
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def github(monkeypatch, tmp_path):
    """A server that takes its people from a gateway and has a GitHub App, GitHub, and a Copilot runtime on a
    stand-in for the SDK."""
    found = GitHub()
    for name, value in {"CATALOG_IDENTITY_MODE": "trusted_proxy", "CATALOG_GATEWAY_KEY": "gateway-fixture",
                        "COPILOT_APP_CLIENT_ID": "Iv1.fixture", "COPILOT_APP_CLIENT_SECRET": "app-secret-fixture",
                        "COPILOT_APP_CALLBACK": HOME + connect.CALLBACK, "COPILOT_TOKEN_KEY": connect.new_key()}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("COPILOT_APP_HOST", raising=False)
    monkeypatch.delenv("CATALOG_COPILOT", raising=False)
    monkeypatch.setattr(connect, "POLL_S", 0.01)
    found.sdk = FakeSdk(script=lambda session, heard: ("text", json.dumps(LISTED)),
                        models=[listed("small", "Small"), listed("big", "Big", prices=(100.0, 500.0, 10.0))], login=None)
    runtime = Runtime(None, sdk=found.sdk, env={})
    personal.use_runtime(runtime)
    connect.use_transport(httpx.MockTransport(found))
    yield found
    connect.use_transport(None)
    personal.use_runtime(None)
    runtime.close()


@pytest.fixture(autouse=True)
def nothing_remembered():
    personal.forget()
    yield
    personal.forget()


def http(method, path, headers=CHEN, services=None, **options):
    with ai.use(services or ai.Services()):
        return TestClient(app).request(method, path, headers=headers, follow_redirects=False, **options)


def ask(headers=CHEN, services=None):
    return http("POST", "/api/ask", headers, services,
                json={"domain": DOMAIN, "question": "List the licenses", "planner": "llm"})


def connected(github, headers=CHEN, login="octo-chen"):
    """Connect as `headers` names, approving at GitHub as `login`. Returns where the app sends the person."""
    url = http("POST", "/api/me/copilot/connect", headers).json()["url"]
    back = http("GET", github.authorize(url, login), headers)
    assert back.status_code == 303
    return back.headers["location"]


def kept(person="m.chen"):
    return connections.get(person, connect.PROVIDER)


def everything_stored() -> str:
    """Every row of the catalog's store, as text."""
    with catalog_conn() as c:
        return "\n".join(repr(tuple(row)) for table in T.CATALOG.sorted_tables for row in c.all(sa.select(table)))


def test_a_person_connects_their_own_github_and_their_calls_alone_carry_their_token(github):
    told = http("GET", "/api/me/chat").json()["copilot"]
    assert told == {"offered": True, "reason": None, "how": "connect"}
    # Someone who has connected nothing is told so without the runtime starting, and may not choose a model.
    assert http("GET", "/api/me/chat/copilot").json() == {"how": "connect", "signed_in": False, "login": None, "models": []}
    assert http("PUT", "/api/me/chat", json=SMALL).status_code == 409 and github.sdk.clients == []

    # m.chen may only ask questions, and may still connect: the choice is about their own requests.
    assert connected(github) == HOME + "/?copilot=connected"
    found = http("GET", "/api/me/chat/copilot").json()
    assert (found["how"], found["signed_in"], found["login"]) == ("connect", True, "octo-chen")
    assert [model["id"] for model in found["models"]] == ["big", "small"]
    assert github.sdk.listings == ["ghu_octo-chen_1"]  # the list is asked of Copilot as this person

    assert http("PUT", "/api/me/chat", json=SMALL).json()["choice"] == SMALL
    deployment = ai.Services(chat=FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(LISTED)))]))
    answer = ask(services=deployment).json()
    assert answer["row_count"] == 100 and answer["notes"] == ["Planned by LLM; validated by the compiler."]
    (session,) = github.sdk.sessions
    assert session.token["accessToken"] == "ghu_octo-chen_1" and 3_600 < session.token["expiresIn"] <= 28_800
    assert deployment.chat.requests == []

    # A colleague who connected nothing keeps the deployment's model, and their own Copilot page says so.
    assert ask(KIM, deployment).json()["row_count"] == 100
    assert len(deployment.chat.requests) == 1 and len(github.sdk.sessions) == 1
    assert http("GET", "/api/me/chat/copilot", KIM).json()["signed_in"] is False

    # Neither token is in the store as GitHub gave it, in a run's record, or in what the usage page reads.
    row = kept()
    assert row.login == "octo-chen" and row.access != "ghu_octo-chen_1" and row.refresh != "ghr_octo-chen_1"
    stored = everything_stored()
    runs = http("GET", "/api/runs", KIM).json()["runs"]
    records = "".join(http("GET", f"/api/runs/{run['id']}", KIM).text for run in runs)
    assert len(runs) == 2 and "List the licenses" in records
    for secret in ("ghu_octo-chen_1", "ghr_octo-chen_1", "app-secret-fixture"):
        assert secret not in stored and secret not in records


def test_what_comes_back_is_accepted_only_from_the_person_who_started_and_only_once(github):
    url = http("POST", "/api/me/copilot/connect").json()["url"]
    back = github.authorize(url, "octo-chen")
    # A link made for m.chen and opened by r.kim connects nobody: not r.kim to m.chen's GitHub account.
    refused = http("GET", back, KIM)
    assert (refused.status_code, refused.headers["location"]) == (303, HOME + "/?copilot=someone-else")
    assert kept() is None and kept("r.kim") is None and github.calls == []
    assert http("GET", back).headers["location"] == HOME + "/?copilot=connected"
    # GitHub takes a code once.
    again = http("GET", back).headers["location"]
    assert again == HOME + "/?copilot=refused" and kept().login == "octo-chen"

    # A state this server did not write, or one older than ten minutes, is refused before GitHub is asked.
    asked = len(github.calls)
    keys = connect.settings()[0].keys
    old = keys.encrypt_at_time(json.dumps({"p": "m.chen", "v": "v"}).encode(), int(time.time()) - connect.STATE_S - 5)
    for state in ("made-up", old.decode()):
        assert http("GET", f"{connect.CALLBACK}?code=code-9&state={state}").headers["location"] == HOME + "/?copilot=expired"
    # Declining at GitHub comes back with no code.
    assert http("GET", f"{connect.CALLBACK}?error=access_denied").headers["location"] == HOME + "/?copilot=declined"
    assert len(github.calls) == asked
    # GitHub not answering is said as that, and nothing is kept.
    github.down = True
    assert connected(github, KIM, "octo-kim") == HOME + "/?copilot=unreachable" and kept("r.kim") is None


def test_a_token_close_to_expiring_is_renewed_once_whoever_asks(github):
    github.lasts = 4_000  # less than the runtime wants plus the margin: renewed at the next call
    connected(github)
    github.lasts, github.slow = 28_800, 0.2
    before = kept()
    tokens, errors = [], []

    def call():
        try:
            tokens.append(connect.token("m.chen"))
        except Exception as exc:  # noqa: BLE001 - a failure in a thread is the test's failure
            errors.append(exc)
    threads = [threading.Thread(target=call) for _ in range(4)]  # as four instances of the app would
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert errors == [] and {token.value for token in tokens} == {"ghu_octo-chen_2"}
    assert [call for call in github.calls if call[1] == "/login/oauth/access_token"] == [("POST", "/login/oauth/access_token")] * 2
    after = kept()
    assert after.stamp != before.stamp and after.lease is None and after.refresh != before.refresh
    assert "ghu_octo-chen_2" in github.live and "ghu_octo-chen_1" not in github.live
    # With hours left nothing is asked of GitHub.
    asked = len(github.calls)
    assert connect.token("m.chen").expires_in > connect.RENEW_BELOW_S and len(github.calls) == asked


def test_a_renewal_github_refuses_disconnects_and_one_it_cannot_answer_does_not(github):
    github.lasts = 4_000
    connected(github)
    github.down = True
    # GitHub is unreachable and the token still lasts more than the runtime needs: the call goes on with it.
    assert connect.token("m.chen").value == "ghu_octo-chen_1" and kept().lease is None
    with catalog_conn() as c:  # an hour later it no longer does
        c.execute(T.connections.update().values(expires_at=(connections.now() + timedelta(seconds=600)).isoformat(timespec="seconds")))
    with pytest.raises(UnavailableError, match="could not be renewed: GitHub did not answer"):
        connect.token("m.chen")
    assert kept() is not None
    github.down = False
    github.refreshes.clear()  # revoked at GitHub by the person
    with pytest.raises(AuthenticationError, match="GitHub no longer accepts your Copilot connection"):
        connect.token("m.chen")
    assert kept() is None
    found = http("GET", "/api/me/chat/copilot").json()
    assert (found["how"], found["signed_in"]) == ("connect", False)


def test_disconnect_forgets_the_token_ends_it_at_github_and_goes_back_to_the_deployments_model(github):
    connected(github)
    http("GET", "/api/me/chat/copilot")
    http("PUT", "/api/me/chat", json=SMALL)
    told = http("DELETE", "/api/me/copilot").json()
    assert told["choice"] == {"provider": "deployment", "model": None}
    assert kept() is None and chat_choice.get("m.chen") is None and github.revoked == ["ghu_octo-chen_1"]
    assert http("GET", "/api/me/chat/copilot").json()["signed_in"] is False
    # Connecting again as another GitHub account lists that account's models anew.
    connected(github, login="octo-two")
    assert http("GET", "/api/me/chat/copilot").json()["login"] == "octo-two"
    assert github.sdk.listings == ["ghu_octo-chen_1", "ghu_octo-two_2"]


def test_connect_is_off_until_the_deployment_is_set_up_for_it(github, monkeypatch):
    monkeypatch.delenv("COPILOT_TOKEN_KEY")
    told = http("GET", "/api/me/chat").json()["copilot"]
    assert told == {"offered": False, "how": None,
                    "reason": "Connect GitHub Copilot is not set up completely: COPILOT_TOKEN_KEY is not set."}
    assert http("POST", "/api/me/copilot/connect").status_code == 409
    monkeypatch.setenv("COPILOT_TOKEN_KEY", "not-a-key")
    assert "COPILOT_TOKEN_KEY is not a key" in http("GET", "/api/me/chat").json()["copilot"]["reason"]
    monkeypatch.setenv("COPILOT_TOKEN_KEY", connect.new_key())
    monkeypatch.setenv("COPILOT_APP_CALLBACK", HOME + "/somewhere")
    assert "COPILOT_APP_CALLBACK must be this app's address" in http("GET", "/api/me/chat").json()["copilot"]["reason"]
    for name in connect.SETTINGS:
        monkeypatch.delenv(name)
    assert http("GET", "/api/me/chat").json()["copilot"]["reason"] == (
        "This deployment is not set up for people to connect their GitHub Copilot.")
    monkeypatch.setenv("CATALOG_COPILOT", "off")
    assert http("GET", "/api/me/chat").json()["copilot"]["reason"] == "GitHub Copilot is turned off for this deployment."


def test_a_key_that_changed_keeps_what_the_old_one_wrote_readable_while_both_are_set(github, monkeypatch):
    connected(github)
    old, new = os.environ["COPILOT_TOKEN_KEY"], connect.new_key()
    monkeypatch.setenv("COPILOT_TOKEN_KEY", f"{new}, {old}")  # the first encrypts, every one decrypts
    assert connect.token("m.chen").value == "ghu_octo-chen_1"
    monkeypatch.setenv("COPILOT_TOKEN_KEY", new)
    with pytest.raises(AuthenticationError, match="cannot be read with this deployment's key"):
        connect.token("m.chen")


def test_an_app_on_one_machine_can_try_connect_and_takes_the_person_from_the_state(github, monkeypatch):
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "demo")
    doe = {"X-User": "j.doe", "X-Role": "developer"}
    # A machine's own sign-in is the way there unless Connect is asked for.
    assert http("GET", "/api/me/chat", doe).json()["copilot"]["how"] == "machine"
    assert http("POST", "/api/me/copilot/connect", doe).status_code == 409
    monkeypatch.setenv("CATALOG_COPILOT", "connect")
    url = http("POST", "/api/me/copilot/connect", doe).json()["url"]
    # GitHub returns the browser with no header naming a persona.
    back = http("GET", github.authorize(url, "octo-doe"), {})
    assert back.headers["location"] == HOME + "/?copilot=connected" and kept("j.doe").login == "octo-doe"
