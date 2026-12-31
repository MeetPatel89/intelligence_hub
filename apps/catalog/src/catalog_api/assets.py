"""The agents, skills and instructions that teams keep in Git, for whoever maintains them: which repositories the
deployment lists, how each stands, and a sync of one (`repositories`).

Open to developers and reviewers. Everyone else meets these files where they use them, in an investigation.
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ihub_assets import copilot
from ihub_semantic import asset_store

from . import repositories, streaming
from .auth import current_user

router = APIRouter(prefix="/api", tags=["Agent assets"])


def maintainer(user: dict = Depends(current_user)) -> dict:
    """Who sees what a repository holds and syncs it."""
    if user["role"] not in repositories.DEVELOPERS:
        raise HTTPException(403, "Agent assets are open to developers and reviewers.")
    return user


class SyncIn(BaseModel):
    model_config = {"extra": "forbid"}
    repository: str = Field(min_length=1, max_length=400, description="The repository's id, as the list gives it.")


def _snapshot(repository: repositories.Repository, found: asset_store.Snapshot) -> dict:
    counted = {name: found.changes[name] for name in ("added", "changed", "removed")}
    return {"commit": found.commit, "branch": found.branch, "read_at": found.read_at, "read_by": found.read_by, "changes": counted,
            "changed": found.changes["items"], "problems": [asdict(problem) for problem in found.problems],
            "link": f"{repository.address.web}/tree/{found.commit}"}


def _listed(repository: repositories.Repository, standing: asset_store.Standing) -> dict:
    found = standing.snapshot
    return {"id": repository.id, "address": repository.address.web, "branch": repository.branch, "access": repository.access,
            "tools": dict(repository.tools), "snapshot": _snapshot(repository, found) if found else None,
            # Whether a run may use the snapshot: not one of a branch the file no longer names.
            "usable": repositories.in_use(repository, standing) is not None, "syncing": standing.syncing,
            "tried_at": standing.tried_at, "tried_by": standing.tried_by,
            "error": {"kind": standing.error_kind, "message": standing.error} if standing.error else None}


@router.get("/repositories")
def list_repositories(user=Depends(maintainer)):
    """The repositories the deployment lists and how each stands. `on` is false where none are set up, and `problem`
    says what is wrong with the file that lists them."""
    listing = repositories.listing()
    standing = asset_store.standing([repository.id for repository in listing.repositories])
    return {"on": listing.on, "problem": listing.problem, "setting": repositories.FILE, "reads": repositories.READS,
            "profile": {"id": copilot.PROFILE, "label": copilot.LABEL, "read_on": copilot.READ_ON, "coverage": copilot.COVERAGE},
            "items": [_listed(repository, standing[repository.id]) for repository in listing.repositories]}


@router.post("/repositories/sync")
def sync_repository(body: SyncIn, request: Request, user=Depends(maintainer)):
    """Read a listed repository's branch as it is now and put what it holds in use. Answers with what changed. A
    repository that cannot be read keeps the snapshot it has."""
    repository = repositories.open_to(user).get(body.repository.casefold())
    if repository is None:
        raise HTTPException(404, "This deployment lists no such repository.")

    def work() -> dict:
        found, made = repositories.sync(repository, user["name"])
        told = _snapshot(repository, found) | {"repository": repository.id, "made": made}
        # Changes are those of this sync, and one that found the same commit made none.
        return told if made else told | {"changes": dict.fromkeys(told["changes"], 0), "changed": []}

    return streaming.respond(request, work)
