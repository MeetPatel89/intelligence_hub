"""Read the agents, instructions, skills and MCP declarations a repository keeps for a coding assistant.

A `Source` says where the files are, a profile what they mean (`copilot`), and `read` puts one commit of a
repository through a profile. The package knows nothing of a catalog, a Git host or a model, runs nothing it
reads and contacts nobody.
"""
from .model import (KINDS, STATES, Agent, Asset, File, Include, Instruction, Kind, Problem, Prompt, Resource, Server, Skill,
                    State, ToolRequest, detail_from_json, detail_to_json)
from .reader import Inventory, read
from .source import EXECUTABLE, FILE, LINK, SUBMODULE, Entry, Limits, Source, SourceError

__all__ = ["EXECUTABLE", "FILE", "KINDS", "LINK", "STATES", "SUBMODULE", "Agent", "Asset", "Entry", "File", "Include",
           "Instruction", "Inventory", "Kind", "Limits", "Problem", "Prompt", "Resource", "Server", "Skill", "Source",
           "SourceError", "State", "ToolRequest", "detail_from_json", "detail_to_json", "read"]
