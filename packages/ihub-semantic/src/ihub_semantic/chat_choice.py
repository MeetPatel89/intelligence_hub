"""What each person chose to run their own model calls on.

A deployment has one chat model, or none. Where the application offers a person a provider of their own, such
as their GitHub Copilot subscription, the choice is theirs and is kept here: one row a person, read by the
application for each of their requests. This library keeps the choice and does not know the providers.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

import sqlalchemy as sa

from .db import catalog_conn
from .storage.tables import chat_choices as choices


@dataclass(frozen=True)
class Choice:
    provider: str
    model: str


def get(person: str) -> Choice | None:
    """What `person` chose, or None for someone who never chose: the deployment's own model."""
    with catalog_conn() as c:
        row = c.one(sa.select(choices.c.provider, choices.c.model).where(choices.c.person == person))
    return Choice(row["provider"], row["model"]) if row else None


def put(person: str, provider: str, model: str) -> Choice:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with catalog_conn() as c:
        c.upsert(choices, {"person": person, "provider": provider, "model": model, "updated_at": stamp})
    return Choice(provider, model)


def clear(person: str) -> None:
    """Back to the deployment's own model."""
    with catalog_conn() as c:
        c.execute(choices.delete().where(choices.c.person == person))
