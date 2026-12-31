"""A repository in memory, for tests and demonstrations: a `Source` with branches, commits and Git's digests."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib

from .source import FILE, LINK, SUBMODULE, Entry, SourceError


@dataclass(frozen=True)
class Special:
    """A file that is not a plain text: a link (its text is where it points), a submodule or an executable."""
    data: str | bytes = ""
    mode: str = FILE


def link(to: str) -> Special:
    return Special(to, LINK)


def submodule() -> Special:
    return Special("0" * 40, SUBMODULE)


class Repository:
    """Files under a branch. Each `commit` replaces what the branch holds and leaves earlier commits readable."""

    def __init__(self, files: Mapping[str, str | bytes | Special] | None = None, branch: str = "main"):
        self.branches: dict[str, str] = {}
        self.commits: dict[str, tuple[Entry, ...]] = {}
        self.blobs: dict[str, bytes] = {}
        self.read_paths: list[str] = []
        if files is not None:
            self.commit(files, branch)

    def commit(self, files: Mapping[str, str | bytes | Special], branch: str = "main") -> str:
        entries = []
        for path, held in sorted(files.items()):
            held = held if isinstance(held, Special) else Special(held)
            data = held.data.encode() if isinstance(held.data, str) else held.data
            digest = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            self.blobs[digest] = data
            entries.append(Entry(path, digest, 0 if held.mode == SUBMODULE else len(data), held.mode))
        commit = hashlib.sha1(repr((self.branches.get(branch), entries)).encode()).hexdigest()
        self.commits[commit], self.branches[branch] = tuple(entries), commit
        return commit

    def resolve(self, branch: str) -> str:
        if branch not in self.branches:
            raise SourceError("not_found", "The repository has no such branch.")
        return self.branches[branch]

    def tree(self, commit: str) -> tuple[Entry, ...]:
        return self.commits[commit]

    def read(self, entry: Entry, limit: int) -> bytes:
        self.read_paths.append(entry.path)
        return self.blobs[entry.digest]
