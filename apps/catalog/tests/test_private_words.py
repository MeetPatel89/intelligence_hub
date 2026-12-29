"""tools/private_words.py: a public repository compared with a list of words that is kept outside it."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
WORD = "Northwind Traders"  # stands for a name that must not be published


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"ihub_tool_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load_tool("private_words")
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository of its own, which reads nothing of the developer's git settings."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("IHUB_PRIVATE_WORDS", raising=False)
    for name in [name for name in os.environ if name.startswith("GIT_") and name not in ("GIT_CONFIG_GLOBAL",
                                                                                          "GIT_CONFIG_NOSYSTEM")]:
        monkeypatch.delenv(name)  # a hook that runs the tests hands down the repository it runs in
    root = tmp_path / "work"
    root.mkdir()
    git(root, "init", "--quiet", "--initial-branch", "main")
    git(root, "config", "user.name", "A Developer")
    git(root, "config", "user.email", "developer@example.test")
    (root / ".gitignore").write_text(".private-words\nkept-out/\n")
    (root / "README.md").write_text("# A project\n")
    commit(root, "Start")
    return root


def git(root, *arguments):
    return subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root, message, *options, email=None):
    git(root, "add", "--all")
    git(root, *(("-c", f"user.email={email}") if email else ()), "commit", "--quiet", *options, "--message", message)
    return git(root, "rev-parse", "HEAD")


def published(root):
    """Somewhere to push to, with what is committed so far pushed there."""
    remote = root.parent / "remote.git"
    git(root.parent, "init", "--quiet", "--bare", "--initial-branch", "main", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "--quiet", "origin", "main")
    return remote


def check(root, capsys, *arguments, words=(WORD,), stdin=None):
    if words is not None:
        (root / ".private-words").write_text("# kept outside the repository\n\n" + "\n".join(words) + "\n")
    capsys.readouterr()
    status = guard.main(list(arguments), root=root, env={}, stdin=stdin)
    said = capsys.readouterr()
    return status, said.out + said.err


def test_a_machine_with_no_list_has_nothing_to_compare_with_and_passes(repo, capsys):
    (repo / "notes.md").write_text(f"Built for {WORD}.\n")
    commit(repo, "Add notes")
    status, said = check(repo, capsys, words=None)
    assert status == 0 and "No list of private words on this machine" in said
    # A list with nothing in it is the same, and says so.
    status, said = check(repo, capsys, words=())
    assert status == 0 and "is empty" in said


def test_a_word_is_found_in_a_tracked_file_whatever_its_case_and_in_a_name(repo, capsys):
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text(f"One line.\nDeployed at NORTHWIND traders since May.\nAnd {WORD} again.\n")
    (repo / "northwind traders.txt").write_text("nothing in here\n")
    (repo / "logo.bin").write_bytes(b"\x89PNG\x00\x01" + b"made for northwind traders" + b"\xff\x00")
    (repo / "export.txt").write_bytes("first\r\nNorthwind Traders\r\n".encode("utf-16"))
    os.symlink("../northwind traders/shared", repo / "link")
    commit(repo, "Add files")
    published(repo)
    status, said = check(repo, capsys)
    assert status == 1
    lines = said.splitlines()
    assert lines[:-1] == ["docs/guide.md:2: line 3 of the list", "docs/guide.md:3: line 3 of the list",
                          "export.txt:2: line 3 of the list", "link (where it links to): line 3 of the list",
                          "logo.bin:1: line 3 of the list", "northwind traders.txt (its name): line 3 of the list"]
    assert lines[-1].startswith("6 places in the tracked files, their names and the commits not yet pushed hold")
    # The list stays out of a terminal and a pipeline's log: a finding names the list's line, not the word.
    assert "northwind" not in said.lower().replace("northwind traders.txt (its name)", "")
    status, said = check(repo, capsys, "--show")
    assert status == 1 and f"docs/guide.md:2: line 3 of the list ({WORD})" in said


def test_what_git_does_not_track_is_not_compared(repo, capsys):
    (repo / "kept-out").mkdir()
    (repo / "kept-out" / "plugin.py").write_text(f"ADDRESS = 'https://gateway.{WORD}'\n")
    (repo / "draft.md").write_text(f"{WORD}, not added yet\n")
    published(repo)
    status, said = check(repo, capsys)
    # Neither an ignored file, nor the list itself, nor a file nobody has added: a commit of it would be compared.
    assert status == 0 and said.startswith("None of the 1 private words is in the tracked files")


def test_a_commit_not_yet_pushed_is_compared_whole_and_a_pushed_one_is_not(repo, capsys):
    published(repo)
    (repo / "settings.py").write_text(f"OWNER = '{WORD}'\nPORT = 8080\n")
    added = commit(repo, "Add settings")
    (repo / "settings.py").write_text("OWNER = ''\nPORT = 8080\n")
    removed = commit(repo, "Take the name out of the settings")
    named = commit(repo, f"Thank {WORD.lower()} for the report", "--allow-empty")
    (repo / "CHANGES.md").write_text("Nothing private.\n")
    signed = commit(repo, "Add the changes", email="someone@northwind-traders.example")
    status, said = check(repo, capsys, words=(WORD, "re:northwind[-. ]traders\\.example"))
    assert status == 1
    # The files are clean now, and a push would still send the commit that held the word.
    assert said.splitlines()[:-1] == [
        f"commit {added[:10]}, settings.py:1: line 3 of the list",
        f"commit {named[:10]}, its message: line 3 of the list",
        f"commit {signed[:10]}, who wrote or committed it: line 4 of the list"]
    assert removed[:10] not in said and "written again before it is pushed" in said
    # What is pushed already is not this check's to find: it is published.
    git(repo, "push", "--quiet", "origin", "main")
    assert check(repo, capsys)[0] == 0
    # With no remote at all, nothing has been pushed, so every commit is compared.
    git(repo, "remote", "remove", "origin")
    status, said = check(repo, capsys)
    assert status == 1 and f"commit {added[:10]}, settings.py:1" in said


def test_a_file_renamed_or_added_under_a_private_name_is_found_in_its_commit(repo, capsys):
    published(repo)
    (repo / "northwind-traders").mkdir()
    (repo / "northwind-traders" / "theme.css").write_text("body { margin: 0 }\n")
    added = commit(repo, "Add a theme")
    git(repo, "mv", "northwind-traders", "theme")
    commit(repo, "Name the theme for what it is")
    status, said = check(repo, capsys, words=("northwind-traders",))
    assert status == 1
    assert said.splitlines()[:-1] == [f"commit {added[:10]}, the name of northwind-traders/theme.css: line 3 of the list"]


def test_the_hook_compares_what_a_push_would_send_and_stops_it(repo, capsys):
    remote = published(repo)
    before = git(repo, "rev-parse", "HEAD")
    (repo / "notes.md").write_text(f"Call {WORD} on Monday.\n")
    held = commit(repo, "Add notes")
    zero = "0" * 40
    # What git writes to a pre-push hook: one line for each branch or tag, and zeros where one is deleted.
    lines = [f"refs/heads/main {held} refs/heads/main {before}\n", f"(delete) {zero} refs/heads/old {before}\n"]
    status, said = check(repo, capsys, "--pushing", "origin", stdin=lines)
    assert status == 1 and said.splitlines()[0] == f"commit {held[:10]}, notes.md:1: line 3 of the list"
    assert "what this push would send" in said
    assert check(repo, capsys, "--pushing", "origin", stdin=[lines[1]])[0] == 0

    if os.name == "nt":
        return  # git for Windows runs hooks with its own shell, which this does not try
    # The hook itself, as a checkout turns it on, with the script where the hook looks for it.
    for name in ("tools/private_words.py", "tools/hooks/pre-push"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, repo / name)
    git(repo, "config", "core.hooksPath", "tools/hooks")
    refused = subprocess.run(["git", "push", "origin", "main"], cwd=repo, capture_output=True, text=True)
    assert refused.returncode != 0 and f"commit {held[:10]}, notes.md:1: line 3 of the list" in refused.stderr
    assert git(remote, "rev-parse", "main") == before  # nothing was sent
    # Written again without the word, the same push goes through.
    (repo / "notes.md").write_text("Call them on Monday.\n")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--amend", "--message", "Add notes")
    sent = subprocess.run(["git", "push", "origin", "main"], cwd=repo, capture_output=True, text=True)
    assert sent.returncode == 0, sent.stderr
    assert git(remote, "rev-parse", "main") == git(repo, "rev-parse", "HEAD")


def test_a_list_that_would_match_everything_or_nothing_is_refused_by_its_line(repo, capsys):
    for words, reason in ((("ok",), "line 3 of the list is shorter than 3 characters"),
                          (("re:(unclosed",), "line 3 of the list is not a regular expression"),
                          (("fine enough", "re:x*"), "line 4 of the list matches nothing at all")):
        status, said = check(repo, capsys, words=words)
        assert status == 2 and reason in said, said
    (repo / ".private-words").unlink()
    capsys.readouterr()
    assert guard.main([], root=repo, env={"IHUB_PRIVATE_WORDS": str(repo / "no-such-list")}) == 2
    assert "names a file that is not there" in capsys.readouterr().err


def test_the_list_a_setting_names_is_used_before_the_one_in_the_checkout(repo, capsys, tmp_path):
    (repo / "notes.md").write_text("Ask Contoso about it.\n")
    commit(repo, "Add notes")
    published(repo)
    (repo / ".private-words").write_text(f"{WORD}\n")
    elsewhere = tmp_path / "words.txt"
    elsewhere.write_text("contoso\n")
    capsys.readouterr()
    assert guard.main([], root=repo, env={}) == 0
    assert guard.main([], root=repo, env={"IHUB_PRIVATE_WORDS": str(elsewhere)}) == 1
    assert "notes.md:1: line 1 of the list" in capsys.readouterr().err


def test_git_ignores_the_list_and_no_build_is_sent_it():
    if subprocess.run(["git", "rev-parse", "--git-dir"], cwd=ROOT, capture_output=True).returncode != 0:
        pytest.skip("not a git checkout")
    assert subprocess.run(["git", "check-ignore", "-q", guard.LIST], cwd=ROOT).returncode == 0
    assert load_tool("container_check").private_paths([guard.LIST, "tools/private_words.py"]) == [guard.LIST]
    # The hook is a file git runs, so it has to be one git may run.
    assert git(ROOT, "ls-files", "--stage", "tools/hooks/pre-push").startswith("100755 ")
