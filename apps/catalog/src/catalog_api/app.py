"""HTTP API. The current user and role come from X-User / X-Role headers (a stand-in for real auth)."""

from __future__ import annotations

from contextlib import asynccontextmanager
import difflib

import anyio
import logging
import os
import re
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, PositiveInt, model_validator
from sqlalchemy.exc import DBAPIError

from ihub_assets import SourceError
from ihub_semantic import (
    accounting, ai, asset_store, assistant, conversation, files, insight, progress, refs, removal, rename, runlog, seed, store,
    technical, tracing, trust, usage_ledger,
)
from ihub_semantic.budgets import BudgetStop
from ihub_semantic import config, storage
from ihub_semantic.sources import SourceNotReady, SourceTimeout, active_source
from ihub_semantic.compiler import PlanError, q
from ihub_semantic.compare import compare
from ihub_semantic.db import QueryRejected, catalog_transaction, run_source_query, source_foreign_keys
from ihub_semantic.describe import KIND_LABELS
from ihub_semantic.dictionary import Outdated, TooLarge
from ihub_semantic.diff import apply as apply_changes
from ihub_semantic.extract import DraftChanged, apply_options, extract, Extractor, seed_relationships
from ihub_semantic.model import Model
from ihub_semantic.models import json_schema, normalize
from ihub_semantic.runtime import ask, ask_query, example_from_answer
from ihub_semantic.validation import validate_structure
from ihub_semantic.yaml_io import ParseIssue, export_zip, parse_documents, read_upload, to_json, to_yaml

from . import assets, checking, conversations, discovery, investigations, modelview, personal, repositories, streaming
from .wiring import background_index, open_services
from .auth import current_user, editor, gateway_identity, remover
from .dictionary import router as dictionary_router, tables_router
from .review import router as review_router
from .runs import housekeeping, router as runs_router
from .studio import describe_object, router as studio_router
from ihub_semantic.studio.workflow import Stale
from ihub_semantic.studio.persistence import MissingSession, active_sessions


@asynccontextmanager
async def lifespan(app: FastAPI):
    with open_services() as services:
        seed.ensure_seeded()
        # Discovery and indexing start once the catalog exists and run beside requests; startup never waits for
        # them, and requests read the saved schema or say it is still being read.
        async with discovery.background_discovery():
            with background_index(services) as services:
                async with housekeeping(services.run_retention_days, services.conversation_retention_days):
                    yield {"services": services}


app = FastAPI(title="Semantic Catalog Prototype", lifespan=lifespan)


@app.middleware("http")
async def bind_services(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        try:
            request.state.identity = gateway_identity(request)
        except store.PermissionDenied as exc:
            return JSONResponse(status_code=403, content={"detail": str(exc)})
        identity = request.state.identity
        if identity and identity["role"] == "viewer":
            path = request.url.path
            # A viewer asks, investigates, reports, chooses what their own requests run on, and deletes their own
            # conversations and investigations.
            if ((request.method != "GET" and path not in ("/api/ask", "/api/corrections", "/api/me/chat", "/api/me/copilot",
                                                             "/api/me/copilot/connect")
                 and not (request.method in ("POST", "DELETE") and (path + "/").startswith("/api/investigations/"))
                 and not (request.method == "DELETE" and path.startswith("/api/conversations/"))) or
                    request.query_params.get("cs") or path.startswith((
                        "/api/technical", "/api/changesets/", "/api/proposals/", "/api/export", "/api/extract"))):
                return JSONResponse(status_code=403, content={"detail": "This workspace role has published answer access"})
        if identity and request.url.path == "/api/admin/reset":
            return JSONResponse(status_code=403, content={"detail": "Reset is disabled for managed workspaces"})
    services = getattr(request.state, "services", ai.current())
    if request.url.path.startswith("/api/"):
        # A person who chose a chat model of their own gets it for this request: see `personal`.
        request.state.deployment = services
        name = personal.person(request)
        known, chosen = personal.remembered(name)
        if not known:
            chosen = await anyio.to_thread.run_sync(personal.choice, name)
        services = personal.services_for(name, services, chosen)
    with ai.use(services):
        return await call_next(request)

USERS = [
    {"name": "a.patel", "role": "business_owner", "title": "Business owner — Producer Licensing"},
    {"name": "j.doe", "role": "developer", "title": "Developer — licensing data"},
    {"name": "r.kim", "role": "reviewer", "title": "Reviewer / steward"},
    {"name": "m.chen", "role": "viewer", "title": "Licensing analyst (runtime user)"},
]


app.include_router(studio_router)
app.include_router(runs_router)
app.include_router(dictionary_router)
app.include_router(tables_router)
app.include_router(review_router)
app.include_router(personal.router)
app.include_router(conversations.router)
app.include_router(assets.router)
app.include_router(investigations.router)


@app.exception_handler(MissingSession)
def _studio_missing(_: Request, exc: MissingSession):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(Stale)
@app.exception_handler(DraftChanged)
def _studio_conflict(_: Request, exc: Exception):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(SourceError)
def _repository_unread(_: Request, exc: SourceError):
    return JSONResponse(status_code=502, content={"detail": str(exc), "kind": exc.kind})


@app.exception_handler(asset_store.Busy)
@app.exception_handler(asset_store.Overtaken)
def _repository_busy(_: Request, exc: Exception):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(store.ConflictError)
def _conflict(_: Request, e: store.ConflictError):
    return JSONResponse(status_code=409, content={"detail": str(e), "conflicts": e.conflicts})


@app.exception_handler(store.PermissionDenied)
def _denied(_: Request, e: store.PermissionDenied):
    return JSONResponse(status_code=403, content={"detail": str(e)})


@app.exception_handler(ParseIssue)
def _parse(_: Request, e: ParseIssue):
    return JSONResponse(status_code=422, content={"detail": str(e), "errors": e.errors})


@app.exception_handler(ValueError)
def _value(_: Request, e: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(e)})


@app.exception_handler(Outdated)
def _outdated(_: Request, e: Outdated):
    # The catalog or the source moved on after a data dictionary was checked: the page checks it again.
    return JSONResponse(status_code=409, content={"detail": str(e)})


@app.exception_handler(TooLarge)
def _too_large(_: Request, e: TooLarge):
    return JSONResponse(status_code=413, content={"detail": str(e)})


@app.exception_handler(QueryRejected)
def _rejected(_: Request, e: QueryRejected):
    return JSONResponse(status_code=400, content={"detail": str(e)})


@app.exception_handler(BudgetStop)
def _budget_stop(_: Request, e: BudgetStop):
    return JSONResponse(status_code=422, content={"detail": str(e), "stop_reason": e.reason})


@app.exception_handler(SourceNotReady)
def _source_not_ready(_: Request, e: SourceNotReady):
    return JSONResponse(status_code=503, headers={"Retry-After": "5"},
                        content={"detail": str(e), "discovery": e.progress})


@app.exception_handler(SourceTimeout)
def _source_timeout(_: Request, e: SourceTimeout):
    return JSONResponse(status_code=504, content={"detail": (
        f"{e} The source answered, but too slowly. Saved tables are still served; see "
        "CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S and CATALOG_DISCOVERY_BATCH in docs/scale.md.")})


@app.exception_handler(DBAPIError)
def _database(_: Request, e: DBAPIError):
    if os.environ.get("CATALOG_AZURE_AUTH", "").strip() in ("service-principal", "managed-identity"):
        # Entra gave a token, so the sign-in worked: what remains is the way to the database and its grants.
        return JSONResponse(status_code=503, content={"detail": (
            "Could not access the configured SQL source. Microsoft Entra signed the app in, so check the server "
            "and database names, the server's firewall, the ODBC driver, and that the database has a user for "
            "this identity (CREATE USER [name] FROM EXTERNAL PROVIDER) with SELECT on the schema."
        )})
    return JSONResponse(status_code=503, content={"detail": (
        "Could not access the configured SQL source. Check the server, database, "
        "network access, ODBC driver and database permissions. For Azure SQL with "
        "CLI authentication, run uv run catalog login in the backend's OS account, "
        "complete sign-in and retry. For a remote terminal use login --device-code."
    )})


# ---------------------------------------------------------------- probes

