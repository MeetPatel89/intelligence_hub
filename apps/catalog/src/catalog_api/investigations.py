"""Investigations: a question about one published definition, answered with an agent and a skill of a team
(`ihub_semantic.investigation`, docs/investigations.md).

Everyone who uses the app may investigate, with the repositories that are open to them (`repositories.open_to`). A
repository that is not is never said to exist. What a person may do is worked out again at each request and before
each read of a run, and never taken from what the page sends back.

A person reads and deletes only their own investigations. What one used and what came of it is shown while its
repository is open to them, and withheld when it no longer is.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ihub_assets import copilot
from ihub_semantic import ai, asset_store, refs, store
from ihub_semantic.investigation import evidence, history, tools
from ihub_semantic.investigation import plan as planning
from ihub_semantic.investigation import run as running
from ihub_semantic.model import Model

from . import assets, repositories
from .auth import current_user
from .streaming import respond

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/investigations", tags=["Investigations"])
# Agents, and skills, offered at once. A search finds the others.
OFFERED = 100
KEPT = r"^[^\x00]*$"  # text that is kept: NUL is no text, and not every database takes it


class AskedIn(BaseModel):
    """What to investigate, and with what. `agent` and `skills` are paths of the repository."""
    model_config = {"extra": "forbid"}
    ref: str = Field(min_length=1, max_length=400, description="The published metric or dataset the question is about.")
    repository: str = Field(min_length=1, max_length=400)
    agent: str = Field(min_length=1, max_length=400)
    skills: list[str] = Field(default_factory=list, max_length=planning.SKILLS)
    question: str = Field(default="", max_length=planning.QUESTION_CHARS, pattern=KEPT)
    directory: str = Field(default="", max_length=400, description="The folder worked in, which decides what instructions apply.")
    targets: list[str] = Field(default_factory=list, max_length=planning.TARGETS, description="Files of the repository the question is about.")


def _start(model: Model, ref: str) -> None:
    if ref.partition(":")[0] not in evidence.STARTS or "/" in ref or not evidence.published(model, ref):
        raise HTTPException(404, "There is no published metric or dataset of this name to investigate.")


def _model(request: Request) -> dict:
    """The chat model a run of this person uses, and whose it is: the deployment's, or their own Copilot."""
    chat, deployment = ai.current().chat, getattr(request.state, "deployment", None) or ai.current()
    return {"id": chat.model_id if chat else None, "whose": "deployment" if chat is deployment.chat else "own"}


# ---------------------------------------------------------------- what can be picked

@router.get("/choices")
def list_choices(request: Request, ref: str = Query(max_length=400), q: str = Query("", max_length=200),
                 repository: str | None = Query(None, max_length=400), user=Depends(current_user)):
    """The agents and skills this person can investigate `ref` with, of every repository open to them or of one, whose
    name, path or description holds `q`. `state` says why there are none: `off` where no repositories are set up,
    `broken` when the file that lists them has a mistake, and `empty` when none of them has been synced."""
    model = store.published_model()
    _start(model, ref)
    listing = repositories.listing()
    may = [repositories.named(repository, user)] if repository else list(repositories.open_to(user).values())
    read = repositories.read_of(may)
    of = {snapshot.id: name for name, snapshot in read.items()}

    def offered(kind: str) -> tuple[list[dict], int]:
        found, _, total = asset_store.page(list(of), kinds=[kind], states=["ready"], q=q, by="repository", limit=OFFERED)
        return [{"repository": of[snapshot], "path": asset.path, "name": asset.name, "description": asset.description}
                | ({"id": asset.detail.id} if kind == "agent" else {}) for snapshot, asset in found], total

    agents, agents_total = offered("agent")
    skills, skills_total = offered("skill")
    state = "off" if not listing.on else "broken" if listing.problem else "ready" if read else "empty"
    return {"ref": ref, "label": evidence.label(model, ref), "state": state, "agents": agents, "agents_total": agents_total,
            "skills": skills, "skills_total": skills_total, "model": _model(request), "runtime": planning.RUNTIME}


# ---------------------------------------------------------------- what a run would use

