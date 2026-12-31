"""Which reads of the catalog an agent is given.

An agent's file names tools of servers, and this app contacts none of them. The deployment says which read of the
catalog a name stands for (`bindings`). A run gets a read when the agent asks for a name and the deployment binds
that name, and in no other way: a tool of Copilot itself, such as reading files or running commands, is never given,
and neither a server the repository declares nor the `allowed-tools` of a skill adds one.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ihub_assets import ToolRequest, copilot


@dataclass(frozen=True)
class Read:
    """One thing a run may be given to read: the tool the model calls, and what it does in a person's words."""
    tool: str
    label: str


READS = {"definition": Read("read_definition", "Read one published definition"),
         "lineage": Read("read_lineage", "See what a published definition rests on and what uses it")}

# Why a tool of Copilot itself is not given, by its usual name.
_OWN = {"execute": "It runs commands. This app runs none.",
        "read": "It reads files. A run reads definitions of the catalog.",
        "edit": "It changes files. A run changes nothing.",
        "search": "It searches files. A run reads definitions of the catalog.",
        "agent": "It starts another agent. A run has one.",
        "web": "It reads web pages. A run reads definitions of the catalog.",
        "todo": "It keeps a list of tasks. A run has none."}


@dataclass(frozen=True)
class Allowed:
    """A read the agent is given, and the names it asks for that stand for it."""
    read: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class Denied:
    """A tool that is asked for and not given, and why. The selector `*` is every tool that is not named."""
    selector: str
    reason: str


def grants(request: ToolRequest, bindings: Mapping[str, str]) -> tuple[list[Allowed], list[Denied]]:
    """What an agent that makes this request is given and what it is not. `bindings` has a name of `READS` for each
    tool name."""
    asked = copilot.asked_for(request)
    allowed = []
    for read in READS:
        names = tuple(sorted(name for name, bound in bindings.items() if bound == read and any(copilot.covers(one, name) for one in asked)))
        if names:
            allowed.append(Allowed(read, names))
    denied = [Denied(one.selector, reason) for one in asked if (reason := _refused(one, bindings))]
    return allowed, denied


def _refused(asked: copilot.Asked, bindings: Mapping[str, str]) -> str:
    if asked.kind == "every":
        return "The agent asks for every tool. A run gets the reads of the catalog that this deployment binds, and no other tool."
    if asked.kind == "own":
        return _OWN[asked.tool]
    if asked.kind == "other":
        return "It is neither a tool of Copilot nor one of a server, which is written server/tool."
    return "" if any(copilot.covers(asked, name) for name in bindings) else "This deployment binds no read of the catalog to it."
