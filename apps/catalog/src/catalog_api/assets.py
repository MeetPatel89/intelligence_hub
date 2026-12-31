"""The agents, skills and instructions that teams keep in Git, for whoever maintains them: which repositories the
deployment lists and how each stands, a sync of one (`repositories`), and what was read of them.

Open to developers and reviewers. Everyone else meets these files where they use them, in an investigation.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ihub_assets import Asset, Kind, State, copilot, detail_to_json
from ihub_semantic import asset_store
from ihub_semantic.investigation import tools

from . import repositories, streaming
from .auth import current_user

router = APIRouter(prefix="/api", tags=["Agent assets"])
# Related files one asset is shown with. All of them are counted.
RELATED = 50


def maintainer(user: dict = Depends(current_user)) -> dict:
    """Who sees what a repository holds and syncs it."""
    if user["role"] not in repositories.DEVELOPERS:
        raise HTTPException(403, "Agent assets are open to developers and reviewers.")
    return user


def _repository(name: str, user: dict) -> repositories.Repository:
    found = repositories.open_to(user).get(name.casefold())
    if found is None:
        raise HTTPException(404, "This deployment lists no such repository.")
    return found


# ---------------------------------------------------------------- repositories

class SyncIn(BaseModel):
    model_config = {"extra": "forbid"}
    repository: str = Field(min_length=1, max_length=400, description="The repository's id, as the list gives it.")


def _snapshot(repository: repositories.Repository, found: asset_store.Snapshot) -> dict:
    counted = {name: found.changes[name] for name in ("added", "changed", "removed")}
    return {"commit": found.commit, "branch": found.branch, "read_at": found.read_at, "read_by": found.read_by, "changes": counted,
            "changed": found.changes["items"], "problems": [asdict(problem) for problem in found.problems],
            "link": f"{repository.address.web}/tree/{found.commit}"}


def _listed(repository: repositories.Repository, standing: asset_store.Standing, counts: list[dict]) -> dict:
    found = standing.snapshot
    return {"id": repository.id, "address": repository.address.web, "branch": repository.branch, "access": repository.access,
            "tools": dict(repository.tools), "snapshot": _snapshot(repository, found) if found else None,
            # Whether a run may use the snapshot: not one of a branch the file no longer names.
            "usable": repositories.in_use(repository, standing) is not None, "syncing": standing.syncing,
            "counts": [{name: row[name] for name in ("kind", "state", "count")} for row in counts if found and row["snapshot"] == found.id],
            "tried_at": standing.tried_at, "tried_by": standing.tried_by,
            "error": {"kind": standing.error_kind, "message": standing.error} if standing.error else None}


@router.get("/repositories")
def list_repositories(user=Depends(maintainer)):
    """The repositories the deployment lists, how each stands and how many assets of each kind and state a run may use
    of it. `on` is false where none are set up, and `problem` says what is wrong with the file that lists them."""
    listing = repositories.listing()
    standing = asset_store.standing([repository.id for repository in listing.repositories])
    counts = asset_store.counts([found.id for one in listing.repositories if (found := repositories.in_use(one, standing[one.id]))])
    return {"on": listing.on, "problem": listing.problem, "setting": repositories.FILE,
            "reads": {name: read.label for name, read in tools.READS.items()},
            "profile": {"id": copilot.PROFILE, "label": copilot.LABEL, "read_on": copilot.READ_ON, "coverage": copilot.COVERAGE},
            "items": [_listed(repository, standing[repository.id], counts) for repository in listing.repositories]}


@router.post("/repositories/sync")
def sync_repository(body: SyncIn, request: Request, user=Depends(maintainer)):
    """Read a listed repository's branch as it is now and put what it holds in use. Answers with what changed. A
    repository that cannot be read keeps the snapshot it has."""
    repository = _repository(body.repository, user)

    def work() -> dict:
        found, made = repositories.sync(repository, user["name"])
        told = _snapshot(repository, found) | {"repository": repository.id, "made": made}
        # Changes are those of this sync, and one that found the same commit made none.
        return told if made else told | {"changes": dict.fromkeys(told["changes"], 0), "changed": []}

    return streaming.respond(request, work)


# ---------------------------------------------------------------- what was read of them

def _named(repository: repositories.Repository, snapshot: asset_store.Snapshot, asset: Asset) -> dict:
    """An asset in a list. `reason` says why one that is not ready cannot be used."""
    reason = next((problem.message for problem in asset.problems if problem.weight == asset.state), None)
    return {"key": asset_store.key_of(*asset.key), "repository": repository.id, "kind": asset.kind, "name": asset.name,
            "path": asset.path, "item": asset.item, "description": asset.description, "state": asset.state, "reason": reason,
            "link": repository.address.file(snapshot.commit, asset.path)}


@router.get("/assets")
def list_assets(repository: str | None = Query(None, max_length=400), kind: Kind | None = None, state: State | None = None,
                q: str = Query("", max_length=200), by: Literal["kind", "repository", "state"] = "kind",
                limit: int = Query(asset_store.PAGE_SIZE, ge=1, le=asset_store.PAGE_MAX), cursor: str | None = Query(None, max_length=2000),
                user=Depends(maintainer)):
    """What the snapshots in use hold, a page at a time and grouped `by` kind, repository or state."""
    listed = [_repository(repository, user)] if repository else list(repositories.open_to(user).values())
    found = repositories.read_of(listed)
    of = {snapshot.id: (one, snapshot) for one in listed if (snapshot := found.get(one.id))}
    items, following, total = asset_store.page(list(of), kinds=[kind] if kind else asset_store.LISTED_KINDS, states=[state] if state else (),
                                               q=q, by=by, limit=limit, cursor=cursor)
    return {"items": [_named(*of[snapshot], asset) for snapshot, asset in items], "next": following, "total": total}


@router.get("/assets/{key}")
def get_asset(key: str, repository: str = Query(max_length=400), user=Depends(maintainer)):
    """One asset: its text, what it declares, its problems, what goes with it, and for an agent the reads of the
    catalog a run would give it. `key` names it in every snapshot of its repository that has it."""
    where = _repository(repository, user)
    snapshot = repositories.read_of([where]).get(where.id)
    asset = asset_store.asset(snapshot.id, key) if snapshot else None
    if asset is None:
        raise HTTPException(404, "The files in use have no such asset. It may have been moved or removed in Git.")
    related = copilot.related(asset_store.assets(snapshot.id), asset)
    return _named(where, snapshot, asset) | {
        "commit": snapshot.commit, "branch": snapshot.branch, "read_at": snapshot.read_at, "body": asset.body,
        "facts": detail_to_json(asset.detail), "problems": [asdict(problem) for problem in asset.problems],
        "tools": granted(where, asset) if asset.kind == "agent" else None,
        "related": [_named(where, snapshot, one.asset) | {"how": one.how} for one in related[:RELATED]], "related_total": len(related)}


def granted(repository: repositories.Repository, agent: Asset) -> dict:
    """What an agent asks for and what a run gives it."""
    allowed, denied = tools.grants(agent.detail.tools, repository.tools)
    return {"mode": agent.detail.tools.mode, "denied": [asdict(one) for one in denied],
            "allowed": [{"name": tools.READS[one.read].tool, "label": tools.READS[one.read].label, "names": one.names} for one in allowed]}
