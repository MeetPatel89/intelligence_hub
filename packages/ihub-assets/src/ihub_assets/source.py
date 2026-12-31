"""Where a repository's files are read from: which commit a branch is at, that commit's files, one file's bytes.

A `Source` answers for one repository. It says where the bytes are and nothing of what a file means: a client of
a Git host and a repository in memory (`ihub_assets.testing`) are read the same way.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

FILE, EXECUTABLE, LINK, SUBMODULE = "100644", "100755", "120000", "160000"


class SourceError(Exception):
    """The repository could not be read. `kind` is one of a few words, and the message is safe to show: it holds
    nothing a server or a file said."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Entry:
    """One file of a commit's tree. `digest` is Git's own for its content, and `mode` Git's."""
    path: str
    digest: str
    size: int = 0
    mode: str = FILE

    @property
    def regular(self) -> bool:
        return self.mode in (FILE, EXECUTABLE)


@dataclass(frozen=True)
class Limits:
    """How much one reading of a repository may cost. Reaching a limit fails the reading and never shortens it.

    `entries` bounds the files of the tree that are looked at by name, `files` and `total_bytes` those that are
    read, `assets` what they may declare together, and `seconds` the whole reading, with making sense of what was
    read. A single file over `file_bytes` is not read, a skill of more than `package_files` files is not used, and
    the asset says so."""
    entries: int = 1_000_000
    files: int = 1_000
    file_bytes: int = 200_000
    total_bytes: int = 10_000_000
    assets: int = 5_000
    package_files: int = 200
    seconds: float = 120
    workers: int = 6


class Source(Protocol):
    def resolve(self, branch: str) -> str:
        """The commit the branch is at now. Everything read afterwards is read from that commit."""

    def tree(self, commit: str) -> Iterable[Entry]:
        """Every file of the commit, links and submodules among them, and no directories."""

    def read(self, entry: Entry, limit: int) -> bytes:
        """The content of a regular file, which is at most `limit` bytes. Called from several threads."""


@dataclass
class Files:
    """What is known of one commit: its files that matter, the texts read, and why a file was not read. A profile
    calls `check` for each file it works on: it ends a reading that takes too long or that nobody waits for."""
    entries: Mapping[str, Entry]
    texts: dict[str, str]
    refused: dict[str, str]
    package_files: int = Limits.package_files
    check: Callable[[], None] = field(default=lambda: None, repr=False)
    # What a profile worked out from the entries and a text already read, neither of which changes.
    memo: dict = field(default_factory=dict, repr=False)

    def seen(self, path: str) -> bool:
        return path in self.texts or path in self.refused
