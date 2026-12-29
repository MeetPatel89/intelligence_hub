"""Connect GitHub Copilot: a person's own GitHub token, on a server many people share.

A deployment registers a GitHub App, an application its people authorize at GitHub. Connect sends a person
there. GitHub sends them back with a code, which this server exchanges for a token that acts for that person
alone, and their model calls then run on their own Copilot subscription (`personal`).

The token and the refresh token GitHub gives with it are kept in the app's store (`ihub_semantic.connections`)
encrypted under `COPILOT_TOKEN_KEY`. Neither is written to a log, a run record or telemetry: this module
passes them to GitHub and to the Copilot runtime and nowhere else, and no message it raises carries one.

GitHub's token lasts eight hours and the Copilot runtime wants more than one hour of it, so `token` renews one
that is close to that. Renewing spends the refresh token, so of all the instances of the app one renews, under
a lease on the row, and the others wait for what it wrote.
"""
from __future__ import annotations

import base64
import contextvars
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib
import json
import os
import secrets
import ssl
import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
import httpx

from ihub_core import AuthenticationError, UnavailableError
from ihub_copilot import Token
from ihub_semantic import connections

PROVIDER = "copilot"
CALLBACK = "/api/me/copilot/callback"
SETTINGS = ("COPILOT_APP_CLIENT_ID", "COPILOT_APP_CLIENT_SECRET", "COPILOT_APP_CALLBACK", "COPILOT_TOKEN_KEY")
# How long a person has at GitHub between Connect and coming back.
STATE_S = 600
# The Copilot runtime asks for a token that lasts more than an hour. One with less than this left is renewed.
RUNTIME_NEEDS_S, RENEW_BELOW_S = 3_660, 5_400
# One caller renews a token for at most this long, which is longer than GitHub is given to answer, so the lease
# cannot run out under a renewal. The others wait for what it wrote at most `WAIT_S`.
LEASE_S, WAIT_S, POLL_S = 30, 20.0, 0.25
# What the runtime is told of a token of an App whose tokens do not expire.
UNEXPIRING_S = 8 * 3_600
HTTP_TIMEOUT_S = 15.0

_transport: httpx.BaseTransport | None = None


