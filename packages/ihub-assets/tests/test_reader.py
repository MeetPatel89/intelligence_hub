"""Reading one commit: whole or not at all, within its limits."""
import json
import threading
import time

import pytest

from ihub_assets import Entry, Limits, SourceError, read
from ihub_assets.testing import Repository

FILES = {"AGENTS.md": "See @docs/a.md", "docs/a.md": "A.", "src/main.py": "print()", "README.md": "Not read."}


def test_only_what_is_needed_is_read_and_from_the_commit_given():
    repository = Repository(FILES)
    first = repository.resolve("main")
    repository.commit(FILES | {"docs/a.md": "B."})
    seen = []
    inventory = read(repository, first, progress=lambda done, total: seen.append((done, total)))
    assert repository.read_paths == ["AGENTS.md", "docs/a.md"] and sorted(set(seen)) == [(1, 1), (2, 2)] and seen == sorted(seen)
    assert [asset.body for asset in inventory.assets] == ["See @docs/a.md", "A."]
    assert (inventory.commit, inventory.profile) == (first, "copilot-repository/2")


@pytest.mark.parametrize("limits, kind", [
    (Limits(entries=3), "too_large"), (Limits(files=1), "too_many_files"), (Limits(total_bytes=15), "too_large"),
    (Limits(seconds=-1), "timeout")])
def test_a_limit_ends_the_reading(limits, kind):
    repository = Repository(FILES)
    with pytest.raises(SourceError) as stopped:
        read(repository, repository.resolve("main"), limits)
    assert stopped.value.kind == kind


def test_a_failure_leaves_no_half_read_inventory():
    class Failing(Repository):
        def read(self, entry, limit):
            if entry.path == "docs/a.md":
                raise SourceError("unreachable", "The server did not answer.")
            return super().read(entry, limit)

    repository = Failing(FILES)
    with pytest.raises(SourceError, match="did not answer"):
        read(repository, repository.resolve("main"))


def test_whoever_waits_can_stop_it():
    class Stopped(Exception):
        pass

    def stop(done, total):
        raise Stopped

    repository = Repository(FILES)
    with pytest.raises(Stopped):
        read(repository, repository.resolve("main"), progress=stop)
    assert repository.read_paths == ["AGENTS.md"]


def test_making_sense_of_the_files_takes_no_longer_than_the_whole_may():
    fields = "\n".join(f"k{n}: [a, b, {{c: d}}]" for n in range(620))
    slow = Repository({f".github/agents/a{n}.agent.md": f"---\ndescription: d\n{fields}\n---\n{n}" for n in range(200)})
    began = time.monotonic()
    with pytest.raises(SourceError) as stopped:
        read(slow, slow.resolve("main"), Limits(seconds=0.5))
    assert stopped.value.kind == "timeout" and time.monotonic() - began < 5
    seen = []

    def leave(done, total):
        seen.append(done)
        if seen.count(200) > 20:  # every file is there, and some have been made sense of
            raise InterruptedError

    with pytest.raises(InterruptedError):
        read(slow, slow.resolve("main"), progress=leave)


def test_what_a_repository_may_declare_has_a_limit():
    servers = {f"{n}/.mcp.json": json.dumps({"mcpServers": {f"s{k}": {"url": "x"} for k in range(10)}}) for n in range(3)}
    repository = Repository(servers)
    assert len(read(repository, repository.resolve("main"), Limits(assets=30)).assets) == 30
    with pytest.raises(SourceError, match="more than 29") as stopped:
        read(repository, repository.resolve("main"), Limits(assets=29))
    assert stopped.value.kind == "too_many_files"


def test_files_are_read_a_few_at_a_time():
    class Counting(Repository):
        now = most = 0
        lock = threading.Lock()

        def read(self, entry, limit):
            with self.lock:
                self.now += 1
                self.most = max(self.most, self.now)
            time.sleep(0.01)
            with self.lock:
                self.now -= 1
            return super().read(entry, limit)

    repository = Counting({f"d{n}/AGENTS.md": f"{n}" for n in range(40)})
    assert len(read(repository, repository.resolve("main")).assets) == 40 and 1 < repository.most <= 6


@pytest.mark.parametrize("path", ["../AGENTS.md", "/AGENTS.md", "a//AGENTS.md", "a\\b/AGENTS.md", "a/./AGENTS.md", "a\n/AGENTS.md",
                                  "x" * 400 + "/AGENTS.md", "\U0001f680" * 200 + "/AGENTS.md"])
def test_a_path_no_repository_has_is_left_out(path):
    repository = Repository({path: "x", "GEMINI.md": "y"})
    inventory = read(repository, repository.resolve("main"))
    assert [asset.path for asset in inventory.assets] == ["GEMINI.md"] and [p.code for p in inventory.problems] == ["path"]
    assert repository.read_paths == ["GEMINI.md"]


def test_a_large_repository_is_looked_through_by_name():
    class Large(Repository):
        def tree(self, commit):
            yield from (Entry(f"src/pkg{n % 500}/deep/er/file{n}.py", "0" * 40, 10) for n in range(300_000))
            yield from super().tree(commit)

    repository = Large(FILES)
    began = time.monotonic()
    assert len(read(repository, repository.resolve("main")).assets) == 2
    assert time.monotonic() - began < 10


def test_many_skills_among_many_documents_are_read_in_a_time_that_grows_with_them():
    files = {f"docs/{n // 100}/{n}.md": "x" for n in range(20_000)}
    for n in range(300):
        files |= {f".github/skills/s{n}/SKILL.md": f"---\nname: s{n}\ndescription: d\n---\nSee a.md", f".github/skills/s{n}/a.md": f"{n}"}
    repository = Repository(files)
    began = time.monotonic()
    assert len(read(repository, repository.resolve("main")).assets) == 600
    assert time.monotonic() - began < 5