PROBES = ("/healthz", "/readyz")


@app.get("/healthz")
def healthz():
    """The process is up and answering. It reads nothing, so a slow store or source never fails it. For whatever
    runs the server (a container engine, an orchestrator), not for a person: no identity, outside `/api`."""
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    """The server can do its work: its own store answers one small read. 503 without details otherwise, since
    this is asked without an identity. The source is left out: a workspace serves its catalog while the source
    is unreachable, and `/api/status` reports that."""
    try:
        store.published_version()
    except Exception:
        logging.getLogger(__name__).warning("Not ready: the catalog store did not answer", exc_info=True)
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ready"}


class _QuietProbes(logging.Filter):
    """Keep answered probes out of the access log, which they would otherwise fill every few seconds. A probe
    that fails is still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        path, status = str(args[2]).split("?")[0], args[4]
        return not (path in PROBES and isinstance(status, int) and status < 400)


logging.getLogger("uvicorn.access").addFilter(_QuietProbes())


# ---------------------------------------------------------------- status, model, schema

@app.get("/api/status")
def status(request: Request):
    source = active_source()
    services = ai.current()
    counting = {purpose: {"model": client.model_id, "method": getattr(client, "counting_method", "heuristic")}
                for purpose, client in (("chat", services.chat), ("embedding", services.embedder)) if client}
    index = services.index.status() if services.index is not None else {"state": "off"}
    result = {"version": store.published_version(), "llm": services.info(), "token_counting": counting, "users": USERS,
              # Whose model `llm` is: the caller's own choice, the deployment's model and its embedding model.
              "chat": personal.summary(request, getattr(request.state, "deployment", services)),
              "index": index,
              # Whether the deployment lists repositories with agents and skills (`repositories`).
              "repositories": repositories.listing().on,
              # Where the app keeps its own state: the kind, and on a server the schema, host and database.
              "store": storage.settings().describe(),
              "observability": {"capture_content": services.run_content, "retention_days": services.run_retention_days,
                                "result_rows": services.run_result_rows},
              # How many earlier turns each agent is shown whole with a follow-up (0: it keeps no conversation).
              "conversations": {"assistant": conversation.policy("assistant").turns,
                                "answering": conversation.policy("answering").turns,
                                "retention_days": services.conversation_retention_days},
              "profile": config.PROFILE, "connection": config.CONNECTION,
              "source": source.vendor, "dialect": source.dialect, "schema": source.schema,
              "discovery": source.discovery_status()}
    if config.PROFILE == "clinvar":
        from ihub_semantic.clinvar_model import workbench_samples
        result["workbench_samples"] = workbench_samples()
        titles = ["Genetics catalog owner", "Genetics data developer", "Reviewer / steward", "Genetics analyst"]
        result["users"] = [{**user, "title": title} for user, title in zip(USERS, titles)]
    elif config.PROFILE in ("blank", "local"):
        result["workbench_samples"] = [{"name": "Custom query", "dialect": source.dialect,
                                         "question": "", "sql": ""}]
    if getattr(request.state, "identity", None):
        result.update(identity=request.state.identity, users=[request.state.identity])
    return result


@app.post("/api/admin/reset")
def reset():
    # Pressed by an operator: a real SQLite workspace is copied aside first. One on a server is reset from the
    # command line only, where its schema is named.
    try:
        seed.reset(operator=True)
    except storage.NotDisposable as exc:
        raise HTTPException(409, str(exc)) from None
    return {"ok": True, "version": store.published_version()}


@app.get("/api/model")
def get_model(cs: str | None = None):
    """The index of the published model or of a change set's draft: every element, without datasets' fields and
    value mappings' values (`modelview.index`). `GET /api/model/{kind}/{id}` returns one element whole."""
    return modelview.index(cs)


class CardsIn(BaseModel):
    cs_id: str | None = None
    datasets: list[str] = Field(max_length=modelview.CARDS_MAX)


@app.post("/api/model/cards")
def model_cards(body: CardsIn):
    """The fields the Model view draws on each named dataset's card (`modelview.cards`). A read, sent as a
    body because it names up to 200 datasets."""
    return modelview.cards(body.cs_id, body.datasets)


class RefsIn(BaseModel):
    refs: list[str] = Field(max_length=modelview.REFS_MAX)


@app.post("/api/model/certifications")
def model_certifications(body: RefsIn):
    """The certification state of up to 200 named references, fields included (`modelview.certified`): what an
    answer says about the definitions it used. The index has each element's state only."""
    return modelview.certified(body.refs)


@app.get("/api/model/search")
def model_search(q: str = "", cs: str | None = None, domain: str | None = None, kinds: str = "",
                 related: bool = False, dataset: str | None = None, prefer: str | None = None,
                 limit: int = Query(modelview.SEARCH_LIMIT, ge=1, le=modelview.SEARCH_MAX)):
    """Datasets, fields, relationships and value names whose business or source names contain `q`
    (`modelview.search`). `kinds` is a comma-separated subset of dataset, field, relationship, metric, value_mapping
    and value (dataset, field, relationship and value when left out); `related` adds the datasets a domain's
    relationships reach; `dataset` keeps to one dataset's fields; `prefer` lists a domain's first."""
    chosen = tuple(k for k in kinds.split(",") if k) or modelview.SEARCH_KINDS
    return modelview.search(cs, q, domain, chosen, limit, related, dataset, prefer)


@app.get("/api/model/{kind}/{eid}")
def model_element(kind: str, eid: str, cs: str | None = None):
    """One element whole, with the certification state and drafted references of what is nested in it."""
    found = modelview.element(cs, kind, eid)
    if found is None:
        raise HTTPException(404, f"No {kind.replace('_', ' ')} named {eid}")
    return found


@app.get("/api/health")
def health(cs: str | None = None):
    """What is currently failing, per element reference, from structural validation and kept check results;
    `checks` counts the checks with no result yet (`checking.health`). Runs no checks."""
    return checking.health(store.get_model(cs))


@app.get("/api/schema")
def schema():
    return json_schema()


# ---------------------------------------------------------------- change sets and proposals

class CSIn(BaseModel):
    title: str = ""
    description: str = ""


class CSPatch(BaseModel):
    """Title and description only: status moves through publish, abandon and reopen."""
    model_config = {"extra": "forbid"}
    title: str | None = None
    description: str | None = None


class AbandonIn(BaseModel):
    reason: str = ""


Limit = Query(store.PAGE_SIZE, ge=1, le=store.PAGE_MAX)


@app.get("/api/changesets")
def list_cs(status: str = "", exclude: str = "", limit: int = Limit, cursor: str | None = None):
    """A page of change sets, newest first: {items, next, total}. Pass `next` back as `cursor` for the page after.
    `status` and `exclude` are comma-separated statuses to keep and to leave out."""
    statuses = lambda text: tuple(x for x in text.split(",") if x)  # noqa: E731
    return store.page_change_sets(statuses(status), statuses(exclude), limit, cursor)


@app.post("/api/changesets")
def create_cs(body: CSIn, user=Depends(editor)):
    return store.create_change_set(body.title, user["name"], body.description)


@app.patch("/api/changesets/{cs_id}")
def patch_cs(cs_id: str, body: CSPatch, user=Depends(editor)):
    store.update_change_set(cs_id, **{k: v for k, v in body.model_dump().items() if v is not None})
    return store.get_change_set(cs_id)


@app.post("/api/changesets/{cs_id}/abandon")
def abandon_cs(cs_id: str, body: AbandonIn, user=Depends(remover)):
    if not store.get_change_set(cs_id):
        raise HTTPException(404, "Change set not found")
    return store.abandon_change_set(cs_id, user["name"], user["role"], body.reason)


@app.post("/api/changesets/{cs_id}/reopen")
def reopen_cs(cs_id: str, user=Depends(remover)):
    if not store.get_change_set(cs_id):
        raise HTTPException(404, "Change set not found")
    return store.reopen_change_set(cs_id, user["name"], user["role"])


def _renames(cs_id: str, published: Model, draft: Model) -> list[dict]:
    """Probable renames in this change set that nobody has decided on yet."""
    out = []
    for r in rename.detect(published, draft):
        decided = store.decided(r["ref"], "rename", cs_id)
        if not decided or r["dangling"]:
            out.append({**r, "decided": decided})
    return out


