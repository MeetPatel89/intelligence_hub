"""Read a repository from GitHub: the commit a branch is at, that commit's files, one file's content.

It reads and never writes. Every request is a GET to the API of the one server an address names, and a redirect
is not followed, so the sign-in goes nowhere else. What comes back is bounded in size and the whole reading in
time, and a file's content is compared with the digest its commit gives it.

The sign-in is the token `CATALOG_GITHUB_TOKEN` holds. Without one, on a person's own machine, it is the sign-in
that GitHub's command-line tool keeps: `gh auth token` is asked once for each reading, and its answer stays in
memory until that reading ends. A server many people share never uses the sign-in of the account it runs as.

Errors (`ihub_assets.SourceError`) are this module's own sentences. None repeats what GitHub answered, and none
holds a token or a header.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import quote, urlsplit

import httpx

from ihub_assets import EXECUTABLE, FILE, LINK, SUBMODULE, Entry, SourceError
from ihub_semantic import scratch

from . import outbound

TOKEN = "CATALOG_GITHUB_TOKEN"
REQUEST_S = 20.0
# A request that failed for a passing reason is made again after each of these pauses, or after the time GitHub
# asks for when that is at most `PATIENCE_S`.
PAUSES_S, PATIENCE_S = (0.5, 2.0), 15.0
# GitHub answers with at most 7 MB of a tree. A larger repository is read folder by folder, in at most this many
# requests.
TREE_BYTES, TREE_REQUESTS = 40_000_000, 400
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?")
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")

_transport: httpx.BaseTransport | None = None
_gh: Callable[[str], str] | None = None
_sleep = time.sleep


def use_transport(transport: httpx.BaseTransport | None) -> None:
    """Answer this module's requests from `transport`: a test's stand-in for GitHub."""
    global _transport
    _transport = transport


def use_gh(answer: Callable[[str], str] | None) -> None:
    """Ask `answer(host)` for the sign-in in place of the command-line tool: a test's stand-in for `gh`."""
    global _gh
    _gh = answer


# ---------------------------------------------------------------- a repository's address

@dataclass(frozen=True)
class Address:
    """A repository on GitHub, by the server it is on, its owner and its name."""
    host: str
    owner: str
    name: str

    @property
    def id(self) -> str:
        """What the app knows it by. GitHub ignores the case of owners and names."""
        return f"{self.host}/{self.owner}/{self.name}".casefold()

    @property
    def web(self) -> str:
        return f"https://{self.host}/{self.owner}/{self.name}"

    @property
    def api(self) -> str:
        server = ("https://api.github.com" if self.host == "github.com" else
                  f"https://api.{self.host}" if self.host.endswith(".ghe.com") else f"https://{self.host}/api/v3")
        return f"{server}/repos/{self.owner}/{self.name}"

    def file(self, commit: str, path: str) -> str:
        """The page of a file as it was in that commit."""
        return f"{self.web}/blob/{commit}/{quote(path)}"


def address(text: str) -> Address:
    """A repository's address as a browser shows it. The ValueError for any other does not repeat it: it may hold a
    password."""
    try:
        site = urlsplit(text.strip())
        owner, name = site.path.strip("/").removesuffix(".git").split("/")
    except ValueError:
        owner = name = ""
        site = urlsplit("")
    host = site.netloc.casefold()
    if (site.scheme != "https" or site.query or site.fragment or not _HOST.fullmatch(host) or
            any(not _NAME.fullmatch(part) or part in (".", "..") for part in (owner, name))):
        raise ValueError("a repository's address is written like https://github.example.com/owner/name, with nothing "
                         "before the server's name and nothing after the repository's")
    return Address(host, owner, name)


# ---------------------------------------------------------------- the sign-in

@dataclass(frozen=True)
class SignIn:
    token: str = field(repr=False)
    refused: str  # what to do when GitHub does not accept it


def has_token() -> bool:
    return bool((os.environ.get(TOKEN) or "").strip())


def sign_in(host: str) -> SignIn:
    """The sign-in for a server. Raises `SourceError` with what is missing."""
    given = (os.environ.get(TOKEN) or "").strip()
    if given:
        return SignIn(_checked(given, f"{TOKEN} does not hold a token."),
                      f"GitHub did not accept {TOKEN}. It may have expired: put a new one in its place.")
    if os.environ.get("CATALOG_IDENTITY_MODE", "demo") != "demo":
        raise SourceError("no_sign_in", f"This server has no sign-in for GitHub: {TOKEN} is not set.")
    again = f"Run `gh auth login --hostname {host}` there"
    held = _checked((_gh or _ask_gh)(host), f"The machine that runs this app is not signed in to {host}, or its sign-in has expired. "
                                            f"{again}, or set {TOKEN}.")
    return SignIn(held, f"GitHub did not accept the sign-in of the machine that runs this app. {again}.")


def _checked(token: str, missing: str) -> str:
    if not token or not token.isascii() or not token.isprintable() or " " in token or len(token) > 1_000:
        raise SourceError("no_sign_in", missing)
    return token


