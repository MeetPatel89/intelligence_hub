"""Each person's own chat model.

A deployment has one chat model, or none, and one embedding model, set by whoever configures it. A person
may run their own model calls on their GitHub Copilot subscription instead: the choice is theirs alone
(`ihub_semantic.chat_choice`), and a request of theirs gets the deployment's services with the chat model
replaced by a Copilot client for their account. The embedding model, the index and every budget stay the
deployment's. Work that outlives the request keeps the services the request had.

Whose Copilot: with `CATALOG_IDENTITY_MODE=demo` the app runs on a person's own machine, and it is that
machine's Copilot sign-in. A server that takes identities from a gateway never uses a sign-in of its own:
each person connects their own GitHub account there (`connect`), and their calls carry their own token.
"""
from __future__ import annotations

import dataclasses
import os
import threading
import time

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from ihub_core import AuthenticationError, MissingDependencyError, ProviderError, provider_name
from ihub_copilot import (MACHINE, Account, CopilotChat, CopilotModel, Runtime, machine_runtime, runtime_missing,
                          server_runtime)
from ihub_semantic import ai, chat_choice

from . import connect
from .auth import current_user

DEPLOYMENT, COPILOT = "deployment", "copilot"
# Whose Copilot a person's calls run on: the sign-in of the machine the app runs on, or the GitHub account
# they connected on a server.
SIGN_IN, CONNECT = "machine", "connect"
# A person's choice is read from the store at most this often for their requests: what another instance of
# the app wrote is followed within it, and what this one wrote at once.
CACHE_S, CACHE_PEOPLE = 15.0, 5_000
# The first call starts the Copilot runtime, which a machine that has not run it before downloads first.
START_S = 180.0

router = APIRouter()
_lock = threading.Lock()
_choices: dict[str, tuple[float, chat_choice.Choice | None]] = {}
_given: Runtime | None = None


def use_runtime(runtime: Runtime | None) -> None:
    """Give the Copilot runtime people's calls run on, in place of the one of this machine's sign-in."""
    global _given
    _given = runtime
    forget()


def forget() -> None:
    with _lock:
        _choices.clear()


def way() -> tuple[str | None, str | None]:
    """How people here use their own GitHub Copilot (`SIGN_IN` or `CONNECT`) and, when they cannot, why.

    `CATALOG_COPILOT=connect` makes an app on one machine use Connect too, to try the flow there."""
    setting = (os.environ.get("CATALOG_COPILOT") or "").strip().lower()
    if setting in ("off", "false", "0", "no"):
        return None, "GitHub Copilot is turned off for this deployment."
    if _given is None and (absent := runtime_missing()):
        return None, absent  # as in an image built without the runtime: nothing to start, whoever signs in
    found = SIGN_IN if _demo() and setting != CONNECT else CONNECT
    if found == CONNECT:
        app, reason = connect.settings()
        if app is None:
            return None, reason
    if _given is None and (os.environ.get("PYTEST_VERSION") or os.environ.get("CATALOG_TESTING")):
        return None, "A test runs on no Copilot sign-in."  # nor starts the runtime of the machine it runs on
    return found, None


def offered() -> tuple[bool, str | None]:
    """Whether people here may use their own GitHub Copilot and, when they may not, why."""
    found, reason = way()
    return found is not None, reason


def _demo() -> bool:
    return os.environ.get("CATALOG_IDENTITY_MODE", "demo") == "demo"


def runtime() -> Runtime:
    return _given or (machine_runtime(os.environ) if way()[0] == SIGN_IN else server_runtime(os.environ))


def account(person: str) -> Account:
    """Whose Copilot a person's calls run on: this machine's sign-in, for whoever uses the app on it, or on a
    server the GitHub account that person connected. Their token is read when a call needs it, never before."""
    if way()[0] == SIGN_IN:
        return MACHINE
    return Account(person, token=lambda: connect.token(person))


def person(request: Request) -> str:
    """Who is asking, as `auth.current_user` names them."""
    identity = getattr(request.state, "identity", None)
    return identity["name"] if identity else request.headers.get("X-User") or "j.doe"


