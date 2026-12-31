"""Investigations: a question about one published definition, answered with an agent and a skill of a team
(`ihub_semantic.investigation`, docs/investigations.md).

Everyone who uses the app may investigate, with the repositories that are open to them (`repositories.open_to`). A
repository that is not is never said to exist. What a person may do is worked out again at each request, and never
taken from what the page sends back.
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ihub_assets import copilot
from ihub_semantic import ai, asset_store, store
from ihub_semantic.investigation import evidence
from ihub_semantic.investigation import plan as planning
from ihub_semantic.model import Model

from . import assets, repositories
from .auth import current_user

router = APIRouter(prefix="/api/investigations", tags=["Investigations"])
# Agents, and skills, offered at once. A search finds the others.
OFFERED = 100


class AskedIn(BaseModel):
    """What to investigate, and with what. `agent` and `skills` are paths of the repository."""
    model_config = {"extra": "forbid"}
    ref: str = Field(min_length=1, max_length=400, description="The published metric or dataset the question is about.")
    repository: str = Field(min_length=1, max_length=400)
    agent: str = Field(min_length=1, max_length=400)
    skills: list[str] = Field(default_factory=list, max_length=planning.SKILLS)
    question: str = Field(default="", max_length=planning.QUESTION_CHARS)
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

def _planned(body: AskedIn, request: Request, user: dict) -> tuple[repositories.Repository, planning.Plan]:
    repository = repositories.named(body.repository, user)
    model = store.published_model()
    _start(model, body.ref)
    snapshot = repositories.read_of([repository]).get(repository.id)
    if snapshot is None:
        raise HTTPException(409, "The files of this repository have not been read yet. A developer can sync it under Agent assets.")
    asked = planning.Asked(body.ref, repository.id, body.agent, tuple(body.skills), body.directory, tuple(body.targets))
    return repository, planning.make(model, asked, planning.Files(snapshot, repository.tools), whose=_model(request)["whose"])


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
                  "seen_at": gap.seen_at} for gap in plan.gaps],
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
    return _shown(*_planned(body, request, user))