class Refused(Exception):
    """GitHub, or this server, did not accept what came back. `kind` is one of a few words the page turns
    into a sentence: nothing a link can carry is shown to a person as the app's own words."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class Unreachable(Exception):
    """GitHub did not answer."""


@dataclass(frozen=True)
class App:
    """The GitHub App of this deployment, as its settings give it."""
    client_id: str
    client_secret: str = field(repr=False)
    callback: str
    host: str
    api: str
    keys: MultiFernet = field(repr=False)

    @property
    def home(self) -> str:
        """Where the app is served, which a person is returned to: the callback address without its path."""
        return self.callback[:-len(CALLBACK)] + "/"


def use_transport(transport: httpx.BaseTransport | None) -> None:
    """Answer this module's requests to GitHub from `transport`: a test's stand-in for GitHub."""
    global _transport
    _transport = transport


def settings(env=None) -> tuple[App | None, str | None]:
    """The GitHub App people connect through and, when Connect cannot be offered, why."""
    env = os.environ if env is None else env
    values = tuple((env.get(name) or "").strip() for name in SETTINGS)
    return _settings(*values, (env.get("COPILOT_APP_HOST") or "").strip(), (env.get("COPILOT_APP_API") or "").strip())


@lru_cache(maxsize=4)
def _settings(client_id, client_secret, callback, key, host, api) -> tuple[App | None, str | None]:
    given = (client_id, client_secret, callback, key)
    if not any(given):
        return None, "This deployment is not set up for people to connect their GitHub Copilot."
    missing = [name for name, value in zip(SETTINGS, given) if not value]
    if missing:
        return None, f"Connect GitHub Copilot is not set up completely: {', '.join(missing)} is not set."
    try:
        keys = MultiFernet([Fernet(part.strip().encode()) for part in key.split(",") if part.strip()])
    except ValueError:
        return None, "Connect GitHub Copilot is not set up: COPILOT_TOKEN_KEY is not a key this app can encrypt with."
    address = urlsplit(callback)
    if address.scheme not in ("http", "https") or not address.netloc or address.path != CALLBACK or address.query:
        return None, f"Connect GitHub Copilot is not set up: COPILOT_APP_CALLBACK must be this app's address followed by {CALLBACK}."
    host = (host or "https://github.com").rstrip("/")
    site = urlsplit(host)
    if site.scheme != "https" or not site.netloc:
        return None, "Connect GitHub Copilot is not set up: COPILOT_APP_HOST must be an https address."
    api = (api or f"https://api.{site.netloc}").rstrip("/")
    return App(client_id, client_secret, callback, host, api, keys), None


def new_key() -> str:
    """A key for `COPILOT_TOKEN_KEY`."""
    return Fernet.generate_key().decode()


def _client() -> httpx.Client:
    if _transport is not None:
        return httpx.Client(transport=_transport, timeout=HTTP_TIMEOUT_S)
    bundle = (os.environ.get("IHUB_CA_BUNDLE") or "").strip() or None
    return httpx.Client(timeout=HTTP_TIMEOUT_S, proxy=(os.environ.get("IHUB_HTTP_PROXY") or "").strip() or None,
                        verify=ssl.create_default_context(cafile=bundle))


def _seal(app: App, secret: str | None) -> str | None:
    return None if secret is None else app.keys.encrypt(secret.encode()).decode()


def _open(app: App, sealed: str) -> str:
    try:
        return app.keys.decrypt(sealed.encode()).decode()
    except InvalidToken:
        raise AuthenticationError("Your GitHub Copilot connection cannot be read with this deployment's key. "
                                  "Connect it again.") from None


# ------------------------------------------------------------ connecting

def begin(app: App, person: str) -> str:
    """The address at GitHub where `person` authorizes the App. What comes back is accepted from them alone,
    and only for `STATE_S` seconds: the state carries who started, encrypted, and the secret half of a
    proof (PKCE) that the code GitHub issues can be exchanged only by this server."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = app.keys.encrypt(json.dumps({"p": person, "v": verifier}).encode()).decode()
    return f"{app.host}/login/oauth/authorize?" + urlencode({
        "client_id": app.client_id, "redirect_uri": app.callback, "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})


def finish(app: App, code: str, state: str, person: str | None) -> connections.Connection:
    """Exchange the code GitHub returned `person` with and keep their token. `person` is who the request
    came from; None only where the app does not authenticate its people, and the state alone says who."""
    try:
        started = json.loads(app.keys.decrypt(state.encode(), ttl=STATE_S))
        who, verifier = started["p"], started["v"]
    except (InvalidToken, ValueError, KeyError, TypeError):
        raise Refused("expired", "This authorization did not start here, or took longer than ten minutes.") from None
    if person is not None and who != person:
        raise Refused("someone-else", "This authorization was started by someone else.")
    reply = _exchange(app, {"code": code, "redirect_uri": app.callback, "code_verifier": verifier})
    return _keep(app, who, reply, _login(app, reply["access_token"]))


def _exchange(app: App, fields: dict) -> dict:
    """Ask GitHub for a token: for a code, or for a refresh token. Raises `Refused` with GitHub's reason."""
    try:
        with _client() as client:
            answer = client.post(f"{app.host}/login/oauth/access_token", headers={"Accept": "application/json"},
                                 data={"client_id": app.client_id, "client_secret": app.client_secret, **fields})
        reply = answer.json() if answer.status_code < 500 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise Unreachable(f"GitHub did not answer ({type(exc).__name__})") from None  # the request held secrets
    if reply is None:
        raise Unreachable(f"GitHub answered {answer.status_code}")
    if not isinstance(reply, dict) or not isinstance(reply.get("access_token"), str) or not reply["access_token"]:
        error = reply.get("error") if isinstance(reply, dict) else None
        named = isinstance(error, str) and error.replace("_", "").isalnum() and len(error) <= 60
        raise Refused("refused", f"GitHub refused ({error})" if named else "GitHub refused")
    return reply


def _login(app: App, access: str) -> str | None:
    """The GitHub account a token acts for, to show the person which one they connected. None if not told."""
    try:
        with _client() as client:
            answer = client.get(f"{app.api}/user", headers={"Authorization": f"Bearer {access}",
                                                            "Accept": "application/vnd.github+json"})
        login = answer.json().get("login") if answer.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return login[:100] if isinstance(login, str) and login else None


def _after(seconds) -> datetime | None:
    return connections.now() + timedelta(seconds=int(seconds)) if isinstance(seconds, (int, float)) and seconds > 0 else None


def _keep(app: App, person: str, reply: dict, login: str | None) -> connections.Connection:
    refresh = reply.get("refresh_token") if isinstance(reply.get("refresh_token"), str) else None
    return connections.put(person, PROVIDER, login=login, access=_seal(app, reply["access_token"]),
                           refresh=_seal(app, refresh or None), expires_at=_after(reply.get("expires_in")),
                           refresh_expires_at=_after(reply.get("refresh_token_expires_in")))


# ------------------------------------------------------------ what a person has

def status(person: str) -> dict:
    found = connections.get(person, PROVIDER)
    return {"connected": found is not None, "login": found.login if found else None}


def disconnect(app: App | None, person: str) -> bool:
    """Forget a person's token and ask GitHub to end it. True when there was one."""
    found = connections.get(person, PROVIDER)
    if found is None or not connections.remove(person, PROVIDER):
        return False
    if app is not None:
        try:
            access = _open(app, found.access)
            with _client() as client:
                client.request("DELETE", f"{app.api}/applications/{app.client_id}/token",
                               auth=(app.client_id, app.client_secret), json={"access_token": access},
                               headers={"Accept": "application/vnd.github+json"})
        except (httpx.HTTPError, AuthenticationError):
            pass  # it is gone from here, and expires at GitHub within eight hours
    return True


# ------------------------------------------------------------ the token of a call

def token(person: str) -> Token:
    """The token `person`'s model calls run on, renewed first when it is close to expiring. The Copilot
    runtime asks from a thread of its own: this reads the store in a transaction of its own, never a request's."""
    return contextvars.Context().run(_token, person)


def _left(found: connections.Connection) -> float | None:
    return None if found.expires_at is None else (found.expires_at - connections.now()).total_seconds()


def _token(person: str) -> Token:
    app, reason = settings()
    if app is None:
        raise AuthenticationError(reason)
    deadline = time.monotonic() + WAIT_S
    while True:
        found = connections.get(person, PROVIDER)
        if found is None:
            raise AuthenticationError("Your GitHub Copilot is not connected. Connect it under Your model.")
        left = _left(found)
        if left is None:
            return Token(_open(app, found.access), UNEXPIRING_S)
        now = connections.now()
        if left > RENEW_BELOW_S:
            return Token(_open(app, found.access), int(left))
        if found.refresh is None or (found.refresh_expires_at is not None and found.refresh_expires_at <= now):
            if left > RUNTIME_NEEDS_S:
                return Token(_open(app, found.access), int(left))
            connections.remove(person, PROVIDER, stamp=found.stamp)
            raise AuthenticationError("Your GitHub Copilot connection has expired. Connect it again under Your model.")
        holder = uuid4().hex
        if not found.leased(now) and connections.lease(found, holder, now + timedelta(seconds=LEASE_S)):
            renewed = _renew(app, found, holder, left)
            if renewed is not None:
                return renewed
            continue
        # Another caller is renewing, and GitHub ends the token in hand the moment it does: wait for the new one.
        if time.monotonic() > deadline:
            raise UnavailableError("Your GitHub Copilot connection is being renewed. Try again in a moment.")
        time.sleep(POLL_S)


def _renew(app: App, found: connections.Connection, holder: str, left: float) -> Token | None:
    """Spend the refresh token for a new pair, as the one caller that holds the lease. None when the lease ran
    out before the pair was written: the row is read again."""
    try:
        reply = _exchange(app, {"grant_type": "refresh_token", "refresh_token": _open(app, found.refresh)})
    except Unreachable as exc:
        connections.release(found, holder)
        if left > RUNTIME_NEEDS_S:
            return Token(_open(app, found.access), int(left))  # still good for this call; renewed at a later one
        raise UnavailableError(f"Your GitHub Copilot connection could not be renewed: {exc}") from None
    except (Refused, AuthenticationError):
        connections.remove(found.person, PROVIDER, stamp=found.stamp)
        raise AuthenticationError("GitHub no longer accepts your Copilot connection. Connect it again under "
                                  "Your model.") from None
    expires = _after(reply.get("expires_in"))
    refresh = reply.get("refresh_token") if isinstance(reply.get("refresh_token"), str) else None
    written = connections.renew(found, holder, access=_seal(app, reply["access_token"]),
                                refresh=_seal(app, refresh or None), expires_at=expires,
                                refresh_expires_at=_after(reply.get("refresh_token_expires_in")))
    if not written:
        return None
    return Token(reply["access_token"], int(reply["expires_in"]) if expires else UNEXPIRING_S)
