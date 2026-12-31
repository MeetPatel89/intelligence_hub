"""Read one commit of a repository through a profile: the files that matter, then what they bring in.

The branch is resolved once. The tree and every file are read from that commit, so what comes back describes one
state of the repository. Any failure of the source, and any limit reached, ends the reading with an error: there
is no half-read inventory that could be mistaken for a repository whose files are gone.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import time

from . import copilot, safe
from .model import Asset, Problem
from .source import Entry, Files, Limits, Source, SourceError

PATH_CHARS = 400


def length(text: str) -> int:
    """How long a text is as databases, browsers and Windows count it: an emoji is two characters."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


@dataclass(frozen=True)
class Inventory:
    """What one commit keeps for a coding assistant. `problems` are about the repository as a whole."""
    commit: str
    profile: str
    assets: tuple[Asset, ...]
    problems: tuple[Problem, ...] = ()


def read(source: Source, commit: str, limits: Limits = Limits(), *, profile=copilot,
         progress: Callable[[int, int], None] | None = None) -> Inventory:
    """The inventory of `commit`, which came from `source.resolve`. `progress` is told how many of the files known
    to be needed are read, now and then again while they are made sense of, and stops the reading by raising."""
    ends = time.monotonic() + limits.seconds
    entries, problems = _entries(source.tree(commit), limits, profile, ends)
    asked = held = 0

    def check() -> None:
        _in_time(ends)
        if progress is not None:
            progress(asked, asked)

    files = Files(entries, {}, {}, limits.package_files, check)
    wanted = profile.recognized(entries)
    with ThreadPoolExecutor(limits.workers, thread_name_prefix="asset-read") as pool:
        while wanted:
            asked += len(wanted)
            if asked > limits.files:
                raise SourceError("too_many_files", f"The repository holds more than {limits.files:,} files for a coding "
                                  "assistant, which is the most that are read.")
            fetched = [entries[path] for path in sorted(wanted) if _readable(entries[path], files, limits)]
            waiting = {pool.submit(_text, source, entry, limits, ends): entry for entry in fetched}
            try:
                for done, (job, entry) in enumerate(waiting.items(), 1):
                    size, text, refused = job.result()
                    held += size
                    if held > limits.total_bytes:
                        raise SourceError("too_large", f"The files to read are larger than {limits.total_bytes // 1_000_000} MB together.")
                    if refused:
                        files.refused[entry.path] = refused
                    else:
                        files.texts[entry.path] = text
                    if progress is not None:
                        progress(asked - len(fetched) + done, asked)
            finally:
                for job in waiting:
                    job.cancel()
            wanted = profile.wants(files)
    found = tuple(profile.assets(files))
    if len(found) > limits.assets:
        raise SourceError("too_many_files", f"The repository declares more than {limits.assets:,} agents, skills, instructions "
                          "and servers, which is the most that are kept.")
    return Inventory(commit, profile.PROFILE, found, (*problems, *profile.unfollowed(entries)))


def _entries(tree: Iterable[Entry], limits: Limits, profile, ends: float) -> tuple[dict[str, Entry], list[Problem]]:
    """The files of the tree that matter, by path. A path no file of a repository should have is left out."""
    found: dict[str, Entry] = {}
    problems: list[Problem] = []
    for seen, entry in enumerate(tree, 1):
        if seen > limits.entries:
            raise SourceError("too_large", f"The repository holds more than {limits.entries:,} files.")
        if not seen % 10_000:
            _in_time(ends)
        if not profile.keeps(entry):
            continue
        path = entry.path
        plain = path.isprintable() and "\\" not in path and not any(part in ("", ".", "..") for part in path.split("/"))
        if plain and length(path) <= PATH_CHARS:
            found[path] = entry
        elif len(problems) < 20:
            problems.append(Problem("path", f"A file whose path is longer than {PATH_CHARS} characters was left out." if plain else
                                    "A file whose path is not a plain one was left out.", "invalid"))
    return found, problems


def _readable(entry: Entry, files: Files, limits: Limits) -> bool:
    if entry.regular and entry.size <= limits.file_bytes:
        return True
    files.refused[entry.path] = (f"is larger than {limits.file_bytes // 1000} KB, the most that is read" if entry.regular
                                 else "is a link or a submodule, which is not followed")
    return False


def _in_time(ends: float) -> None:
    if time.monotonic() > ends:
        raise SourceError("timeout", "Reading the repository took too long.")


def _text(source: Source, entry: Entry, limits: Limits, ends: float) -> tuple[int, str, str | None]:
    _in_time(ends)
    data = source.read(entry, limits.file_bytes)
    try:
        return len(data), safe.text_of(data), None
    except safe.Malformed as error:
        return len(data), "", str(error)