def remembered(name: str) -> tuple[bool, chat_choice.Choice | None]:
    """A person's choice as last read, when that was recent enough to go by."""
    with _lock:
        kept = _choices.get(name)
    return (True, kept[1]) if kept and time.monotonic() - kept[0] < CACHE_S else (False, None)


def _remember(name: str, chosen: chat_choice.Choice | None) -> None:
    with _lock:
        _choices.pop(name, None)
        _choices[name] = (time.monotonic(), chosen)
        while len(_choices) > CACHE_PEOPLE:
            del _choices[next(iter(_choices))]


def choice(name: str) -> chat_choice.Choice | None:
    found, chosen = remembered(name)
    if not found:
        chosen = chat_choice.get(name)
        _remember(name, chosen)
    return chosen


def services_for(name: str, services: ai.Services, chosen: chat_choice.Choice | None) -> ai.Services:
    """The services of one person's request: the deployment's, with the chat model they chose for themselves."""
    if chosen is None or chosen.provider != COPILOT or not offered()[0]:
        return services
    chat = CopilotChat(chosen.model, runtime=runtime(), account=account(name), model_id=f"{COPILOT}:{chosen.model}",
                       telemetry=services.telemetry,
                       effort=(os.environ.get("COPILOT_REASONING_EFFORT") or "").strip() or None)
    return dataclasses.replace(services, chat=chat)


def summary(request: Request, deployment: ai.Services) -> dict:
    """What a person is told about their model without asking Copilot anything: what they chose, what the
    deployment has, and the embedding model, which is the deployment's whatever they choose."""
    chosen = choice(person(request))
    how, reason = way()
    may = how is not None
    own = chosen is not None and chosen.provider == COPILOT and may
    embedder = deployment.embedder if deployment.store is not None else None
    name = embedder.model_id if embedder else None
    provider = name.partition(":")[0] if name else None
    return {"choice": {"provider": COPILOT, "model": chosen.model} if own else {"provider": DEPLOYMENT, "model": None},
            "deployment": {"model": deployment.chat.model_id if deployment.chat else None},
            "copilot": {"offered": may, "reason": reason, "how": how},
            # `local` is a model inside this server: a question embedded by it is sent nowhere. Elsewhere it is
            # sent to the provider, named as its plug-in says it is called.
            "embedding": {"model": name, "provider": provider,
                          "provider_name": provider_name(provider) if provider else None,
                          "local": bool(name) and name.startswith("fastembed:")}}


def _deployment(request: Request) -> ai.Services:
    """The services every request starts from, before a person's own choice."""
    return getattr(request.state, "deployment", None) or ai.current()


def _listed(model: CopilotModel) -> dict:
    prices = model.prices
    return {"id": model.id, "name": model.name, "vendor": model.vendor, "context_window": model.context_window,
            "max_output_tokens": model.max_output_tokens,
            # US dollars for a million tokens, from the credits GitHub lists.
            "input_usd": float(prices.input) if prices else None, "output_usd": float(prices.output) if prices else None,
            "usable": model.enabled and model.tools,
            "why": None if model.enabled and model.tools else
            "Not enabled for your subscription" if not model.enabled else "It cannot call the app's tools"}


def _ask_copilot(name: str) -> dict:
    """Who this person's Copilot is signed in as and the models it lists. Starts the runtime, except for
    someone who has connected nothing."""
    how, reason = way()
    if how is None:
        raise HTTPException(409, reason)
    absent = {"how": how, "signed_in": False, "login": None, "models": []}
    try:
        if how == CONNECT:
            state = connect.status(name)
            if not state["connected"]:
                return absent
            using = runtime()
        else:
            using = runtime()
            state = using.run(using.status(), timeout=START_S)
            if not state["signed_in"]:
                return absent
        models = using.run(using.models(account(name)), timeout=START_S)
    except AuthenticationError as exc:
        return {**absent, "why": str(exc)} if how == CONNECT else absent
    except (ProviderError, MissingDependencyError, RuntimeError, OSError) as exc:
        raise HTTPException(503, f"GitHub Copilot could not be reached from this server: {exc}") from exc
    return {"how": how, "signed_in": True, "login": state["login"],
            "models": sorted((_listed(model) for model in models), key=lambda m: (not m["usable"], m["name"].lower()))}


