"""Compare what this repository shows with a list of words that must never be in it.

    uv run tools/check.py private              the stage: tracked files, their names, commits not yet pushed
    python tools/private_words.py              the same, with no environment to prepare
    python tools/private_words.py --pushing origin
                                               what a push would send (tools/hooks/pre-push runs this)

The repository is public. A checkout may also hold what is not: the name of whoever runs the app, an
address inside their network, a person. Those words are kept in a list outside the repository, one to a
line, and this script fails when a tracked file, the name of one, or a commit that has not been pushed
yet holds any of them. The list is the file IHUB_PRIVATE_WORDS names, or .private-words at the repository
root, which git ignores. On a machine with no list there is nothing to compare with: the script says so
and passes, which is all a public pipeline ever sees.

A line of the list is matched anywhere in a text, whatever its case. A line that starts with "re:" is a
regular expression instead. Empty lines and lines that start with "#" are skipped. A finding names the
place and the number of the line of the list, never the word, so the list stays out of terminals and
pipeline logs: --show prints the words too.

A commit is compared whole: its message, who wrote and committed it, and every file it added or changed,
by content and by name. So a word that one commit added and a later one removed is still found, because
a push sends both.
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
LIST = ".private-words"
SHORTEST = 3      # a shorter word is in every file
SHOWN = 60        # findings printed before the rest are only counted
ZERO = set("0")


class Entry:
    """One line of the list: where it is, and how it is looked for."""

    def __init__(self, number, text):
        self.number, self.text = number, text
        if text.startswith("re:"):
            try:
                self.pattern = re.compile(text[3:].strip(), re.IGNORECASE)
            except re.error as error:
                raise ValueError(f"line {number} of the list is not a regular expression: {error}") from None
            if self.pattern.search(""):
                raise ValueError(f"line {number} of the list matches nothing at all, so it is in every file")
            self.word = None
        else:
            if len(text) < SHORTEST:
                raise ValueError(f"line {number} of the list is shorter than {SHORTEST} characters, so it is in "
                                 "every file. Write a longer word, or a regular expression after re:")
            self.pattern, self.word = None, text.casefold()

    def places(self, text, folded):
        """Where this entry begins in a text (`folded` is the same text, case folded)."""
        if self.pattern is not None:
            return [match.start() for match in self.pattern.finditer(text)]
        found, at = [], folded.find(self.word)
        while at != -1:
            found.append(at)
            at = folded.find(self.word, at + 1)
        return found


def listed(root=ROOT, env=None):
    """The list of this machine, or None where there is none."""
    named = (os.environ if env is None else env).get("IHUB_PRIVATE_WORDS", "").strip()
    if named:
        path = Path(named).expanduser()
        if not path.is_file():
            raise ValueError("IHUB_PRIVATE_WORDS names a file that is not there")
        return path
    path = Path(root) / LIST
    return path if path.is_file() else None


def entries(path):
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    return [Entry(number, line.strip()) for number, line in enumerate(lines, 1)
            if line.strip() and not line.lstrip().startswith("#")]


def text_of(data):
    """A file's bytes as text. What is not text still holds its words as text."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8", errors="replace")


def compare(text, words, place, lines=True):
    """Every (place, number of the list's line) where a text holds an entry, one for each line of the text."""
    folded = text.casefold()
    # Folding changes the length of a few letters and of no line break, so lines are counted in each text's own.
    for entry in words:
        seen = set()
        for at in entry.places(text, folded):
            line = (text if entry.pattern is not None else folded).count("\n", 0, at) + 1
            if line not in seen:
                seen.add(line)
                yield (f"{place}:{line}" if lines else place), entry.number