def _ask_gh(host: str) -> str:
    """The token `gh` keeps for a server, or "" when nobody is signed in to it.

    `gh` renews a sign-in that is about to expire before it answers, and one that is killed halfway loses it. So a `gh`
    that takes too long is no longer waited for, and is left to finish."""
    if scratch.testing():
        raise SourceError("no_sign_in", "A test asks a stand-in for the sign-in (github.use_gh), never this machine's own.")
    program = shutil.which("gh")
    if program is None:
        raise SourceError("no_sign_in", "GitHub's command-line tool `gh` is not installed on the machine that runs this app. "
                          f"Install it and run `gh auth login --hostname {host}`, or set {TOKEN}.")
    late = "GitHub's command-line tool `gh` did not answer"
    try:
        asked = subprocess.Popen([program, "auth", "token", "--hostname", host], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True)
        said, _ = asked.communicate(timeout=REQUEST_S)
    except subprocess.TimeoutExpired:
        threading.Thread(target=asked.communicate, name="gh", daemon=True).start()
        raise SourceError("no_sign_in", f"{late} in time. It may be renewing the sign-in: sync again in a few minutes.") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SourceError("no_sign_in", f"{late} on the machine that runs this app.") from None
    return said.strip() if asked.returncode == 0 else ""


# ---------------------------------------------------------------- reading

class _Passing(SourceError):
    """A failure that the same request may not meet again, after `after` seconds."""

    def __init__(self, kind: str, message: str, after: float = 0):
        super().__init__(kind, message)
        self.after = after


def _unknown() -> SourceError:
    return SourceError("bad_answer", "What answered is not GitHub's API. Check the address in the repositories file, and whether "
                       "a proxy or a sign-in page stands in between.")


