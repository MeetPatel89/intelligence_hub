"""Patterns that say which files an instruction applies to, matched against repository paths.

`**` as a whole folder stands for any number of folders, none among them, so `**/*.sql` matches a file at the
root. `*` and `?` stay inside one name, `[...]` is a set of characters, and `{a,b}` is a choice. A pattern is
read from the folder its file belongs to: `*.py` matches there and not below.

Reading a pattern and comparing it take a time bounded by its length and the path's, whatever either holds: a name
is compared in one step a character, and never by a regular expression made from somebody's text.
"""
from __future__ import annotations

# `CHOICES` is how many patterns one stands for once each `{a,b}` in it is written out.
PATTERNS, PATTERN_CHARS, CHOICES = 50, 400, 100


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


class Pattern:
    """A pattern, read once to be compared with any number of paths. `Unsupported` says why one cannot be read."""

    def __init__(self, text: str):
        if len(text) > PATTERN_CHARS:
            raise Unsupported(f"it is longer than {PATTERN_CHARS} characters")
        if text.startswith("!"):
            raise Unsupported("a pattern that leaves files out is not defined for instructions")
        if "\\" in text:
            raise Unsupported("folders are separated by /")
        choices = [_folders_of(choice) for choice in _choices(text)]
        self.choices = len(choices)
        # Whether it matches every file there can be, like `**` and `**/*`.
        self.every_file = all(set(names[:-1]) <= {"**"} and (names[-1] == "**" or names[-1] == "*" and len(names) > 1)
                              for names in choices)
        self._choices = [[None if name == "**" else _Name(name) for name in names] for names in choices]

    def matches(self, path: str) -> bool:
        """Whether it matches the path, both from the same folder."""
        names = path.split("/")
        return any(_reaches(wanted, names) for wanted in self._choices)


def _folders_of(choice: str) -> list[str]:
    names = [name for name in choice.removeprefix("/").split("/") if name not in ("", ".")]
    if ".." in names:
        raise Unsupported("it points outside its folder")
    if not names:
        raise Unsupported("it names nothing")
    return names + ["**"] if choice.endswith("/") else names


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


def _reaches(wanted: list[_Name | None], names: list[str]) -> bool:
    """Whether a series of names, None standing for any folders, matches the names of a path."""
    # `reach[n]`: whether the pattern so far matches the first n names.
    reach = [True] + [False] * len(names)
    for at, one in enumerate(wanted):
        if one is None:
            first = next((n for n, ok in enumerate(reach) if ok), None)
            if first is None:
                return False
            # As the last part it stands for what is inside a folder, so for one name or more.
            first += at == len(wanted) - 1
            reach = [n >= first for n in range(len(names) + 1)]
        elif at == len(wanted) - 1:
            return reach[-2] and one.matches(names[-1])  # what comes last can only be the file
        else:
            reach = [False] + [reach[n] and one.matches(name) for n, name in enumerate(names)]
    return reach[-1]


class _Name:
    """One name of a pattern, whose places are the bits of a number. Bit n is set while the part of a name that was
    read matches the first n places, so every way to match is followed at once."""

    def __init__(self, text: str):
        self._stars = self._any = 0
        self._chars: dict[str, int] = {}
        self._ranges: list[tuple[str, str, int]] = []
        self._negated: list[tuple[set[str], list[tuple[str, str]], int]] = []
        self._known: dict[str, int] = {}
        at, bit = 0, 1
        while at < len(text):
            char, start = text[at], at
            at += 1
            if char == "*" and start and text[start - 1] == "*":
                continue  # a second star says nothing more
            if char == "*":
                self._stars |= bit
            elif char == "?":
                self._any |= bit
            elif char == "[" and (end := text.find("]", start + 2)) > 0:
                self._set(text[start + 1:end], bit)
                at = end + 1
            else:
                self._chars[char] = self._chars.get(char, 0) | bit
            bit <<= 1
        self._end = bit

    def _set(self, chosen: str, bit: int) -> None:
        negated = chosen[0] in "!^" and len(chosen) > 1
        chars, ranges, at = set(), [], int(negated)
        while at < len(chosen):
            if at + 2 < len(chosen) and chosen[at + 1] == "-":
                ranges.append((chosen[at], chosen[at + 2]))
                at += 3
            else:
                chars.add(chosen[at])
                at += 1
        if negated:
            self._negated.append((chars, ranges, bit))
            return
        self._ranges += [(low, high, bit) for low, high in ranges]
        for char in chars:
            self._chars[char] = self._chars.get(char, 0) | bit

    def _fits(self, char: str) -> int:
        """The places this character can stand at."""
        if char not in self._known:
            bits = self._any | self._chars.get(char, 0)
            for low, high, bit in self._ranges:
                if low <= char <= high:
                    bits |= bit
            for chars, ranges, bit in self._negated:
                if char not in chars and not any(low <= char <= high for low, high in ranges):
                    bits |= bit
            self._known[char] = bits
        return self._known[char]

    def _past_stars(self, state: int) -> int:
        """The places reached, with those behind a star, which also stands for nothing."""
        return state | (state & self._stars) << 1

    def matches(self, name: str) -> bool:
        state = self._past_stars(1)
        for char in name:
            state = self._past_stars((state & self._fits(char)) << 1 | state & self._stars)
            if not state:
                return False
        return bool(state & self._end)