def git(root, *arguments, data=None):
    done = subprocess.run(["git", "-c", "core.quotepath=off", *arguments], cwd=root, input=data, capture_output=True)
    if done.returncode != 0:
        raise RuntimeError(f"git {arguments[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def tracked(root, words):
    """What the files git tracks hold, as they are in this checkout, and what they are called."""
    for name in git(root, "ls-files", "-z").decode(errors="replace").split("\0"):
        if not name:
            continue
        yield from compare(name, words, f"{name} (its name)", lines=False)
        path = Path(root) / name
        if path.is_symlink():
            yield from compare(os.readlink(path), words, f"{name} (where it links to)", lines=False)
        elif path.is_file():
            yield from compare(text_of(path.read_bytes()), words, name)


def contents(root, blobs):
    """The bytes of each of these files of the repository's history, read in one go."""
    if not blobs:
        return
    stream, at = git(root, "cat-file", "--batch", data="".join(f"{blob}\n" for blob in blobs).encode()), 0
    for blob in blobs:
        end = stream.index(b"\n", at)
        size = int(stream[at:end].split()[2])
        yield stream[end + 1:end + 1 + size]
        at = end + size + 2


def unpushed(root, words, *revisions):
    """What the commits a push would send hold: `revisions` are arguments of git rev-list."""
    commits = git(root, "rev-list", "--reverse", *revisions).decode().split()
    compared = set()
    for commit in commits:
        short = commit[:10]
        said = text_of(git(root, "show", "--no-patch", "--format=%an <%ae>%n%cn <%ce>%n%B", commit))
        people, _, message = said.partition("\n")
        committer, _, message = message.partition("\n")
        yield from compare(people + "\n" + committer, words, f"commit {short}, who wrote or committed it", lines=False)
        yield from compare(message, words, f"commit {short}, its message", lines=False)
        raw = git(root, "diff-tree", "--root", "-r", "-m", "--no-commit-id", "--raw", "--no-abbrev", "--no-renames",
                  "-z", commit).decode(errors="replace").split("\0")
        files = []
        for header, name in zip(raw[::2], raw[1::2]):
            mode, blob = header.split()[1], header.split()[3]
            if set(blob) == ZERO or (blob, name) in compared:  # deleted, or the same file in an earlier commit
                continue
            compared.add((blob, name))
            yield from compare(name, words, f"commit {short}, the name of {name}", lines=False)
            if mode != "160000":  # another repository's commit holds no text of this one
                files.append((blob, name))
        for (_, name), data in zip(files, contents(root, [blob for blob, _ in files])):
            yield from compare(text_of(data), words, f"commit {short}, {name}")


def pushed(root, remote, stream):
    """The arguments of git rev-list for each branch or tag a push names (what git writes to a pre-push hook)."""
    for line in stream:
        fields = line.split()
        if len(fields) == 4 and set(fields[1]) != ZERO:  # a branch that is deleted sends nothing
            yield fields[1], "--not", f"--remotes={remote}"


def main(argv=None, root=ROOT, env=None, stdin=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pushing", metavar="REMOTE",
                        help="Compare what a push to this remote would send: the lines git gives a pre-push hook are read")
    parser.add_argument("--words", metavar="FILE", help="The list to compare with, for this run")
    parser.add_argument("--show", action="store_true", help="Print the word beside each finding")
    args = parser.parse_args(argv)
    try:
        path = Path(args.words) if args.words else listed(root, env)
        if path is None:
            print(f"No list of private words on this machine (IHUB_PRIVATE_WORDS, or {LIST}): nothing to compare with.")
            return 0
        words = entries(path)
    except (OSError, ValueError) as error:
        print(f"The list of private words cannot be used: {error}", file=sys.stderr)
        return 2
    if not words:
        print("The list of private words is empty: nothing to compare with.")
        return 0
    if subprocess.run(["git", "rev-parse", "--git-dir"], cwd=root, capture_output=True).returncode != 0:
        print("Not a git checkout, so there are no tracked files or commits to compare: nothing was checked.")
        return 0
    if args.pushing:
        found = [finding for revisions in pushed(root, args.pushing, sys.stdin if stdin is None else stdin)
                 for finding in unpushed(root, words, *revisions)]
        compared = "what this push would send"
    else:
        found = [*tracked(root, words), *unpushed(root, words, "HEAD", "--not", "--remotes")]
        compared = "the tracked files, their names and the commits not yet pushed"
    found = list(dict.fromkeys(found))
    if not found:
        print(f"None of the {len(words)} private words is in {compared}.")
        return 0
    text = {entry.number: entry.text for entry in words}
    for place, number in found[:SHOWN]:
        print(f"{place}: line {number} of the list" + (f" ({text[number]})" if args.show else ""), file=sys.stderr)
    if len(found) > SHOWN:
        print(f"... and {len(found) - SHOWN} more", file=sys.stderr)
    print(f"{len(found)} places in {compared} hold a private word. A commit that holds one has to be written "
          "again before it is pushed: taking the word out in a later commit still sends it.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