class ChoiceIn(BaseModel):
    provider: str = Field(pattern=f"^({DEPLOYMENT}|{COPILOT})$")
    model: str | None = Field(default=None, max_length=200)


@router.get("/api/me/chat")
def my_chat(request: Request):
    """What the caller's model calls run on, what they may choose, and the deployment's embedding model."""
    return summary(request, _deployment(request))


@router.get("/api/me/chat/copilot")
def my_copilot(request: Request, user=Depends(current_user)):
    """The caller's GitHub Copilot: whether it is signed in, as whom, and the models it lists with their
    limits and prices. The first call on a machine starts the Copilot runtime."""
    return _ask_copilot(user["name"])


@router.put("/api/me/chat")
def choose_chat(body: ChoiceIn, request: Request, user=Depends(current_user)):
    """Choose what the caller's own model calls run on: `deployment`, the model this deployment is configured
    with, or `copilot` with one of the models their GitHub Copilot lists. Nobody else's calls change."""
    name, deployment = user["name"], _deployment(request)
    if body.provider == DEPLOYMENT:
        chat_choice.clear(name)
        _remember(name, None)
        return summary(request, deployment)
    found = _ask_copilot(name)
    if not found["signed_in"]:
        raise HTTPException(409, "GitHub Copilot is not signed in")
    listed = next((model for model in found["models"] if model["id"] == body.model), None)
    if listed is None:
        raise HTTPException(400, f"Your GitHub Copilot lists no model named {body.model}")
    if not listed["usable"]:
        raise HTTPException(400, f"{listed['name']} cannot be used here: {listed['why']}")
    # A deployment that caps what a run may cost needs a price for every model a run can be on.
    chat = services_for(name, deployment, chat_choice.Choice(COPILOT, listed["id"])).chat
    for budget in (deployment.budget, deployment.describing):
        if budget is not None:
            budget.validate_prices(chat.model_id, chat.profile)
    _remember(name, chat_choice.put(name, COPILOT, listed["id"]))
    return summary(request, deployment)


def _connecting() -> connect.App:
    if way()[0] != CONNECT:
        raise HTTPException(409, way()[1] or "This app uses the GitHub Copilot sign-in of the machine it runs on.")
    return connect.settings()[0]


@router.post("/api/me/copilot/connect")
def connect_copilot(user=Depends(current_user)):
    """Start connecting the caller's GitHub Copilot: the address at GitHub to send them to. GitHub returns
    them to `/api/me/copilot/callback`, which accepts what comes back from them alone, within ten minutes."""
    return {"url": connect.begin(_connecting(), user["name"])}


@router.get("/api/me/copilot/callback", include_in_schema=False)
def copilot_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    """Where GitHub returns a person. Keeps their token and sends them back to the app, which says how it went."""
    app = _connecting()

    def back(outcome: str):
        # One of a few words, which the page turns into a sentence: a link cannot make the app say anything else.
        return RedirectResponse(app.home + "?" + urlencode({"copilot": outcome}), 303)
    if error or not code or not state:
        return back("declined")
    # Where identities are not authenticated (demo), the state alone says who started.
    identity = getattr(request.state, "identity", None)
    try:
        kept = connect.finish(app, code[:400], state[:2000], identity["name"] if identity else None)
    except connect.Refused as exc:
        return back(exc.kind)
    except connect.Unreachable:
        return back("unreachable")
    runtime().forget(account(kept.person))
    return back("connected")


@router.delete("/api/me/copilot")
def disconnect_copilot(request: Request, user=Depends(current_user)):
    """Forget the caller's GitHub token, end it at GitHub, and run their requests on the deployment's model."""
    name = user["name"]
    app = _connecting()
    connect.disconnect(app, name)
    runtime().forget(account(name))
    chat_choice.clear(name)
    _remember(name, None)
    return summary(request, _deployment(request))
