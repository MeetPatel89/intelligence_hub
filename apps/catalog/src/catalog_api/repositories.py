"""The repositories this deployment takes agents, skills and instructions from, and a sync of one.

One file lists them, which `IHUB_REPOSITORIES_FILE` names and Git ignores:

    {
      "https://github.example.com/data/agent-files": {
        "branch": "main",
        "tools": {"catalog/get_metric": "definition", "catalog/get_lineage": "lineage"},
        "access": "everyone"
      }
    }

`branch` is the one branch whose files are used. `tools` says which read of the catalog (`READS`) a tool name in
that repository stands for: a name that is not here grants nothing. `access` is `everyone` who uses the app, or
`developers` for developers and reviewers alone.

Whoever may write this file decides all three, and nothing a repository holds can. It is read again whenever it
changes, so a repository, a branch or a tool taken out of it is out of use with the next request, and what was read
of a repository it no longer lists is deleted at the next sync of another. A file with a mistake lists nothing until
it is corrected, since a part of it could grant more than was meant.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import HTTPException

from ihub_assets import Limits, SourceError, ToolRequest, copilot, read, safe
from ihub_semantic import asset_store, progress
from ihub_semantic.budgets import BudgetStop
from ihub_semantic.investigation.tools import READS

from . import github

FILE = "IHUB_REPOSITORIES_FILE"
DEVELOPERS = ("developer", "reviewer")
MOST = 50  # repositories one file may list
FILE_BYTES = 1_000_000
LIMITS = Limits()
logger = logging.getLogger(__name__)
_FIELDS = {"branch", "tools", "access"}


@dataclass(frozen=True)
class Repository:
    address: github.Address
    branch: str
    tools: Mapping[str, str] = field(default_factory=dict)
    access: Literal["everyone", "developers"] = "everyone"

    @property
    def id(self) -> str:
        return self.address.id

    def open_to(self, user: Mapping) -> bool:
        return self.access == "everyone" or user["role"] in DEVELOPERS


@dataclass(frozen=True)
class Listing:
    """What the file says. Without the setting it is not `on`, and with a mistake in the file it has a `problem` and
    no repositories."""
    on: bool = False
    repositories: tuple[Repository, ...] = ()
    problem: str | None = None


def listing() -> Listing:
    name = (os.environ.get(FILE) or "").strip()
    if not name:
        return Listing()
    try:
        found = os.stat(name)
        return _listing(name, (found.st_mtime_ns, found.st_size, found.st_ino))
    except (OSError, ValueError):
        return Listing(True, problem=f"{FILE} names a file that this app cannot read.")


@lru_cache(maxsize=4)
def _listing(name: str, stamp: tuple[int, int, int]) -> Listing:
    if stamp[1] > FILE_BYTES:
        return Listing(True, problem=f"The file {FILE} names is too large to be a list of repositories.")
    try:
        return Listing(True, parse(Path(name).read_bytes()))
    except safe.Malformed as error:
        return Listing(True, problem=f"The file {FILE} names {error}.")
    except ValueError as error:
        return Listing(True, problem=f"The file {FILE} names has a mistake: {error}.")


def parse(data: bytes) -> tuple[Repository, ...]:
    """The repositories a file lists. A ValueError says what is wrong and in which entry, and repeats no address."""
    given = safe.load_json(safe.text_of(data))
    if not isinstance(given, dict):
        raise ValueError("it must be an object with a repository's address for each name")
    if len(given) > MOST:
        raise ValueError(f"it lists more than {MOST} repositories")
    found: dict[str, Repository] = {}
    for number, (address, entry) in enumerate(given.items(), 1):
        try:
            repository = _entry(address, entry)
        except ValueError as error:
            raise ValueError(f"in entry {number}, {error}") from None
        if repository.id in found:
            raise ValueError(f"entry {number} lists a repository a second time")
        found[repository.id] = repository
    return tuple(found.values())


def _entry(address: str, entry) -> Repository:
    where = github.address(address)
    if not isinstance(entry, dict):
        raise ValueError("a repository needs an object with its `branch`")
    if entry.keys() - _FIELDS:
        raise ValueError(f"only {', '.join(f'`{name}`' for name in sorted(_FIELDS))} can be given")
    branch, tools, access = entry.get("branch"), entry.get("tools", {}), entry.get("access", "everyone")
    if not isinstance(branch, str) or not _is_branch(branch):
        raise ValueError("`branch` must be the name of a branch, like main, and not a tag, a commit or a pull request")
    if access not in ("everyone", "developers"):
        raise ValueError("`access` must be everyone or developers")
    if not isinstance(tools, dict):
        raise ValueError("`tools` must be an object with a read of the catalog for each tool name")
    for selector, read_ in tools.items():
        asked, = copilot.asked_for(ToolRequest("list", (selector,)))
        if asked.kind != "server" or "*" in selector or not selector.isprintable() or len(selector) > 200:
            raise ValueError("a name in `tools` must be one tool of a server, like catalog/get_metric")
        if not isinstance(read_, str) or read_ not in READS:
            raise ValueError(f"a tool stands for one of: {', '.join(READS)}")
    return Repository(where, branch, tools, access)


def _is_branch(name: str) -> bool:
    """Whether Git allows it as the name of a branch, and it is not the full name of another kind of reference."""
    return (0 < len(name) <= 200 and name.isprintable() and not any(ch in name for ch in " ~^:?*[\\") and ".." not in name and "@{" not in name
            and not name.startswith(("-", "refs/")) and not name.endswith(".")
            and all(part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/")))


def open_to(user: Mapping) -> dict[str, Repository]:
    """The listed repositories this person may use, by id."""
    return {repository.id: repository for repository in listing().repositories if repository.open_to(user)}


def named(name: str, user: Mapping) -> Repository:
    """The listed repository of this id, for a person who may use it. To anybody else it does not exist."""
    found = open_to(user).get(name.casefold())
    if found is None:
        raise HTTPException(404, "This deployment lists no such repository.")
    return found


def in_use(repository: Repository, standing: asset_store.Standing) -> asset_store.Snapshot | None:
    """The snapshot a run may use: the one in use, unless it was read from another branch than the file names now, or
    by other rules than this version of the app has."""
    found = standing.snapshot
    return found if found and (found.branch, found.profile) == (repository.branch, copilot.PROFILE) else None


def read_of(repositories: Iterable[Repository]) -> dict[str, asset_store.Snapshot]:
    """The snapshot a run may use of each of these repositories, by their id. One that has none is left out."""
    by_id = {repository.id: repository for repository in repositories}
    found = {name: in_use(by_id[name], standing) for name, standing in asset_store.standing(list(by_id)).items()}
    return {name: snapshot for name, snapshot in found.items() if snapshot is not None}


def sync(repository: Repository, by: str) -> tuple[asset_store.Snapshot, bool]:
    """Read the branch as it is now. Returns the snapshot in use afterwards, and whether this sync made it.

    Raises `asset_store.Busy` while another sync of the repository runs, and `ihub_assets.SourceError` when it
    cannot be read: what was in use before is then still in use."""
    if github.has_token() and len({one.address.host for one in listing().repositories}) > 1:
        raise SourceError("no_sign_in", f"{github.TOKEN} is a sign-in to one server, and {FILE} lists repositories of several. "
                          "Remove it to use the sign-ins that `gh` keeps for each.")
    token = asset_store.begin(repository.id, by)
    try:
        with github.Client(repository.address, seconds=LIMITS.seconds) as source:
            with progress.step("Asking GitHub where the branch is", repository.branch):
                commit = source.resolve(repository.branch)
            found = read_of([repository]).get(repository.id)
            if found is not None and found.commit == commit:
                asset_store.unchanged(repository.id, token)
                return found, False
            with progress.step("Reading the agent files", f"commit {commit[:10]}"):
                inventory = read(source, commit, LIMITS, progress=lambda done, total: progress.check())
        with progress.step("Putting them in use"):
            made = asset_store.publish(repository.id, token, branch=repository.branch, inventory=inventory, by=by)
            listed = {one.id for one in listing().repositories}
            if repository.id in listed:  # and so the file can be read: what it no longer lists goes
                asset_store.keep_only(listed)
            return made, True
    except asset_store.Overtaken:
        raise
    except SourceError as error:
        asset_store.failed(repository.id, token, error.kind, str(error))
        raise
    except BaseException as error:
        if isinstance(error, BudgetStop) or not isinstance(error, Exception):
            asset_store.failed(repository.id, token, "stopped", "The last sync was stopped before it ended.")
        else:
            logger.exception("A sync of %s ended with an error", repository.id)
            asset_store.failed(repository.id, token, "failed", "The last sync ended with an error of the app itself. The app's log has it.")
        raise