def _planned(body: AskedIn, request: Request, user: dict) -> tuple[repositories.Repository, Model, planning.Plan]:
    repository = repositories.named(body.repository, user)
    model = store.published_model()
    _start(model, body.ref)
    snapshot = repositories.read_of([repository]).get(repository.id)
    if snapshot is None:
        raise HTTPException(409, "The files of this repository have not been read yet. A developer can sync it under Agent assets.")
    asked = planning.Asked(body.ref, repository.id, body.agent, tuple(body.skills), body.directory, tuple(body.targets))
    return repository, model, planning.make(model, asked, planning.Files(snapshot, repository.tools), whose=_model(request)["whose"])


def _shown(repository: repositories.Repository, plan: planning.Plan) -> dict:
    """A plan as a page shows it: names, reasons and links, and none of the texts."""
    commit = plan.snapshot.commit

    def file(path: str) -> dict:
        return {"path": path, "link": repository.address.file(commit, path)}

    return {
        "ref": plan.asked.ref, "label": plan.label, "catalog_version": plan.catalog_version,
        "repository": {"id": repository.id, "branch": plan.snapshot.branch, "commit": commit, "read_at": plan.snapshot.read_at,
                       "link": f"{repository.address.web}/tree/{commit}"},
        "agent": {"id": plan.agent.detail.id, "name": plan.agent.name, "path": plan.agent.path} if plan.agent else None,
        "skills": [{"name": skill.name, "path": skill.path} for skill in plan.skills],
        "directory": plan.asked.directory, "targets": plan.asked.targets,
        "files": [file(one.path) | {"kind": one.kind, "name": one.name, "reason": one.reason, "copies": one.copies} for one in plan.files],
        "excluded": [file(one.path) | {"reason": one.reason} for one in plan.excluded[:planning.EXCLUDED]],
        "excluded_total": len(plan.excluded),
        "servers": [file(one.path) | {"name": one.item, "transport": one.detail.transport} for one in plan.servers],
        "tools": assets.tools_of(plan.agent, plan.allowed, plan.denied), "context_only": plan.context_only,
        "evidence": [{"id": one.id, "kind": one.kind, "label": one.label, "state": one.state, "partly": one.partly} for one in plan.evidence],
        "links": [asdict(one) for one in plan.links], "links_total": plan.links_total,
        "gaps": [{"about": gap.about, "label": gap.label, "text": gap.text, "kind": gap.kind, "role": gap.role,
                  "seen_at": gap.seen_at} for gap in plan.gaps], "gaps_total": plan.gaps_total,
        "notes": plan.notes, "blocking": [asdict(one) for one in plan.blocking],
        "model": {"id": plan.model, "whose": plan.whose}, "runtime": planning.RUNTIME,
        "profile": {"id": copilot.PROFILE, "label": copilot.LABEL, "read_on": copilot.READ_ON, "coverage": copilot.COVERAGE},
        "limits": {"reads": plan.budget.reads if plan.specs else 0, "seconds": plan.budget.seconds},
        "size": {"tokens": plan.tokens, "capacity": plan.capacity}, "fingerprint": plan.fingerprint}


@router.post("/preview")
def preview(body: AskedIn, request: Request, user=Depends(current_user)):
    """What a run would use, before anything runs: the files with their commit and the reason for each, the definitions
    given, the reads allowed, what is left out and why, what is still open, and whose chat model receives it.
    `blocking` says why nothing can run as it was asked. Send `fingerprint` back to run exactly this."""
    repository, _, plan = _planned(body, request, user)
    return _shown(repository, plan)


# ---------------------------------------------------------------- a run

class RunIn(AskedIn):
    question: str = Field(min_length=1, max_length=planning.QUESTION_CHARS, pattern=KEPT)
    fingerprint: str = Field(min_length=1, max_length=200, description="The preview's: what the person was shown is what runs.")
    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$",
                     description="The page's own name for this press of Run. Sent twice, it runs once.")


def _conflict(kind: str, detail: str, **more) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": detail, "kind": kind, **more})


