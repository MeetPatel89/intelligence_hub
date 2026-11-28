"""Resolve one installed distribution entry point without importing other plugins."""

from importlib.metadata import entry_points

from .errors import MissingDependencyError


def load_plugin(group: str, name: str):
    entries = list(entry_points(group=group, name=name))
    if not entries:
        raise MissingDependencyError(f"a plugin providing {group}/{name}")
    if len(entries) != 1:
        raise ValueError(f"Multiple plugins provide {group}/{name}")
    return entries[0].load()