def _yaml_diff(published: Model, draft: Model, kind: str, eid: str) -> str:
    def text(m):
        b = m.get(kind, eid)
        return to_yaml(kind, b).splitlines(keepends=True) if b else []
    return "".join(difflib.unified_diff(text(published), text(draft), f"published/{kind}/{eid}.yaml",
                                        f"draft/{kind}/{eid}.yaml"))


def _text(model: Model, kind: str, eid: str) -> str:
    body = model.get(kind, eid)
    return to_yaml(kind, body) if body else ""


@app.get("/api/changesets/{cs_id}")
def review_cs(cs_id: str, full: bool = True):
    cs = store.get_change_set(cs_id)
    if not cs:
        raise HTTPException(404, "Change set not found")
    proposals = store.list_proposals(cs_id)
    out = {"change_set": cs, "proposals": proposals}
    if not full:
        return out
    published = store.published_model()
    draft, conflicts = store.draft_model(cs_id)
    touched = sorted({(p["kind"], p["element_id"]) for p in proposals if p["status"] != "rejected"})
    out["conflicts"] = conflicts
    out["renames"] = _renames(cs_id, published, draft) if cs["status"] == "open" else []
    out["yaml_diff"] = [{"kind": k, "id": i, "diff": _yaml_diff(published, draft, k, i),
                         "before": _text(published, k, i), "after": _text(draft, k, i)} for k, i in touched]
    if cs["status"] == "open":
        out.update(checking.review(published, draft))
    return out


class ProposalIn(BaseModel):
    base: dict | None = None
    cs_id: str | None = None
    kind: str
    element_id: str
    after: dict | None = None
    summary: str | None = None
    channel: str = "ui"
    evidence: list = []
    needs_confirmation_by: str | None = None


@app.post("/api/edit")
def edit(body: ProposalIn, user=Depends(editor)):
    """Every UI edit becomes a proposal in the active change set (created on first edit)."""
    part = modelview.LEFT_OUT.get(body.kind, ("",))[0]
    if part and any(sent is not None and part not in sent for sent in (body.after, body.base)):
        # The model index leaves this part out; saving its entry would empty the element.
        raise HTTPException(422, f"A {body.kind.replace('_', ' ')} is saved whole, with its {part}")
    with catalog_transaction():
        cs_id = body.cs_id or store.create_change_set(f"Edit {body.element_id}", user["name"])["id"]
        p = store.add_proposal(cs_id, body.kind, body.element_id, after=body.after, summary=body.summary,
                               base=body.base, use_base="base" in body.model_fields_set,
                               channel=body.channel, author=user["name"], evidence=body.evidence,
                               needs_confirmation_by=body.needs_confirmation_by)
    return {"change_set_id": cs_id, "proposal": p}


# ---------------------------------------------------------------- deleting and restoring objects

def _described(model: Model, refs_: list[str]) -> list[dict]:
    out = []
    for ref in refs_:
        kind, eid = ref.split(":", 1)
        out.append({"ref": ref, "kind": kind, "id": eid, "label": removal.label(model.get(kind, eid), ref)})
    return out


def _removal(model: Model, kind: str, element_id: str) -> dict:
    try:
        found = removal.plan(model, kind, element_id)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]))
    blocking = active_sessions(element_id) if kind == "domain" else []
    return {"remove": _described(model, found["remove"]), "used_by": _described(model, found["used_by"]),
            "blocked_by_sessions": blocking}


@app.get("/api/removal")
def removal_preview(kind: str, id: str, cs: str | None = None):
    """What deleting an object would remove with it and what would still point at it."""
    return _removal(store.get_model(cs), kind, id)


class RemoveIn(BaseModel):
    cs_id: str | None = None
    kind: str
    element_id: str


@app.post("/api/remove")
def remove(body: RemoveIn, user=Depends(remover)):
    """Propose deleting an object (a domain with everything in it, a dataset with its relationships) in one change
    set. It takes effect when a reviewer publishes; element history keeps every version for restoring."""
    with catalog_transaction():
        model = store.get_model(body.cs_id)
        found = _removal(model, body.kind, body.element_id)
        if found["blocked_by_sessions"]:
            raise ValueError("Finish or cancel the Knowledge Studio sessions on this domain first: "
                             + ", ".join(found["blocked_by_sessions"]))
        title = found["remove"][-1]["label"]
        cs_id = body.cs_id or store.create_change_set(f"Delete {title}", user["name"])["id"]
        confirm = "reviewer" if body.kind == "domain" else None
        proposals = [store.add_proposal(cs_id, r["kind"], r["id"], after=None, author=user["name"],
                                        needs_confirmation_by=confirm) for r in found["remove"]]
    return {"change_set_id": cs_id, "proposals": [p for p in proposals if p], **found}


@app.get("/api/deleted")
def deleted():
    return removal.deleted(store.published_model())


class RestoreIn(BaseModel):
    cs_id: str | None = None
    kind: str
    element_id: str


@app.post("/api/restore")
def restore(body: RestoreIn, user=Depends(remover)):
    """Propose bringing a deleted object back as it was just before it was deleted."""
    published = store.published_model()
    try:
        bodies = removal.restore(published, body.kind, body.element_id)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]))
    with catalog_transaction():
        title = removal.label(bodies[0][2], f"{body.kind}:{body.element_id}")
        cs_id = body.cs_id or store.create_change_set(f"Restore {title}", user["name"])["id"]
        proposals = [store.add_proposal(cs_id, k, eid, after=b, channel="restore", author=user["name"])
                     for k, eid, b in bodies]
    return {"change_set_id": cs_id, "proposals": [p for p in proposals if p]}


@app.get("/api/proposals/{pid}/location")
def proposal_location(pid: str):
    """The IDs needed to open this proposal, including in a published or abandoned change set."""
    location = store.proposal_location(pid)
    if not location:
        raise HTTPException(404, "Proposal not found")
    return location


class DecideIn(BaseModel):
    decision: str
    reason: str = ""


@app.post("/api/proposals/{pid}/decide")
def decide(pid: str, body: DecideIn, user=Depends(editor)):
    return store.decide_proposal(pid, body.decision, user["name"], user["role"], body.reason)


class AcceptIn(BaseModel):
    proposals: list[str] = Field(min_length=1, max_length=10_000,
                                 description="The IDs of the proposals the person was shown.")


@app.post("/api/changesets/{cs_id}/accept")
def accept_all(cs_id: str, body: AcceptIn, user=Depends(editor)):
    """Accept these proposals of a change set together: the pending ones that this person's role may accept.
    `accepted` says how many that were, and `waiting` how many of them need the confirmation of another role."""
    if not store.get_change_set(cs_id):
        raise HTTPException(404, "Change set not found")
    return store.accept_proposals(cs_id, body.proposals, user["name"], user["role"])


class ResolveIn(BaseModel):
    choice: str


@app.post("/api/proposals/{pid}/resolve")
def resolve(pid: str, body: ResolveIn, user=Depends(editor)):
    """Conflict resolution: keep the proposed value ("theirs") or the model's current one ("current")."""
    return store.resolve_conflict(pid, body.choice, user["name"])


class CounterexampleIn(BaseModel):
    question: str
    domain: str | None = None


