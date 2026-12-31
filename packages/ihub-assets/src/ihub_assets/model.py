"""What a repository keeps for a coding assistant, in one envelope and a typed detail for each kind.

An `Asset` is named by its kind, its path in the repository and, where a file declares several things, its
`item`. The name people see is never a key. `digest` changes when anything the asset is made of changes: the
file, or for a skill any file of its package.

An asset keeps text that a run may use (`body`) and facts about the rest. What configures something, such as
the command, the address or the environment of an MCP server, is read to tell its kind and then dropped: no
asset, problem or error of this package repeats it.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Literal

type Kind = Literal["agent", "instruction", "skill", "mcp_server", "prompt", "file"]
KINDS: tuple[Kind, ...] = ("agent", "instruction", "skill", "mcp_server", "prompt", "file")

# How usable an asset is, best first. `listed` is shown and takes no part in a run by its kind, `incompatible`
# is well formed and meant for another client or use, `invalid` cannot be read as what it is.
type State = Literal["ready", "listed", "incompatible", "invalid"]
STATES: tuple[State, ...] = ("ready", "listed", "incompatible", "invalid")
type Weight = Literal["note", "incompatible", "invalid"]


@dataclass(frozen=True)
class Problem:
    """Something about a file that whoever maintains it should know. A `note` leaves the asset usable."""
    code: str
    message: str
    weight: Weight = "note"


@dataclass(frozen=True)
class ToolRequest:
    """The tools an agent asks for, as its file says it. `omitted` and `all` ask for whatever there is, `list`
    for the `selectors`, `none` for nothing. Asking grants nothing."""
    mode: Literal["omitted", "all", "list", "none"] = "omitted"
    selectors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Include:
    """A file another file brings in: where the text names it, and whether it was read."""
    written: str
    path: str | None = None
    problem: str | None = None


@dataclass(frozen=True)
class Resource:
    """One file of a skill's package. `used` is a text the skill points at, kept as an asset of kind `file`."""
    path: str
    size: int
    digest: str
    used: bool = False
    reason: str = ""


@dataclass(frozen=True)
class Agent:
    id: str = ""
    tools: ToolRequest = ToolRequest()
    target: str | None = None
    model: str | None = None
    selectable: bool = True
    servers: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


@dataclass(frozen=True)
class Instruction:
    """`directory` is where it applies from. With `patterns` it applies only to files they match."""
    form: Literal["general", "matching"] = "general"
    directory: str = ""
    patterns: tuple[str, ...] = ()
    excluded_agents: tuple[str, ...] = ()
    includes: tuple[Include, ...] = ()


@dataclass(frozen=True)
class Skill:
    directory: str = ""
    allowed_tools: tuple[str, ...] = ()
    resources: tuple[Resource, ...] = ()
    unsupported: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


@dataclass(frozen=True)
class Server:
    """A declared MCP server: its transport and the format it was written in, and nothing of how to reach it."""
    transport: Literal["stdio", "http", "sse", "unknown"] = "unknown"
    format: Literal["cli", "agent", "editor"] = "cli"
    directory: str = ""
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class Prompt:
    unsupported: tuple[str, ...] = ()


@dataclass(frozen=True)
class File:
    """A text that another asset brought in, and what it brings in itself."""
    includes: tuple[Include, ...] = ()


type Detail = Agent | Instruction | Skill | Server | Prompt | File
DETAILS: dict[str, type] = {"agent": Agent, "instruction": Instruction, "skill": Skill, "mcp_server": Server,
                            "prompt": Prompt, "file": File}
_NESTED = {"tools": ToolRequest, "includes": Include, "resources": Resource}


@dataclass(frozen=True)
class Asset:
    kind: Kind
    path: str
    name: str
    digest: str
    detail: Detail
    item: str = ""
    description: str = ""
    body: str = field(default="", repr=False)
    problems: tuple[Problem, ...] = ()

    @property
    def key(self) -> tuple[str, str, str]:
        return self.kind, self.path, self.item

    @property
    def state(self) -> State:
        weights = {problem.weight for problem in self.problems}
        if "invalid" in weights:
            return "invalid"
        if "incompatible" in weights:
            return "incompatible"
        return "listed" if self.kind in ("mcp_server", "prompt") else "ready"

    @property
    def reason(self) -> str | None:
        """Why one that is incompatible or invalid cannot be used."""
        state = self.state
        return next((problem.message for problem in self.problems if problem.weight == state), None)


def detail_to_json(detail: Detail) -> dict:
    return asdict(detail)


def detail_from_json(kind: str, data: Mapping) -> Detail:
    """The detail `detail_to_json` wrote. A part this version does not know is left out."""
    made = DETAILS[kind]
    values = {}
    for name, value in data.items():
        if name not in made.__dataclass_fields__:
            continue
        nested = _NESTED.get(name)
        if nested is not None and isinstance(value, Mapping):
            value = nested(**{k: tuple(v) if isinstance(v, list) else v for k, v in value.items()})
        elif isinstance(value, list):
            value = tuple(nested(**item) if nested is not None and isinstance(item, Mapping) else item for item in value)
        values[name] = value
    return made(**values)
