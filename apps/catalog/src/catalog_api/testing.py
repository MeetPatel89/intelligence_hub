"""A stand-in for GitHub's REST API over repositories in memory, for tests and demonstrations.

    hub = GitHub({"github.example.com/data/agent-files": Repository({"AGENTS.md": "Cite object IDs."})})
    github.use_transport(httpx.MockTransport(hub))

It answers the three requests `catalog_api.github` makes, for a repository of `ihub_assets.testing`, and refuses any
other: another method, server or path, or a request without the sign-in.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import unquote

import httpx

from ihub_assets import SUBMODULE, Entry
from ihub_assets.testing import Folder, Repository

from . import github

TOKEN = "github-token-fixture"


class GitHub:
    """`asked` holds the path of every request below its repository. `shorten` is the number of entries above which
    a recursive listing is cut short, as GitHub's is. `instead(path)` may answer a request in place of the
    repository, by returning a response or raising."""

    def __init__(self, repositories: Mapping[str, Repository], *, shorten: int | None = None,
                 instead: Callable[[str], httpx.Response | None] | None = None):
        self.repositories = {name.casefold(): held for name, held in repositories.items()}
        self.shorten, self.instead, self.asked = shorten, instead, []
        self._folders: dict[str, tuple[Entry, ...]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", request.method
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"message": "Bad credentials"})
        host, path = request.url.host, request.url.path
        host, path = (host.removeprefix("api."), path) if host.startswith("api.") else (host, path.removeprefix("/api/v3"))
        _, repos, owner, name, asked = path.split("/", 4)
        held = self.repositories.get(f"{host}/{owner}/{name}".casefold())
        assert repos == "repos"
        self.asked.append(asked)
        if self.instead is not None and (answer := self.instead(asked)) is not None:
            return answer
        kind, _, digest = asked.rpartition("/")
        if held is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if asked.startswith("git/ref/heads/"):
            branch = unquote(asked.removeprefix("git/ref/heads/"))
            commit = held.head(branch)
            return httpx.Response(200, json={"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": commit}}) if commit else (
                httpx.Response(404, json={"message": "Not Found"}))
        if kind == "git/trees" and (digest in held.commits or digest in self._folders):
            files = held.commits[digest] if digest in held.commits else self._folders[digest]
            return self._tree(digest, files, "recursive" in request.url.params)
        if kind == "git/blobs" and digest in held.blobs:
            data = held.blobs[digest]
            return httpx.Response(200, json={"sha": digest, "encoding": "base64", "size": len(data),
                                             "content": base64.encodebytes(data).decode()})
        return httpx.Response(404, json={"message": "Not Found"})

    def _tree(self, digest: str, files: tuple[Entry, ...], recursive: bool) -> httpx.Response:
        folders: dict[str, list[Entry]] = {}
        for entry in files:
            parts = entry.path.split("/")
            for depth in range(1, len(parts)):
                folders.setdefault("/".join(parts[:depth]), []).append(entry)
        listed = []
        for path, inside in folders.items():
            own = tuple(Entry(entry.path[len(path) + 1:], entry.digest, entry.size, entry.mode) for entry in inside)
            sha = hashlib.sha1(repr((path, own)).encode()).hexdigest()
            self._folders[sha] = own
            listed.append({"path": path, "mode": "040000", "type": "tree", "sha": sha})
        listed += [{"path": entry.path, "mode": entry.mode, "type": "commit" if entry.mode == SUBMODULE else "blob", "sha": entry.digest}
                   | ({} if entry.mode == SUBMODULE else {"size": entry.size}) for entry in files]
        if not recursive:
            listed = [item for item in listed if "/" not in item["path"]]
        cut = recursive and self.shorten is not None and len(listed) > self.shorten
        return httpx.Response(200, json={"sha": digest, "tree": listed[:self.shorten] if cut else listed, "truncated": cut})


def serve(folder: Path, listing: Path, entries: Mapping[str, Mapping]) -> None:
    """Set this process up with repositories that are folders of this machine, in the place of GitHub, for
    demonstrations. `entries` has what the file that lists repositories says of each (`catalog_api.repositories`), by
    the name of its folder below `folder`. The file is written to `listing`."""
    host = "https://github.example.com/data/"
    listing.write_text(json.dumps({host + name: entry for name, entry in entries.items()}), encoding="utf-8")
    os.environ.update({"IHUB_REPOSITORIES_FILE": str(listing), github.TOKEN: TOKEN})
    hub = GitHub({github.address(host + name).id: Folder(folder / name) for name in entries})
    github.use_transport(httpx.MockTransport(hub))