@app.post("/api/proposals/{pid}/counterexample")
def counterexample(pid: str, body: CounterexampleIn, user=Depends(editor)):
    """Turn a rejected proposal into a test: a question whose answer the rejected change would have altered."""
    p = store.get_proposal(pid)
    if not p or p["status"] != "rejected":
        raise ValueError("Only a rejected proposal can be turned into a counterexample test")
    cs = store.get_change_set(p["change_set_id"])
    cs_id = cs["id"] if cs["status"] == "open" else None
    draft = store.get_model(cs_id)
    changed, conflicts = apply_changes(draft.get(p["kind"], p["element_id"]), p["changes"])
    if conflicts:
        raise ValueError("The rejected change no longer applies to the current model")
    with_change = draft.copy()
    with_change.put(p["kind"], p["element_id"], changed)
    now, then = ask(body.question, draft, body.domain), ask(body.question, with_change, body.domain)
    if now.get("error"):
        raise ValueError(now["error"])

    def signature(r: dict):
        return r.get("error"), r.get("row_count"), sorted(map(str, r.get("rows") or [])), r.get("query")
    summary = {"now": now["row_count"], "with_rejected_change": then.get("row_count"), "error": then.get("error")}
    if signature(now) == signature(then):
        return {"differs": False, **summary,
                "message": "This question gets the same answer with or without the rejected change, so it would "
                           "not guard against it. Try a question that uses the element the proposal changed."}
    reason = f" (reason: {p['reason']})" if p["reason"] else ""
    ex = example_from_answer(body.question, draft, f"rejected:{pid}",
                             f"Guards against a rejected proposal: {p['summary']}{reason}", body.domain)
    cs_id = cs_id or store.create_change_set(f"Counterexample for rejected {pid}", user["name"])["id"]
    after = then.get("error") or f"{then['row_count']} row(s)"
    prop = store.add_proposal(cs_id, "test", ex["name"], after=ex, channel="verify", author=user["name"],
                              needs_confirmation_by="business_owner",
                              evidence=[f"Rejected proposal {pid}: {p['summary']}",
                                        f"Answer now: {now['row_count']} row(s); with the rejected change: {after}"])
    for ref in p["refs"]:
        store.add_decision(ref, "test", f"Counterexample test “{body.question}” guards the rejection of: "
                                        f"{p['summary']}", ref=pid, author=user["name"])
    return {"differs": True, **summary, "change_set_id": cs_id, "proposal": prop}


class ReviewIn(BaseModel):
    decision: str
    note: str = ""


@app.post("/api/changesets/{cs_id}/review")
def review(cs_id: str, body: ReviewIn, user=Depends(editor)):
    """Approve or request changes. A change set with changes requested cannot be published without a waiver."""
    return store.review_change_set(cs_id, user["name"], user["role"], body.decision, body.note)


class RenameIn(BaseModel):
    cs_id: str | None = None
    ref: str
    new_id: str
    confirm: bool = True


@app.post("/api/rename")
def rename_element(body: RenameIn, user=Depends(editor)):
    """Explicit rename: changes the id (if the old one still exists) and updates every reference to it.
    With confirm=false a detected rename is recorded as an intentional delete + add instead."""
    kind, eid, sub, old = refs.parse(body.ref)
    old = old or eid
    if not body.confirm:
        store.add_decision(body.ref, "rename", f"{old} → {body.new_id} kept as delete + add (not a rename)",
                           ref=body.cs_id, author=user["name"])
        return {"change_set_id": body.cs_id, "proposals": []}
    cs_id = body.cs_id or store.create_change_set(f"Rename {old} to {body.new_id}", user["name"])["id"]
    draft = store.get_model(cs_id)
    after = rename.rewrite(draft, body.ref, body.new_id)
    if refs.body_of(draft, body.ref) is None:
        base = store.model_at_version(store.get_change_set(cs_id)["base_version"])
        if refs.body_of(base, body.ref) is None:
            raise ValueError(f"Unknown original element {body.ref}")
    what = {"fields": "field"}.get(sub, KIND_LABELS.get(kind, kind).lower())
    created = []
    for k, i, new_body in rename.changed_elements(draft, after):
        owner = (k, i) == (kind, eid) and sub is not None
        summary = (f"Rename {what} {old} → {body.new_id} and update references in "
                   f"{(new_body or {}).get('label', i)}") if owner else None
        p = store.add_proposal(cs_id, k, i, after=new_body, channel="rename", author=user["name"], summary=summary,
                               evidence=[f"Rename of {body.ref} to {body.new_id}: names are stable, so every "
                                         f"reference is updated in the same change set"])
        if p:
            created.append(p)
    store.record_rename(cs_id, body.ref, rename.destination(body.ref, body.new_id))
    store.add_decision(body.ref, "rename", f"{old} renamed to {body.new_id}; {len(created)} element(s) updated",
                       ref=cs_id, author=user["name"])
    return {"change_set_id": cs_id, "proposals": created, "new_id": body.new_id}


class PublishIn(BaseModel):
    waiver: str | None = None


@app.post("/api/changesets/{cs_id}/publish")
def publish(cs_id: str, body: PublishIn, user=Depends(current_user)):
    if user["role"] != "reviewer":
        raise store.PermissionDenied("Only a reviewer can publish in this prototype")
    published = store.published_model()
    draft, _ = store.draft_model(cs_id)
    found = checking.gate(published, draft)
    requested = [r for r in store.get_change_set(cs_id)["reviews"] if r["decision"] == "request_changes"]
    if (found["errors"] or found["failing_examples"] or found["pending_checks"] or requested) and not body.waiver:
        return JSONResponse(status_code=400, content={
            "detail": "Validation errors, failing verified examples, checks that did not finish within "
                      "CATALOG_CHECK_BUDGET_S or requested changes; fix them, run the checks again, or publish "
                      "with a waiver reason.",
            **found, "changes_requested": requested})
    version = store.publish_change_set(cs_id, user["name"], body.waiver)
    store.sync_corrections_on_publish(cs_id)
    return {"version": version}


@app.get("/api/versions")
def versions(limit: int = Limit, cursor: str | None = None):
    """A page of published versions, newest first."""
    return store.page_versions(limit, cursor)


@app.post("/api/versions/{version}/revert")
def revert(version: int, user=Depends(editor)):
    target = store.model_at_version(version)
    current = store.published_model()
    cs = store.create_change_set(f"Revert to v{version}", user["name"], f"Restore the model as of v{version}")
    for kind in current.elements:
        for eid in set(current.elements[kind]) | set(target.elements[kind]):
            if current.get(kind, eid) != target.get(kind, eid):
                store.add_proposal(cs["id"], kind, eid, after=target.get(kind, eid), channel="revert",
                                   author=user["name"])
    return store.get_change_set(cs["id"])


@app.get("/api/validate")
def validate_model(cs: str | None = None, ref: str | None = None, level: str | None = None,
                   offset: int = Query(0, ge=0),
                   limit: int = Query(checking.ISSUES_PAGE, ge=1, le=checking.ISSUES_MAX)):
    """A page of structural issues and kept data check results, errors first, for the model or about the element
    `ref`: {issues, issue_counts, offset, limit, checks} (`checking.validation`). `issue_counts` says how many
    there are at each level, so a page never hides how much it leaves out."""
    return checking.validation(store.get_model(cs), ref, offset, limit, level)


class ChecksIn(BaseModel):
    cs_id: str | None = None
    ref: str | None = None
    domain: str | None = None
    affected: bool = False  # only the checks the change set `cs_id` affects


@app.post("/api/checks/run")
def run_checks(body: ChecksIn, request: Request):
    """Run the data checks and tests of the model, of one element, or those a change set affects, again within
    CATALOG_CHECK_BUDGET_S, streaming each as a progress step when asked."""
    model = store.get_model(body.cs_id)
    if body.affected and body.cs_id:
        published = store.published_model()
        return streaming.respond(request, lambda: checking.run_affected(published, model))
    return streaming.respond(request, lambda: checking.run(model, body.ref, body.domain))


# ---------------------------------------------------------------- certification and memory

class CertIn(BaseModel):
    kind: str
    element_id: str
    aspect: str


@app.post("/api/certify")
def certify(body: CertIn, user=Depends(current_user)):
    """element_id may address a field, e.g. licenses/fields/status."""
    store.certify(body.kind, body.element_id, body.aspect, user["name"], user["role"])
    owner = body.element_id.partition("/")[0]
    return store.certification_status(store.published_model(), body.kind, owner).get(f"{body.kind}:{body.element_id}")


@app.get("/api/decisions")
def decisions(element: str | None = None, limit: int = Limit, cursor: str | None = None):
    """A page of the decision log, newest first, for one element and what is nested under it when given."""
    return store.page_decisions(element, limit, cursor)


@app.get("/api/history/{kind}/{eid}")
def history(kind: str, eid: str, limit: int = Limit, cursor: str | None = None):
    """A page of an element's published revisions, newest first."""
    return store.page_history(kind, eid, limit, cursor)


# ---------------------------------------------------------------- questions ("needs input from")