@router.post("")
def investigate(body: RunIn, request: Request, user=Depends(current_user)):
    """Answer the question with exactly what the preview showed, and keep it with the person's investigations. 409
    says why nothing ran: something the preview showed has `changed`, the plan is `blocked`, or this key is `running`
    or was `used` for another request. A run that began is answered with its investigation however it ended."""
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Write a question first.")
    asked = refs.digest(body.model_dump(exclude={"key"}))
    if before := history.sent(user["name"], body.key):
        return _repeated(before, asked, user)
    repository, model, plan = _planned(body, request, user)
    if plan.blocking:
        return _conflict("blocked", " ".join(stop.message for stop in plan.blocking), blocking=[asdict(stop) for stop in plan.blocking])
    if parts := planning.changed(body.fingerprint, plan.fingerprint):
        return _conflict("changed", f"Since the preview, something it showed has changed: {', '.join(parts)}. Look at it again before you run it.",
                         changed=parts)
    run_id = "RUN-" + uuid4().hex
    kept, new = history.begin(user["name"], body.key, asked, run_id, plan=plan, model=model, question=question)
    if not new:
        return _repeated(kept, asked, user)

    def may(read: str) -> bool:
        now = repositories.open_to(user).get(repository.id)
        return now is not None and any(one.read == read for one in tools.grants(plan.agent.detail.tools, now.tools)[0])

    def work() -> dict:
        try:
            outcome = running.run(plan, model, question, may, user=user, run_id=run_id)
            status, came = outcome.status, history.results(outcome, model)
        except Exception:
            _keep(user["name"], run_id, "error", {"reason": "The app could not finish this run."})
            raise
        _keep(user["name"], run_id, status, came)
        return _told(replace(kept, status=status, body=kept.body | came), user)
    return respond(request, work)


def _keep(*ended) -> None:
    """Keep how a run ended. The person has their answer whether or not it could be kept."""
    try:
        history.finish(*ended)
    except Exception:
        logger.exception("How an investigation ended could not be kept")


def _repeated(before: history.Whole, asked: str, user: dict):
    """The answer to a key that was sent before: what came of it, once it ended."""
    if before.asked != asked:
        return _conflict("used", "This key was sent with another investigation. Send a new one.")
    if before.status == history.RUNNING:
        return _conflict("running", "This investigation is running. Its answer will be in your investigations.", id=before.id)
    return _told(before, user)


# ---------------------------------------------------------------- a person's own

NOT_FOUND = "You have no such investigation."
WITHHELD = "The repository this investigation used is no longer open to you, so what it used and answered is not shown."
RunId = Path(max_length=64, pattern=r"^[A-Za-z0-9-]+$", description="The investigation's id, which is also its run's.")


def _head(run: history.Kept) -> dict:
    return {"id": run.id, "ref": run.ref, "label": run.label, "question": run.question, "status": run.status, "asked_at": run.started_at}


def _told(run: history.Whole, user: dict) -> dict:
    """An investigation as its person sees it now: what it used at the commit it used it, what came of it, and for each
    definition whether it is still as it was."""
    repository = repositories.open_to(user).get(run.repository)
    if repository is None:
        return _head(run) | {"withheld": WITHHELD}
    body, model = run.body, store.published_model()

    def file(path: str) -> dict:
        return {"path": path, "commit": body["commit"], "link": repository.address.file(body["commit"], path)}

    def known(one: dict) -> dict:
        ref = one["id"].removeprefix(evidence.LINEAGE)
        now = "gone" if not evidence.published(model, ref) else "same" if one["digest"] in (None, history.digest(model, ref)) else "changed"
        return {key: value for key, value in one.items() if key != "digest"} | {"now": now}

    # One that was given in part and then read whole is one definition, as it was read.
    had = {one["id"]: one for one in body["evidence"] + body.get("read", [])}

    asked = store.get_questions(one["question"] for one in body.get("open_points", []) if one.get("question"))

    def point(one: dict) -> dict:
        question = asked.get(one.get("question"))
        return one | {"question": {key: question[key] for key in ("id", "status", "answer")} if question else None}

    # What people call each definition a statement cites, for those the catalog publishes now.
    cited = {ref for one in body.get("statements", []) for ref in one["cites"]}
    names = {ref: evidence.label(model, ref) for ref in sorted(cited) if evidence.published(model, ref.removeprefix(evidence.LINEAGE))}

    return _head(run) | {
        "reason": body.get("reason", ""), "repository": {"id": repository.id, "branch": body["branch"], "commit": body["commit"],
                                                         "link": f"{repository.address.web}/tree/{body['commit']}"},
        "agent": body["agent"], "skills": body["skills"], "directory": body["directory"], "targets": body["targets"],
        "files": [file(one["path"]) | {key: one[key] for key in ("kind", "name", "reason")} for one in body["files"]],
        "evidence": [known(one) for one in had.values()],
        "statements": body.get("statements", []), "names": names, "open_points": [point(one) for one in body.get("open_points", [])],
        "reads": body.get("reads", []), "tools": body["tools"], "model": body["model"], "runtime": planning.RUNTIME,
        "limits": body["limits"], "usage": body.get("usage"), "catalog_version": body["catalog_version"]}


