"""Resolve one installed distribution entry point without importing other plugins."""

from functools import lru_cache
from importlib.metadata import entry_points

from .errors import MissingDependencyError

# The group a distribution says in what its provider is called: `openai = "package.module:NAME"`, a string.
NAMES = "ihub.provider_names"


def load_plugin(group: str, name: str):
    entries = list(entry_points(group=group, name=name))
    if not entries:
        raise MissingDependencyError(f"a plugin providing {group}/{name}")
    if len(entries) != 1:
        raise ValueError(f"Multiple plugins provide {group}/{name}")
    return entries[0].load()


@lru_cache(maxsize=64)
def provider_name(provider: str) -> str:
    """What a provider is called where people read it: the text its distribution registers under
    `ihub.provider_names`, else the name it is selected by. A name is never worth failing for: one that does
    not load, or is not text, is passed over."""
    for entry in entry_points(group=NAMES, name=provider):
        try:
            said = entry.load()
        except Exception:
            continue
        if isinstance(said, str) and said.strip():
            return said.strip()
    return provider