class QuestionOption(BaseModel):
    label: str
    effect: str = ""


class QuestionIn(BaseModel):
    about: str
    text: str
    ask_role: str
    options: list[str | QuestionOption] = []
    background: str = ""
    evidence: list[str] = []
    technical: str = ""
    blocking: bool = False
    cs_id: str | None = None
    action: dict | None = None
    proposals: list[str] = Field(default_factory=list, max_length=store.LINKED_PROPOSALS,
                                 description="Proposals of the question's change set that wait on its answer.")


class AnswerIn(BaseModel):
    answer: str
    apply_as: str | None = None


class CloseQuestionIn(BaseModel):
    reason: str


@app.post("/api/questions/{qid}/close")
def close_question(qid: str, body: CloseQuestionIn, user=Depends(editor)):
    question = store.get_question(qid)
    if not question:
        raise HTTPException(404, "Question not found")
    if user["role"] not in (question["ask_role"], "reviewer"):
        raise store.PermissionDenied("Only the assigned role or a reviewer may close this question")
    return store.abandon_question(qid, body.reason, user["name"])


@app.get("/api/questions")
def questions(status: str | None = None, role: str | None = None, about: str | None = None, limit: int = Limit,
              cursor: str | None = None):
    """A page of questions, newest first, each with its brief and the ids of the first proposals drafted with
    it. `about` keeps one element's and those of what is nested under it."""
    return store.page_questions(status, role, about, limit, cursor)


@app.get("/api/questions/{qid}/proposals")
def question_proposals(qid: str):
    """The proposals that wait on a question's answer, for its card: the first 20 as they read in review,
    without their bodies, and how many there are."""
    found = store.question_proposals(qid)
    if found is None:
        raise HTTPException(404, "Question not found")
    return found


@app.post("/api/questions")
def create_question(body: QuestionIn, user=Depends(current_user)):
    options = [o if isinstance(o, str) else o.model_dump() for o in body.options]
    with catalog_transaction():
        asked = store.create_question(body.about, user["name"], body.ask_role, body.text, options, body.evidence,
                                      blocking=body.blocking, change_set_id=body.cs_id, action=body.action,
                                      background=body.background, technical=body.technical)
        if body.proposals:
            store.link_question(asked["id"], body.proposals, change_set_id=body.cs_id)
            asked = store.get_question(asked["id"])
    return asked


@app.post("/api/questions/{qid}/answer")
def answer(qid: str, body: AnswerIn, user=Depends(current_user)):
    """An answer is recorded in the decision log and, where the question says what it is for, becomes a
    proposal in the question's change set (it still goes through review like any other change)."""
    if user["role"] == "viewer":
        body.apply_as = None
    return store.answer_question(qid, body.answer, user["name"], body.apply_as)


# ---------------------------------------------------------------- YAML / JSON

@app.get("/api/yaml/{kind}/{eid}")
def get_yaml(kind: str, eid: str, cs: str | None = None, format: str = "yaml"):
    body = store.get_model(cs).get(kind, eid)
    if not body:
        raise HTTPException(404, "Element not found")
    return {"text": to_json(kind, body) if format == "json" else to_yaml(kind, body)}


class YamlIn(BaseModel):
    cs_id: str | None = None
    text: str
    filename: str = "edit.yaml"


@app.put("/api/yaml")
def put_yaml(body: YamlIn, user=Depends(editor)):
    docs = parse_documents(body.text, body.filename)
    cs_id = body.cs_id or store.create_change_set("YAML edit", user["name"])["id"]
    created, conflicts = files.propose(docs, cs_id, user["name"], "yaml")
    renames = _renames(cs_id, store.published_model(), store.get_model(cs_id))
    return {"change_set_id": cs_id, "proposals": created, "conflicts": conflicts, "renames": renames}


class YamlCheckIn(BaseModel):
    cs_id: str | None = None
    text: str
    filename: str = "edit.yaml"


def _name_line(text: str, eid: str) -> int | None:
    for n, line in enumerate(text.splitlines(), start=1):
        if re.match(rf"\s*(name|id)\s*:\s*[\"']?{re.escape(eid)}[\"']?\s*$", line):
            return n
    return None


@app.post("/api/yaml/validate")
def check_yaml(body: YamlCheckIn):
    """Dry run of a YAML or JSON edit: parse errors with lines, what would change, and model issues it causes."""
    try:
        docs = parse_documents(body.text, body.filename)
    except ParseIssue as e:
        return {"ok": False, "errors": e.errors, "changes": [], "issues": []}
    draft = store.get_model(body.cs_id)
    changes = files.plan_apply(docs, draft)
    after = draft.copy()
    for d in docs:
        if d["body"] is None:
            after.elements.get(d["kind"], {}).pop(d["id"], None)
        else:
            after.put(d["kind"], d["id"], d["body"])
    touched = {f"{d['kind']}:{d['id']}" for d in docs}
    issues = [{**i, "line": _name_line(body.text, refs.parse(i["element"])[1])}
              for i in validate_structure(after, physical=False)
              if i["element"].split("/")[0] in touched]
    return {"ok": not any(i["level"] == "error" for i in issues), "errors": [],
            "changes": [{k: c[k] for k in ("kind", "id", "action")} | {"count": len(c["changes"])} for c in changes],
            "issues": issues}


class RenderIn(BaseModel):
    kind: str
    body: dict
    format: Literal["yaml", "json"] = "yaml"


@app.post("/api/yaml/render")
def render_yaml(body: RenderIn):
    """The canonical text `catalog export` writes for an object body."""
    from pydantic import ValidationError
    try:
        normal = normalize(body.kind, body.body)
    except KeyError:
        raise HTTPException(422, f"Unknown kind {body.kind}")
    except ValidationError as e:
        raise ParseIssue([{"path": ".".join(map(str, err["loc"])), "message": f"{'.'.join(map(str, err['loc']))}: {err['msg']}"}
                          for err in e.errors()])
    return {"text": to_json(body.kind, normal) if body.format == "json" else to_yaml(body.kind, normal)}


# ---------------------------------------------------------------- diagram layout

class LayoutIn(BaseModel):
    positions: dict[str, dict[str, float]]


@app.get("/api/layout/{domain}")
def get_layout(domain: str):
    return store.get_layout(domain)


@app.put("/api/layout/{domain}")
def put_layout(domain: str, body: LayoutIn, user=Depends(editor)):
    positions = {k: {"x": round(v.get("x", 0), 1), "y": round(v.get("y", 0), 1)} for k, v in body.positions.items()}
    return store.put_layout(domain, positions, user["name"])


@app.get("/api/ossie/{domain}")
def ossie_export(domain: str, cs: str | None = None):
    """The domain as a strict Apache Ossie document; our extra keys travel in `nonportable_extensions`."""
    from ihub_semantic import ossie
    try:
        doc, _ = ossie.export_domain(store.get_model(cs), domain)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return Response(ossie.dump(doc), media_type="application/yaml",
                    headers={"Content-Disposition": f'attachment; filename="{domain}.ossie.yaml"'})


@app.get("/api/export.zip")
def export(cs: str | None = None):
    return Response(export_zip(store.get_model(cs)), media_type="application/zip",
                    headers={"Content-Disposition": "attachment; filename=catalog.zip"})


@app.post("/api/import")
async def import_files(file: UploadFile = File(...), base_version: int | None = Form(default=None),
                       user=Depends(editor)):
    data = await file.read()
    files, sql_files = read_upload(file.filename or "upload.yaml", data)
    docs, errors = [], []
    for name, text in files:
        try:
            docs += parse_documents(text, name, sql_files)
        except ParseIssue as e:
            errors += e.errors
    if errors:
        raise ParseIssue(errors)
    cs = store.create_change_set(f"Upload {file.filename}", user["name"])
    current_version = store.published_version()
    base = store.model_at_version(base_version) if base_version and base_version < current_version else None
    created, conflicts = files.propose(docs, cs["id"], user["name"], "upload", base)
    if base is not None:
        store.update_change_set(cs["id"], base_version=base_version)
    return {"change_set_id": cs["id"], "proposals": created, "conflicts": conflicts,
            "renames": _renames(cs["id"], store.published_model(), store.get_model(cs["id"])),
            "base_version": base_version if base is not None else current_version,
            "note": "Elements missing from the upload are not deleted; use `deleted: true` to delete."}