@router.get("")
def list_investigations(ref: str | None = Query(None, max_length=400, description="Only those about this definition."),
                        q: str = Query("", max_length=200, description="Text in the question or the name of the definition."),
                        limit: int = Query(history.PAGE_SIZE, ge=1, le=history.PAGE_MAX), cursor: str | None = Query(None, max_length=200),
                        user=Depends(current_user)):
    """A page of the caller's own investigations, the latest first: {items, next, total}."""
    found, following, total = history.page(user["name"], ref=ref, q=q, limit=limit, cursor=cursor)
    may = repositories.open_to(user)
    return {"items": [_head(one) | ({"agent": one.agent, "repository": one.repository} if one.repository in may else {"withheld": WITHHELD})
                      for one in found], "next": following, "total": total}


@router.get("/{run_id}")
def read_investigation(run_id: str = RunId, user=Depends(current_user)):
    """One of the caller's own investigations. Somebody else's, like one that never was, is 404."""
    found = history.get(user["name"], run_id)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    return _told(found, user)


@router.delete("/{run_id}")
def delete_investigation(run_id: str = RunId, user=Depends(current_user)):
    """Delete one of the caller's own investigations. Its run is the deployment's record and stays as long as its
    retention says."""
    if not history.delete(user["name"], run_id):
        raise HTTPException(404, NOT_FOUND)
    return {"deleted": run_id}


class PointIn(BaseModel):
    model_config = {"extra": "forbid"}
    point: int = Field(ge=0, description="Which open point of the investigation, counted from 0.")
    note: str = Field(default="", max_length=500, pattern=KEPT, description="What the person adds for whoever answers.")


@router.post("/{run_id}/questions")
def ask_owner(body: PointIn, run_id: str = RunId, user=Depends(current_user)):
    """Send an open point of one of the caller's own investigations to the inbox of whoever can settle it. One that is
    already being asked, by anybody, is not asked again."""
    run = history.get(user["name"], run_id)
    if run is None or repositories.open_to(user).get(run.repository) is None:
        raise HTTPException(404, NOT_FOUND)
    points = run.body.get("open_points", [])
    if body.point >= len(points):
        raise HTTPException(404, "This investigation has no such open point.")
    point = points[body.point]
    about = point["about"] or run.ref
    if not evidence.published(store.published_model(), about):
        raise HTTPException(409, "The definition this is about is no longer published.")
    question = store.get_question(point["question"]) if point.get("question") else None
    waiting = store.page_questions("open", None, about)["items"] if question is None else []
    question = question or next((one for one in waiting if (one["about"], one["text"]) == (about, point["text"])), None)
    created = question is None
    if created:
        note = " ".join(body.note.split())
        question = store.create_question(
            about, user["name"], point["role"], point["text"],
            background=f"{user['name']} asked “{run.question}” about “{run.label}”, and this was left open." + (f" They add: {note}" if note else ""))
    if not point.get("question"):
        history.asked_owner(user["name"], run_id, body.point, question["id"])
    return {"id": question["id"], "status": question["status"], "answer": question["answer"], "created": created}
