"""Strict readers for files somebody else wrote.

They accept plain data and nothing else: no tag, anchor or alias of YAML, no key twice, and nothing nested or
long beyond a limit. A message says what is wrong and on which line, and never repeats the text, which may hold
a credential.
"""
from __future__ import annotations

import json
import re

import yaml

FRONT_MATTER_CHARS = 64_000
JSON_CHARS = 500_000
DEPTH = 20
NODES = 5_000
_FENCE = re.compile(r"---[ \t]*")


class Malformed(ValueError):
    """The text cannot be read as what it should be."""


def text_of(data: bytes) -> str:
    """A file's bytes as text with plain line ends, or `Malformed` for a file that is not UTF-8 text."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Malformed("is not UTF-8 text") from None
    if "\0" in text:
        raise Malformed("is not a text file")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def front_matter(text: str) -> tuple[dict | None, str]:
    """A Markdown file's front matter and what follows it. None, with the whole text, for a file without any."""
    head, newline, rest = text.partition("\n")
    if not _FENCE.fullmatch(head) or not newline:
        return None, text
    lines = rest.split("\n")
    end = next((n for n, line in enumerate(lines) if _FENCE.fullmatch(line)), None)
    if end is None:
        raise Malformed("has front matter that is never closed with ---")
    value = load_yaml("\n".join(lines[:end]), first_line=2)
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise Malformed("has front matter that is not a list of named values")
    return value, "\n".join(lines[end + 1:])


class _Loader(yaml.SafeLoader):
    """Composes plain nodes. YAML 1.2's own words are the only ones read as anything but text: `on`, `no` and a
    date stay what was written."""
    yaml_implicit_resolvers: dict = {}

    def __init__(self, text: str):
        super().__init__(text)
        self.nodes, self.depth = 0, 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        self.nodes += 1
        if self.nodes > NODES or self.depth >= DEPTH:
            raise _Refused("holds too much", event)
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise _Refused("uses an anchor or an alias", event)
        if getattr(event, "tag", None) is not None:
            raise _Refused("uses a tag", event)
        self.depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1


class _Refused(Exception):
    def __init__(self, what: str, at):
        super().__init__(what)
        self.what, self.at = what, at.start_mark.index


for _tag, _pattern, _first in (
        ("bool", r"true|True|TRUE|false|False|FALSE", "tTfF"), ("null", r"~|null|Null|NULL|", ["~", "n", "N", ""]),
        ("int", r"[-+]?[0-9]+", "-+0123456789"),
        ("float", r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?", "-+.0123456789")):
    _Loader.add_implicit_resolver(f"tag:yaml.org,2002:{_tag}", re.compile(rf"^(?:{_pattern})$"), list(_first))


def load_yaml(text: str, first_line: int = 1):
    """One YAML document of plain data. `first_line` is the line of the file the text starts on."""
    if len(text) > FRONT_MATTER_CHARS:
        raise Malformed(f"has front matter of more than {FRONT_MATTER_CHARS:,} characters")

    def line(at: int) -> str:
        # Counted here: YAML's own count takes for line ends what no editor does.
        return f", on line {text.count(chr(10), 0, at) + first_line}"

    loader = None
    try:
        loader = _Loader(text)
        node = loader.get_single_node()
        return None if node is None else _value(node)
    except _Refused as refused:
        raise Malformed(f"has front matter that {refused.what}{line(refused.at)}") from None
    except yaml.reader.ReaderError as error:
        raise Malformed(f"has front matter with a character that is not text{line(error.position)}") from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        # `applyTo: **/*.sql` is the usual mistake: YAML gives a leading * a meaning of its own.
        hint = ". A value that starts with * needs quotes" if mark is not None and _starred(text, mark.index) else ""
        raise Malformed(f"has front matter that is not valid YAML{line(mark.index) if mark is not None else ''}{hint}") from None
    except (ValueError, OverflowError):  # an escape for a character that does not exist, which YAML's reader lets through
        raise Malformed("has front matter that is not valid YAML") from None
    finally:
        if loader is not None:
            loader.dispose()


def _starred(text: str, at: int) -> bool:
    """Whether the value on the line of this place starts with * or &."""
    name, colon, value = text[text.rfind("\n", 0, at) + 1:].partition("\n")[0].partition(":")
    return (value if colon else name).lstrip(" \t-[").startswith(("*", "&"))


def _value(node):
    if isinstance(node, yaml.SequenceNode):
        return [_value(item) for item in node.value]
    if isinstance(node, yaml.MappingNode):
        out = {}
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise _Refused("has a name that is not text", key)
            if (name := _text(key)) in out:
                raise _Refused("gives a name twice", key)
            out[name] = _value(value)
        return out
    kind = node.tag.rpartition(":")[2]
    if kind == "bool":
        return node.value.casefold() == "true"
    if kind == "null":
        return None
    if kind == "int":
        return int(node.value) if len(node.value) <= 20 else node.value
    if kind == "float":
        return float(node.value)
    return _text(node)


def _text(node) -> str:
    """What a scalar says. An escape can write what a file may not hold itself. The two halves that JSON writes some
    characters in are joined. Half a character and a control character are no text, and could not be stored."""
    text = node.value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
    if yaml.reader.Reader.NON_PRINTABLE.search(text):
        raise _Refused("holds a character that is not text", node)
    return text


def _once(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise Malformed("gives a name twice")
    return out


def _no_constant(_):
    raise Malformed("is not valid JSON")


def load_json(text: str, *, comments: bool = False):
    """A JSON document. With `comments`, one an editor lets people annotate and end lists with a comma."""
    if len(text) > JSON_CHARS:
        raise Malformed(f"is longer than {JSON_CHARS:,} characters")
    if comments:
        text = _without_comments(text)
    try:
        return json.loads(text, object_pairs_hook=_once, parse_constant=_no_constant)
    except Malformed:
        raise
    except json.JSONDecodeError as error:
        raise Malformed(f"is not valid JSON, on line {error.lineno}") from None
    except (RecursionError, ValueError):  # nested too deep, or a number of more digits than Python reads
        raise Malformed("holds too much") from None


def _without_comments(text: str) -> str:
    """The text without comments and without a comma before a closing bracket, its lines where they were. One
    pass over the text: a string is copied whole, so what looks like a comment inside it stays."""
    out: list[str] = []
    last = -1  # where in `out` the last thing is that is neither space nor comment
    at, end = 0, len(text)
    while at < end:
        char = text[at]
        if char == '"':
            stop = at + 1
            while stop < end and text[stop] not in '"\n':
                stop += 2 if text[stop] == "\\" else 1
            out.append(text[at:stop + 1])
            last, at = len(out) - 1, stop + 1
        elif text.startswith("//", at):
            stop = text.find("\n", at)
            at = end if stop < 0 else stop
        elif text.startswith("/*", at):
            stop = text.find("*/", at + 2)
            if stop < 0:
                raise Malformed("is not valid JSON")
            out.append("\n" * text.count("\n", at, stop))
            at = stop + 2
        else:
            if char in "]}" and last >= 0 and out[last] == ",":
                out[last] = ""
            out.append(char)
            if not char.isspace():
                last = len(out) - 1
            at += 1
    return "".join(out)