# ---------------------------------------------------------------- technical catalog

@app.get("/api/technical/tables")
def tables(cs: str | None = None, domain: str | None = None, q: str = "", offset: int = Query(0, ge=0),
           limit: int = Query(50, ge=1, le=technical.PAGE_LIMIT)):
    """One page of source tables, searched by name and column name on the server. `room` is how many more
    datasets the catalog is built to hold (`CATALOG_DICTIONARY_MAX_DATASETS`), which is how many tables can be
    published together."""
    # A dataset that exists only in the change set is a draft until the change set merges.
    model = store.get_model(cs)
    page = technical.table_page(model, domain, query=q, offset=offset, limit=limit,
                                published=store.published_model() if cs else None)
    return {**page, "room": _room(model)}


def _room(model: Model) -> int:
    return max(0, config.DICTIONARY_MAX_DATASETS - len(model.datasets()))


@app.get("/api/technical/table-names")
def table_names(cs: str | None = None, domain: str | None = None, q: str = ""):
    """The names of the tables that match `q` as the listing matches it and have no dataset in `domain`, for
    "select all that match": as many as the catalog has room for (`room`), in the listing's order, and how many
    there are (`total`). Names only, so no table is read and the answer does not grow with the schema."""
    model = store.get_model(cs)
    room = _room(model)
    return {**technical.table_names(model, domain, query=q, limit=room), "room": room}


@app.get("/api/technical/tables/{name}")
def table_detail(name: str, cs: str | None = None, domain: str | None = None):
    """One source table with its columns, keys, row count and the dataset that publishes it."""
    return technical.table_detail(name, store.get_model(cs), domain, published=store.published_model() if cs else None)


@app.post("/api/technical/refresh")
def refresh_schema(user=Depends(editor)):
    """Read what changed in the source schema now, in the background. Returns the discovery status."""
    discovery.start()
    return active_source().discovery_status()


