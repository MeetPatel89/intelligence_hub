"""Patterns that say which files an instruction applies to, matched against repository paths.

`**` as a whole folder stands for any number of folders, none among them, so `**/*.sql` matches a file at the
root. `*` and `?` stay inside one name, `[...]` is a set of characters, and `{a,b}` is a choice. A pattern is
read from the folder its file belongs to: `*.py` matches there and not below.

Matching takes a time bounded by the lengths of the pattern and the path, whatever either holds: names and
folders are compared by tables, never by a regular expression made from somebody's text.
"""
from __future__ import annotations

from functools import lru_cache

PATTERNS, PATTERN_CHARS, CHOICES = 50, 400, 64


class Unsupported(ValueError):
    """A pattern whose meaning is not defined here."""


def split(text: str) -> list[str]:
    """The patterns of a comma-separated list. A comma inside `{}` belongs to its pattern."""
    out, depth, start = [], 0, 0
    for at, char in enumerate(text):
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif char == "," and not depth:
            out.append(text[start:at])
            start = at + 1
    out.append(text[start:])
    return [part.strip() for part in out if part.strip()]


@lru_cache(maxsize=1024)
def parse(pattern: str) -> tuple[tuple[str, ...], ...]:
    """The pattern as its choices, each a series of names, or `Unsupported` with the reason."""
    if len(pattern) > PATTERN_CHARS:
        raise Unsupported(f"it is longer than {PATTERN_CHARS} characters")
    if pattern.startswith("!"):
        raise Unsupported("a pattern that leaves files out is not defined for instructions")
    if "\\" in pattern:
        raise Unsupported("folders are separated by /")
    choices = []
    for choice in _choices(pattern):
        names = [name for name in choice.removeprefix("/").split("/") if name not in ("", ".")]
        if ".." in names:
            raise Unsupported("it points outside its folder")
        if not names:
            raise Unsupported("it names nothing")
        if choice.endswith("/"):
            names.append("**")
        choices.append(tuple(names))
    return tuple(choices)


def _choices(pattern: str) -> list[str]:
    """The pattern with each `{a,b}` written out."""
    waiting, out = [pattern], []
    while waiting:
        if len(waiting) + len(out) > CHOICES:
            raise Unsupported(f"it stands for more than {CHOICES} patterns")
        one = waiting.pop(0)
        start = one.find("{")
        if start < 0:
            if "}" in one:
                raise Unsupported("a { or } has no partner")
            out.append(one)
            continue
        depth, cuts = 0, [start]
        for at in range(start, len(one)):
            if one[at] == "{":
                depth += 1
            elif one[at] == "}":
                depth -= 1
                if not depth:
                    cuts.append(at)
                    break
            elif one[at] == "," and depth == 1:
                cuts.append(at)
        else:
            raise Unsupported("a { or } has no partner")
        waiting += [one[:start] + one[a + 1:b] + one[cuts[-1] + 1:] for a, b in zip(cuts, cuts[1:])]
    return out


def matches(pattern: str, path: str) -> bool:
    """Whether the pattern matches the path, both from the same folder."""
    names = tuple(path.split("/"))
    return any(_folders(choice, names) for choice in parse(pattern))


def every_file(pattern: str) -> bool:
    """Whether the pattern matches every file there can be, like `**` and `**/*`."""
    return all(set(choice[:-1]) <= {"**"} and (choice[-1] == "**" or choice[-1] == "*" and len(choice) > 1)
               for choice in parse(pattern))


def _folders(wanted: tuple[str, ...], names: tuple[str, ...]) -> bool:
    # `reach[n]`: whether the pattern so far matches the first n names.
    reach = [True] + [False] * len(names)
    for at, one in enumerate(wanted):
        if one == "**":
            first = next((n for n, ok in enumerate(reach) if ok), None)
            if first is None:
                return False
            # As the last part it stands for what is inside a folder, so for one name or more.
            first += at == len(wanted) - 1
            reach = [n >= first for n in range(len(names) + 1)]
        else:
            reach = [False] + [reach[n] and _name(one, name) for n, name in enumerate(names)]
    return reach[-1]


def _name(wanted: str, name: str) -> bool:
    """One name against one part of a pattern: the last `*` seen is the only one ever tried again."""
    at = n = 0
    star, resume = -1, 0
    while n < len(name):
        if at < len(wanted) and wanted[at] == "*":
            star, resume = at, n
            at += 1
            continue
        step = _one(wanted, at, name[n]) if at < len(wanted) else 0
        if step:
            at, n = at + step, n + 1
        elif star >= 0:
            resume += 1
            at, n = star + 1, resume
        else:
            return False
    return all(char == "*" for char in wanted[at:])


def _one(wanted: str, at: int, char: str) -> int:
    """How much of the pattern at `at` matches this one character: 0 when it does not."""
    if wanted[at] == "?":
        return 1
    if wanted[at] == "[":
        end = wanted.find("]", at + 2)
        if end > 0:
            chosen, inside = wanted[at + 1:end], False
            negated = chosen[0] in "!^" and len(chosen) > 1
            chosen = chosen[negated:]
            spot = 0
            while spot < len(chosen):
                if spot + 2 < len(chosen) and chosen[spot + 1] == "-":
                    inside |= chosen[spot] <= char <= chosen[spot + 2]
                    spot += 3
                else:
                    inside |= chosen[spot] == char
                    spot += 1
            return end - at + 1 if inside != negated else 0
    return int(wanted[at] == char)