class Client:
    """One repository for the length of one reading: an `ihub_assets.Source`. Use it as a context manager."""

    def __init__(self, repository: Address, *, seconds: float = 120):
        self.address, self._ends = repository, time.monotonic() + seconds
        self._sign_in = sign_in(repository.host)
        if _transport is None and scratch.testing():
            raise SourceError("unreachable", "A test reads a stand-in for GitHub (github.use_transport), never GitHub.")
        try:
            self._http = outbound.client(REQUEST_S, _transport)
        except ValueError as error:
            raise SourceError("unreachable", str(error)) from None

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_) -> None:
        self._http.close()

    def resolve(self, branch: str) -> str:
        """The commit the branch is at now. The branch is asked for by its whole name, and the answer has to be about
        that one: never a tag, a pull request, or another branch that a shorter name could also mean."""
        found = self._json(f"/git/ref/{quote('heads/' + branch)}", 100_000,
                           missing=f"GitHub shows no branch `{branch}` of this repository to the sign-in the app uses. "
                                   "Check both in the repositories file, and that the sign-in may read the repository.")
        at = found.get("object")
        if (found.get("ref") != f"refs/heads/{branch}" or not isinstance(at, dict) or at.get("type") != "commit" or
                not isinstance(at.get("sha"), str) or not _SHA.fullmatch(at["sha"])):
            raise _unknown()
        return at["sha"]

    def tree(self, commit: str) -> Iterator[Entry]:
        """Every file of the commit. GitHub shortens a long answer and says so. That folder is then asked for its
        own files and folders alone, and each of those folders in turn."""
        waiting, asked = [("", commit)], 0
        while waiting:
            folder, digest = waiting.pop()
            items, whole = self._tree(digest, recursive=True)
            asked += 1
            if not whole:
                items, whole = self._tree(digest, recursive=False)
                asked += 1
                waiting += [(f"{folder}{item['path']}/", item["sha"]) for item in items if item["type"] == "tree"]
            if not whole or asked + len(waiting) > TREE_REQUESTS:
                raise SourceError("too_large", "The repository holds more files than this app can list.")
            for item in items:
                if item["type"] != "tree":
                    yield _entry(folder, item)

    def read(self, entry: Entry, limit: int) -> bytes:
        """A file's content, which is what its commit says it is or an error."""
        found = self._json(f"/git/blobs/{entry.digest}", 2 * limit + 10_000)
        try:
            if found["encoding"] != "base64":
                raise _unknown()
            data = base64.b64decode(found["content"])
        except (KeyError, TypeError, ValueError):
            raise _unknown() from None
        if len(data) > limit:
            raise SourceError("too_large", "A file is larger than its commit says.")
        whole = hashlib.new("sha1" if len(entry.digest) == 40 else "sha256", b"blob %d\0" % len(data) + data)
        if whole.hexdigest() != entry.digest:
            raise SourceError("bad_answer", "A file came back with other content than its commit says it has.")
        return data

    def _tree(self, digest: str, *, recursive: bool) -> tuple[list[dict], bool]:
        """What GitHub lists of a tree, and whether that is all of it."""
        found = self._json(f"/git/trees/{digest}", TREE_BYTES, {"recursive": "1"} if recursive else None)
        items, shortened = found.get("tree"), found.get("truncated")
        if not isinstance(items, list) or not isinstance(shortened, bool):
            raise _unknown()
        for item in items:
            if not (isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"] and
                    item.get("type") in ("blob", "tree", "commit") and isinstance(item.get("sha"), str) and _SHA.fullmatch(item["sha"])):
                raise _unknown()
        return items, not shortened

    def _json(self, path: str, limit: int, params: dict | None = None, **asked) -> dict:
        try:
            found = json.loads(self._get(path, limit, params=params, **asked))
        except (ValueError, RecursionError):
            raise _unknown() from None
        if not isinstance(found, dict):
            raise _unknown()
        return found

    def _get(self, path: str, limit: int, **asked) -> bytes:
        for pause in PAUSES_S:
            try:
                return self._once(path, limit, **asked)
            except _Passing as problem:
                wait = max(pause, problem.after)
                if wait > min(PATIENCE_S, self._ends - time.monotonic()):
                    raise
                _sleep(wait)
        return self._once(path, limit, **asked)

    def _once(self, path: str, limit: int, *, params: dict | None = None,
              missing: str = "GitHub no longer shows a part of this commit. Sync again.") -> bytes:
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self._sign_in.token}"}
        try:
            with self._http.stream("GET", self.address.api + path, params=params, headers=headers,
                                   timeout=min(REQUEST_S, self._left())) as answer:
                if answer.status_code != 200:
                    raise self._refusal(answer, missing)
                held = bytearray()
                for chunk in answer.iter_bytes():
                    held += chunk
                    self._left()
                    if len(held) > limit:
                        raise SourceError("too_large", "GitHub answered with more than this app reads.")
                return bytes(held)
        except httpx.TimeoutException:
            raise _Passing("timeout", "GitHub took too long to answer.") from None
        except httpx.HTTPError as error:  # the request it carries holds the sign-in
            if why := outbound.untrusted(error):
                raise SourceError("untrusted", f"The certificate shown for {self.address.host} is not trusted here: {why}. Where a "
                                  "network has a certificate authority of its own, IHUB_CA_BUNDLE names the file of its "
                                  "certificates.") from None
            raise _Passing("unreachable", f"{self.address.host} did not answer. Check the network of the machine that runs "
                                          "this app, and its proxy.") from None

    def _left(self) -> float:
        left = self._ends - time.monotonic()
        if left <= 0:
            raise SourceError("timeout", "Reading the repository took too long.")
        return left

    def _refusal(self, answer: httpx.Response, missing: str) -> SourceError:
        """Why GitHub gave no content, in this app's words."""
        status, headers = answer.status_code, answer.headers
        if status == 401:
            return SourceError("unauthorized", self._sign_in.refused)
        if status == 403 and "x-github-sso" in headers:
            return SourceError("sso", "The repository's organization asks for single sign-on. Authorize the sign-in for it on "
                                      "GitHub, then sync again.")
        if status == 429 or status == 403 and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers or
                                               _speaks_of_a_limit(answer)):
            after = _asked_to_wait(headers)
            return _Passing("rate_limited", "GitHub accepts no more requests of this sign-in for now. Try again in about "
                                            f"{max(1, math.ceil(after / 60))} min.", after)
        if status == 403:
            return SourceError("forbidden", "The sign-in the app uses may not read this repository's files.")
        if 300 <= status < 400:
            return SourceError("moved", "The repository or its branch has moved. Put its new address in the repositories file.")
        if status in (404, 409, 410, 422):
            return SourceError("not_found", missing)
        if status in (500, 502, 503, 504):
            return _Passing("unreachable", "GitHub cannot answer now. Try again later.")
        return SourceError("bad_answer", f"GitHub answered with a status this app does not know ({status}).")


def _entry(folder: str, item: dict) -> Entry:
    mode, size = item.get("mode"), item.get("size")
    if item["type"] == "commit":
        return Entry(folder + item["path"], item["sha"], 0, SUBMODULE)
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise _unknown()
    return Entry(folder + item["path"], item["sha"], size, mode if mode in (EXECUTABLE, LINK) else FILE)


def _speaks_of_a_limit(answer: httpx.Response) -> bool:
    """Whether the start of a refusal says it is about a limit: GitHub may name its second one nowhere else."""
    held = b""
    for chunk in answer.iter_bytes():
        held += chunk
        if len(held) > 4_000:
            break
    return b"rate limit" in held[:4_000].lower()


def _asked_to_wait(headers: httpx.Headers) -> float:
    """The seconds GitHub asks for, or a minute, which is what its guide says to wait when an answer names no time."""
    try:
        if "retry-after" in headers:
            return min(max(0, int(headers["retry-after"])), 86_400)
        return min(max(0, int(headers["x-ratelimit-reset"]) - time.time()), 86_400)
    except (KeyError, ValueError):
        return 60