@app.get("/api/technical/tables/{name}/columns")
def table_columns(name: str):
    """A table's columns and the type fields bound to them read as, without counting rows."""
    try:
        return technical.columns(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/technical/tables/{name}/sample")
def sample(name: str):
    return technical.sample(name)


class DraftDatasetIn(BaseModel):
    """A dataset from the catalog (`dataset`), or an unsaved draft of one (`body`)."""
    dataset: str | None = None
    body: dict | None = None
    cs_id: str | None = None

    def resolve(self) -> dict | None:
        if self.body is not None:
            return normalize("dataset", self.body)
        if not self.dataset:
            return None
        ds = store.get_model(self.cs_id).dataset(self.dataset)
        if not ds:
            raise HTTPException(404, f"Unknown dataset {self.dataset}")
        return ds

    def model_for(self, ds: dict | None) -> Model | None:
        """The model a dataset's lookup fields are read with, loaded only for a dataset that has one. A draft body's
        lookups follow the relationships of the change set it is edited in."""
        if ds and any(f.get("lookup") for f in ds["fields"]):
            return store.get_model(self.cs_id)
        return None


class ProfileIn(DraftDatasetIn):
    column: str
    table: str | None = None
    top: int = Field(15, ge=1, le=200)


@app.post("/api/technical/profile")
def profile(body: ProfileIn):
    ds = body.resolve()
    try:
        return technical.profile(body.column, table=body.table, dataset=ds, top=body.top, model=body.model_for(ds))
    except PlanError as e:  # a lookup that cannot be followed yet
        raise HTTPException(422, str(e)) from e


class KeyCheckIn(DraftDatasetIn):
    fields: list[str] = Field(default_factory=list)


@app.post("/api/technical/key_check")
def key_check(body: KeyCheckIn):
    """Rows of a (draft) dataset and how many share their values of `fields`: live feedback for keys and grain."""
    ds = body.resolve()
    if ds is None:
        raise HTTPException(400, "Name a dataset or send its draft body")
    try:
        return technical.key_check(ds, body.fields, model=body.model_for(ds))
    except PlanError as e:
        raise HTTPException(422, str(e)) from e


class CardIn(BaseModel):
    dataset: str
    target: str
    match: list[list[str]]
    cs_id: str | None = None


@app.post("/api/technical/cardinality")
def cardinality(body: CardIn):
    return technical.dataset_match_stats(store.get_model(body.cs_id), body.dataset, body.target,
                                         [tuple(p) for p in body.match])


class PublishTableIn(BaseModel):
    table: str
    cs_id: str | None = None
    domain: str | None = None


@app.post("/api/technical/publish")
def publish_table(body: PublishTableIn, user=Depends(editor)):
    model = store.get_model(body.cs_id)
    ex = Extractor(f"SELECT * FROM {q(body.table)}", "sqlite", model, domain=body.domain)
    res = ex.run()
    finding = next((f for f in res["findings"] if f["options"] and f["kind"] == "dataset"), None)
    if not finding:
        raise ValueError(f"{body.table} is already published or unknown")
    prop = finding["options"][0]["proposals"][0]
    constraints = source_foreign_keys({prop["after"]["source"].split(".")[-1]})
    with catalog_transaction():
        cs_id = body.cs_id or store.create_change_set(f"Onboard {body.table}", user["name"])["id"]
        p = store.add_proposal(cs_id, "dataset", prop["element_id"], after=prop["after"], channel="ui",
                               author=user["name"], summary=f"Publish {body.table} as draft dataset")
        related = seed_relationships(cs_id, prop["element_id"], constraints, author=user["name"])
    return {"change_set_id": cs_id, "dataset_id": prop["element_id"], "proposal": p,
            "relationships": [r["element_id"] for r in related]}


# ---------------------------------------------------------------- reference queries

class ExtractIn(BaseModel):
    sql: str
    dialect: str = "sqlite"
    question: str = ""
    cs_id: str | None = None
    domain: str | None = None


@app.post("/api/extract")
def run_extract(body: ExtractIn):
    """The findings of a reference query against a draft, with the `draft_revision` of the draft they were read
    from: what `/api/extract/apply` is sent back, so the options are staged onto that draft or not at all."""
    model, revision = store.model_at(body.cs_id)
    return {**extract(body.sql, model, body.dialect, body.question, body.domain), "draft_revision": revision}


@app.post("/api/extract/run")
def run_reference_query(body: ExtractIn):
    """Preview the query on the active source with bounded read access."""
    return run_source_query(body.sql, max_rows=200, dialect=body.dialect, trace=True)


class CompareIn(BaseModel):
    queries: list[dict]
    cs_id: str | None = None
    domain: str | None = None


@app.post("/api/extract/compare")
def run_compare(body: CompareIn):
    return compare(body.queries, store.get_model(body.cs_id), body.domain)


class ComparisonCase(BaseModel):
    label: str = ""
    question: str | None = None
    keys: list[str] = Field(default_factory=list)
    key_counts: dict[str, PositiveInt] | None = None


class CompareTestsIn(BaseModel):
    cs_id: str | None = None
    domain: str | None = None
    question: str = ""
    intended: str
    dataset: str | None = None
    instances: list[ComparisonCase]


@app.post("/api/extract/compare/tests")
def compare_tests(body: CompareTestsIn, user=Depends(editor)):
    """The reviewer picked the intended semantics; each case where the variants disagree becomes a verified
    example expecting the intended answer, so the rejected semantics cannot silently come back."""
    cs_id = body.cs_id or store.create_change_set(f"Counterexamples: {body.question[:50]}", user["name"])["id"]
    model = store.get_model(cs_id)
    created, skipped = [], []
    for inst in body.instances:
        if not inst.question:
            skipped.append(inst.label)
            continue
        counts, keys = None, None
        if body.intended != "published":
            counts = inst.key_counts
            keys = list(counts) if counts is not None else inst.keys
        try:
            ex = example_from_answer(inst.question, model, f"compare:{body.intended}",
                                     f"From comparing query variants; intended semantics: {body.intended}. "
                                     f"Case: {inst.label}", body.domain, key_set=keys)
        except ValueError:
            skipped.append(inst.label)
            continue
        if counts is not None:
            ex["expects"].update(key_counts=counts, row_count=sum(counts.values()))
        p = store.add_proposal(cs_id, "test", ex["name"], after=ex, channel="reference_query",
                               author=user["name"], needs_confirmation_by="business_owner",
                               evidence=[f"Query variants disagree for {inst.label}",
                                         f"Intended semantics: {body.intended}"])
        if p:
            created.append(p)
    if body.dataset:
        store.add_decision(f"dataset:{body.dataset}", "compare",
                           f"Compared query variants for “{body.question}”. Intended semantics: {body.intended}. "
                           f"{len(created)} counterexample test(s) proposed in {cs_id}.", ref=cs_id,
                           author=user["name"])
    return {"change_set_id": cs_id, "proposals": created, "skipped": skipped}


APPLY_CHOICES = 200  # options one request stages at most


class ApplyChoice(BaseModel):
    option: dict
    evidence: list = []


class ApplyIn(BaseModel):
    cs_id: str | None = None
    draft_revision: str = Field(description="The `draft_revision` that came with the findings the options are of.")
    choices: list[ApplyChoice] = Field(min_length=1, max_length=APPLY_CHOICES)


class OptionPreview(BaseModel):
    cs_id: str | None = None
    option: dict
    draft_revision: str | None = None
    ref: str


@app.post("/api/extract/preview")
def preview_option(body: OptionPreview, user=Depends(editor)):
    base, revision = store.model_at(body.cs_id)
    if body.draft_revision != revision:
        raise Stale("The draft changed. Return to SQL evidence to refresh this suggestion.")
    model = base.copy()
    bodies = []
    for prop in body.option["proposals"]:
        kind, eid = prop["kind"], prop["element_id"]
        after = normalize(kind, prop["after"])
        model.put(kind, eid, after)
        bodies.append({"kind": kind, "id": eid, "body": after})
    return {"bodies": bodies, "detail": describe_object(model, body.ref, base, refs.body_of(base, body.ref))}


@app.post("/api/extract/apply")
def apply_finding_options(body: ApplyIn, user=Depends(editor)):
    """Stage the chosen options of one reading of a query in one transaction: all of them, onto the draft the
    findings were read from, or none. A draft that holds something else by now is answered with 409."""
    out = apply_options(body.cs_id, [(choice.option, choice.evidence) for choice in body.choices], user["name"],
                        revision=body.draft_revision)
    return {"change_set_id": out["change_set_id"], "proposals": out["proposals"]}


# ---------------------------------------------------------------- runtime: ask, verify, examples

SESSION = r"^[A-Za-z0-9_.:-]+$"
TURN = Field(default=None, max_length=64, pattern=SESSION,
             description="The page's id for this question and its answer within `session`. With it the server "
                         "keeps the conversation and reads the question with its earlier turns; asking again "
                         "with the same id replaces that turn and reads only the turns before it.")


def _turn_needs_session(body):
    if body.turn and not body.session:
        raise ValueError("turn names a turn of a conversation: send session with it")
    return body


class AskIn(BaseModel):
    question: str = ""
    query: dict | None = Field(default=None, description="A typed semantic query; skips the planner.")
    cs_id: str | None = None
    use_llm: bool = Field(default=False, description="Deprecated: the same as planner=llm.")
    planner: Literal["auto", "llm", "rules"] = Field(
        default="auto", description="auto plans with the chat model when one with JSON output is configured. "
                                    "Developers and reviewers can choose rules.")
    domain: str | None = None
    overrides: list[dict] = []
    dimension: str | None = Field(default=None, max_length=180)
    parameters: dict[str, str | int] = Field(default_factory=dict)
    verified_query: str | None = Field(default=None, max_length=200,
                                       description="A suggested verified query the person confirmed.")
    route: Literal["auto", "catalog"] = Field(default="auto", description="catalog answers from datasets only.")
    trace: bool = Field(default=False, description="Return a developer trace (developers and reviewers).")
    summary: bool = Field(default=False, description="Have the chat model summarize the result, with what the "
                                                     "catalog says about it and questions to ask next.")
    session: str | None = Field(default=None, max_length=64, pattern=SESSION,
                                description="The conversation this question belongs to, for the run record.")
    turn: str | None = TURN

    @model_validator(mode="after")
    def turn_of_a_session(self):
        return _turn_needs_session(self)


@app.post("/api/ask")
def run_ask(body: AskIn, request: Request, user=Depends(current_user)):
    """overrides are session-only adjustments ("for this conversation, drop unmatched licenses"); they are
    shown in the interpretation and never saved to the model. trace returns, for developers and reviewers, the
    timed steps, what retrieval ranked, what the planner model saw and the usage of this answer. Every answer
    is recorded as a run (see `ihub_semantic.runlog`) and carries its `run_id`; the record is read through
    /api/runs by developers and reviewers. With `Accept: text/event-stream` the answer's stages stream by
    name as they run (see streaming).

    With `session` and `turn` the question is one turn of a conversation kept on the server
    (`ihub_semantic.conversation`): the planner is shown the earlier turns' questions, plans and outcomes within
    the ANSWERING_HISTORY_* limits, and the answer's `conversation` says how many it was shown, whether the plan
    depended on them and whether this turn was stored. Without `turn` the question is answered on its own.

    With `summary` an answer that has rows also carries `summary` (`ihub_semantic.insight`): a few sentences
    on what the rows say, highlights, what the catalog says that bears on them and questions to ask next, each
    written by the chat model from figures of the result and never from the rows themselves. Its `status` is
    ok, or says why nothing was written; the answer stands either way. A stream sends the answer first, as a
    `partial` event whose summary is pending, and the `result` event that completes it leaves out the rows it
    already sent. A deployment without a chat model, or with ANSWERING_SUMMARY off, writes none."""
    if body.cs_id and user["role"] == "viewer":
        raise store.PermissionDenied("Viewers can ask against the published catalog")
    model = store.get_model(body.cs_id)
    developer = user["role"] in ("developer", "reviewer")
    # Developers and reviewers testing a change set can run its draft verified queries, marked unapproved.
    drafts = bool(body.cs_id) and developer
    chosen = "llm" if body.use_llm else body.planner if developer else "auto"

    given = {"text": body.question, "query": body.query, "planner": chosen, "target": "draft" if body.cs_id else "published",
             "parameters": body.parameters, "dimension": body.dimension, "overrides": body.overrides,
             "verified_query": body.verified_query, "route": body.route}

    if body.turn:
        given["turn"] = body.turn
    domain = body.domain or model.default_domain()

    def answer():
        with accounting.run("planner", author=user["name"], domain=body.domain) as meter, \
                runlog.record("answering", meter, user=user, domain=domain,
                              cs_id=body.cs_id, session=body.session, input=given) as run:
            # A follow-up continues what was asked of the same domain: another domain's plans name other datasets.
            thread = conversation.open("answering", body.session, body.turn, user, question=body.question,
                                       domain=domain, run_id=run.id, same_domain=True)
            if body.query is not None:
                result = ask_query(body.query, model, body.question, overrides=body.overrides, drafts=drafts)
                if thread is not None and result.get("query"):
                    thread.plan = conversation.compact_plan(result["query"])
            else:
                result = ask(body.question, model, body.domain, prefer_llm=chosen != "rules",
                             overrides=body.overrides, parameters=body.parameters, dimension=body.dimension,
                             verified_query=body.verified_query, route=body.route, drafts=drafts, history=thread)
            facts = {}
            # What the answer rests on: the state of each definition it used, as the published catalog has it.
            trusted = trust.of_answer(result, model, store.published_model() if body.cs_id else model)
            if trusted:
                result["trust"] = trusted
                facts["trust"] = trust.facts(trusted)
            if thread is not None:
                shown = {"sent": 0, "shortened": 0, "omitted": 0, "tokens": 0, "used": False} | (result.get("conversation") or {})
                # A person who stopped the answer never saw it: the turn stays as their page still shows it.
                if not progress.cancelled():
                    # A typed query was planned by nobody here: what the turn's own plan depended on stands.
                    thread.complete("unanswered" if result.get("error") else "ok", answer=result.get("error"),
                                    outcome=conversation.outcome_of(result), row_count=result.get("row_count"),
                                    continued=None if body.query is not None else bool(shown["used"]))
                result["conversation"] = facts["conversation"] = shown | {"stored": thread.stored}
            result["run_id"] = run.id
            shown = False
            if body.summary and not result.get("error") and isinstance(result.get("rows"), list) and insight.available():
                # The turn is stored and the person has the table before the summary starts: neither waits on
                # it, and stopping it loses neither.
                shown = streaming.partial({**result, "summary": {"status": "pending"}})
                result["summary"] = insight.summarize(body.question, result, model, domain)
                facts["summary"] = {"status": result["summary"]["status"], "queries": result["summary"].get("queries", 0)}
            # An answer that is an error, a request for inputs or a list of suggestions answered nothing yet.
            run.finish("unanswered" if result.get("error") else "ok",
                       runlog.answer_summary(result, ai.current().run_result_rows), **facts)
            if body.trace and developer:
                result["trace"] = tracing.export(run.trace, meter.summary())
        # The stream already carried the rows: the result that completes it does not send them again.
        return {key: value for key, value in result.items() if key != "rows"} if shown else result
    return streaming.respond(request, answer)


@app.get("/api/examples")
def examples(cs: str | None = None, domain: str | None = None, dataset: str | None = None):
    """The kept result of each test, in a domain or reading a dataset; runs nothing (`checking.tests`)."""
    return checking.tests(store.get_model(cs), domain, dataset)


class ExamplesRunIn(BaseModel):
    cs_id: str | None = None
    domain: str | None = None
    dataset: str | None = None


@app.post("/api/examples/run")
def examples_run(body: ExamplesRunIn, request: Request):
    """Run the tests of a domain, or those reading a dataset, again within CATALOG_CHECK_BUDGET_S."""
    model = store.get_model(body.cs_id)
    ref = model.ref(body.dataset) if body.dataset else None

    def work():
        checking.run(model, ref, body.domain, kinds=("test",))
        return checking.tests(model, body.domain, body.dataset)
    return streaming.respond(request, work)


class ExampleIn(BaseModel):
    cs_id: str | None = None
    question: str
    note: str = ""
    domain: str | None = None
    session: str | None = Field(default=None, max_length=64, pattern=SESSION,
                                description="The Verify conversation the question was asked in.")
    turn: str | None = Field(default=None, max_length=64, pattern=SESSION,
                             description="The question's turn within `session`, as sent to /api/ask.")

    @model_validator(mode="after")
    def turn_of_a_session(self):
        return _turn_needs_session(self)


@app.post("/api/examples")
def save_example(body: ExampleIn, user=Depends(editor)):
    """Propose a test from a question: its expectations are what the question, asked on its own, answers now.

    `session` and `turn` name the Verify answer being saved. One whose plan depended on the earlier turns of
    its conversation is refused: the question would be planned as something else here and whenever the test
    runs. A request without them cannot be checked."""
    asked = conversation.stored_turn("answering", body.session, body.turn, user)
    if asked and asked.continued and asked.question.strip() == body.question.strip():
        raise ValueError("This answer continued earlier turns of its conversation, so its question does not stand "
                         "on its own. Ask it in full to save it as a test.")
    ex = example_from_answer(body.question, store.get_model(body.cs_id), "verify_playground", body.note, body.domain)
    ex_id = ex["name"]
    cs_id = body.cs_id or store.create_change_set(f"Test: {body.question[:40]}", user["name"])["id"]
    p = store.add_proposal(cs_id, "test", ex_id, after=ex, channel="verify", author=user["name"],
                           needs_confirmation_by="business_owner")
    return {"change_set_id": cs_id, "proposal": p}


# ---------------------------------------------------------------- corrections

class CorrectionIn(BaseModel):
    question: str
    trace: dict
    step_index: int | None = None
    category: str = "other"
    observed: str = ""
    expected: str = ""


@app.post("/api/corrections")
def report(body: CorrectionIn, user=Depends(current_user)):
    step = body.trace.get("steps", [])[body.step_index] if body.step_index is not None else None
    return store.create_correction(user["name"], body.question, body.trace, body.step_index,
                                   (step or {}).get("element"), body.category, body.observed, body.expected)


@app.get("/api/corrections")
def corrections(status: str | None = None, open: bool | None = None, reported_by: str | None = None,
                acknowledged: bool | None = None, limit: int = Limit, cursor: str | None = None):
    """A page of problem reports, newest first, each with its steps' wording but not the whole recorded answer.
    `open` keeps the ones still to be dealt with (true) or the closed ones (false)."""
    return store.page_corrections(status, open, reported_by, acknowledged, limit, cursor)


@app.post("/api/corrections/{cid}/ack")
def acknowledge(cid: str):
    """The reporter has seen that their report was resolved."""
    return store.update_correction(cid, acknowledged=1)


class FixIn(BaseModel):
    cs_id: str | None = None


@app.post("/api/corrections/{cid}/fix")
def fix(cid: str, body: FixIn, user=Depends(editor)):
    return assistant.chat([], {"kind": "correction", "id": cid}, body.cs_id, user, mode="fix")


class TriageIn(BaseModel):
    triage: str
    status: str = "triaged"


@app.post("/api/corrections/{cid}/triage")
def triage(cid: str, body: TriageIn):
    return store.update_correction(cid, triage=body.triage, status=body.status)


# ---------------------------------------------------------------- assistant

class WorkbenchIn(BaseModel):
    sql: str
    dialect: str | None = None
    question: str = ""


class ChatIn(BaseModel):
    messages: list[dict]
    selection: dict | None = None
    cs_id: str | None = None
    mode: str = "chat"
    workbench: WorkbenchIn | None = None
    session: str | None = Field(default=None, max_length=64, pattern=SESSION,
                                description="The conversation this turn belongs to, for the run record.")
    turn: str | None = TURN

    @model_validator(mode="after")
    def turn_of_a_session(self):
        _turn_needs_session(self)
        if self.turn and not (len(self.messages) == 1 and self.messages[0].get("role") == "user"
                              and isinstance(self.messages[0].get("content"), str)):
            raise ValueError("With turn the server keeps the conversation: send the new user message alone")
        return self


@app.post("/api/assistant")
def chat(body: ChatIn, request: Request, user=Depends(editor)):
    """One assistant turn. With `Accept: text/event-stream` its steps and notes stream as it works, and
    closing the stream stops the turn at its next step (see streaming). The turn is recorded as a run.

    With `session` and `turn` the conversation is kept on the server: `messages` holds the new user message
    alone and the assistant reads it with the stored earlier turns, within the ASSISTANT_HISTORY_* limits.
    Without `turn`, `messages` is the whole conversation and nothing is stored."""
    workbench = body.workbench.model_dump(exclude_none=True) if body.workbench else None
    return streaming.respond(request, lambda: assistant.chat(body.messages, body.selection, body.cs_id, user,
                                                             body.mode, workbench, body.session, turn=body.turn))


@app.post("/api/assistant/context")
def context(body: ChatIn, user=Depends(current_user)):
    return assistant.build_context(body.selection, body.cs_id, store.get_model(body.cs_id), user, body.messages,
                                   body.workbench.model_dump(exclude_none=True) if body.workbench else None)


@app.get("/api/assistant/metrics")
def assistant_metrics(domain: str | None = None, user=Depends(editor)):
    return store.assistant_metrics(domain)


@app.get("/api/usage")
def model_usage(group_by: Literal["feature", "model", "author", "day"] = "feature",
                domain: str | None = None, user=Depends(editor)):
    services = ai.current()
    profiles = {**services.profiles, **{c.model_id: c.profile for c in (services.chat, services.embedder)
                                        if c and hasattr(c, "profile")}}
    return usage_ledger.summary(group_by, domain, profiles)


# ---------------------------------------------------------------- static frontend (after `npm run build`)

_dist = Path(__file__).with_name("static")
if not _dist.is_dir():
    _dist = config.PATHS.home / "apps" / "catalog" / "ui" / "dist"
if not _dist.is_dir():
    _dist = Path(__file__).resolve().parents[2] / "ui" / "dist"  # Editable installation with an external catalog home.
if _dist.exists():
    app.mount("/", StaticFiles(directory=Path(_dist), html=True), name="frontend")
