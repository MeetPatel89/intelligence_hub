"""Stored conversations: the earlier turns a follow-up question is read with.

A conversation belongs to one person and one agent, and is named by the id their page chose. A turn is one
question and what came of it: the reply of the modeling assistant, or the plan and outcome of an answer. It is
reserved when its run starts, so turns keep the order they were asked in, and completed when the run ends.
Asking a turn again (a retry, a refinement) keeps its place and its stored answer until the new one is in.

`ConversationStore` is the contract: `begin` is atomic and `finish` only writes for the newest attempt.
`SqlConversationStore` keeps conversations where the deployment keeps its state (`storage`): its own SQLite
file beside the catalog and the runs, or tables of the configured PostgreSQL or Azure SQL database.

Every read is bounded whatever the conversation's length, and a conversation keeps its latest `TURNS_KEPT`
turns. Writes never wait long for a lock: the caller treats a failed write as a turn that was not stored.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from typing import Protocol

import sqlalchemy as sa

from . import ai, config, storage
from .storage.tables import CONVERSATIONS, conversation_turns as turns, conversations

VERSION = 1
# The most text one turn keeps of its question and of its answer, in characters, and the turns one conversation keeps.
TEXT_LIMIT = 32_000
TURNS_KEPT = 200
PENDING = "pending"  # reserved, and no attempt has finished yet
COLUMNS = [turns.c[name] for name in ("seq", "key", "status", "question", "answer", "plan", "outcome", "row_count",
                                      "domain", "continued")]


@dataclass(frozen=True)
class Turn:
    """One question and what came of it. `answer` is text a person could read (a reply, an error); `plan` is
    the typed query an answer was planned as; `outcome` classifies an answer and holds no text. `continued`
    says the plan depended on the turns before it, so the question does not stand on its own."""
    seq: int
    key: str
    status: str
    question: str
    answer: str | None = None
    plan: dict | None = None
    outcome: str | None = None
    row_count: int | None = None
    domain: str | None = None
    continued: bool = False


@dataclass(frozen=True)
class Reserved:
    """A turn's place in its conversation, and which attempt at it this is."""
    seq: int
    attempt: int


class ConversationStore(Protocol):
    def begin(self, author: str, agent: str, conversation: str, key: str, *, question: str,
              domain: str | None = None, run_id: str | None = None) -> Reserved:
        """Reserve the turn `key`, after every turn already asked, or start another attempt at it. Atomic: two
        requests for one conversation never get the same place. An earlier attempt's answer stays."""

    def finish(self, author: str, agent: str, conversation: str, key: str, attempt: int, *, status: str,
               answer: str | None = None, plan: dict | None = None, outcome: str | None = None,
               row_count: int | None = None, continued: bool | None = None) -> bool:
        """Keep what came of the turn, unless a newer attempt has started. Returns whether it was kept.
        `continued` left as None keeps what an earlier attempt said of it."""

    def get(self, author: str, agent: str, conversation: str, key: str) -> Turn | None:
        """The turn `key` as it is stored, or None."""

    def earlier(self, author: str, agent: str, conversation: str, key: str | None = None, *, limit: int,
                domain: str | None = None) -> tuple[list[Turn], int]:
        """The latest `limit` turns asked before `key` (before the end without one), oldest first, and how many
        there are in all. With `domain`, only that domain's turns."""

    def prune(self, days: int) -> int:
        """Delete conversations nobody has added to for `days`. Returns how many."""

    def clear(self) -> None:
        """Delete every conversation."""


def timestamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class SqlConversationStore:
    """Conversations in the deployment's store, or in the SQLite file at `path` when one is given."""

    def __init__(self, path=None):
        self.path = path

    def _db(self) -> storage.Database:
        if self.path is not None:
            return storage.sqlite_database(self.path, "conversations")
        return storage.database("conversations", config.CONVERSATIONS_DB)

    def _unmade(self) -> bool:
        """Whether nothing has been kept yet, so a read need not make the SQLite file."""
        db = self._db()
        return db.path is not None and not db.path.exists()

    @contextmanager
    def _conn(self, *, write: bool = False):
        db = self._db()
        db.ready(CONVERSATIONS, "conversations", VERSION)
        # A writer takes the store's lock before reading, so the place a turn is given is still free when it
        # is written.
        with db.connect(write=write) as conn:
            yield conn

    @staticmethod
    def _pk(c, author: str, agent: str, conversation: str) -> int | None:
        return c.scalar(sa.select(conversations.c.pk).where(
            conversations.c.author == author, conversations.c.agent == agent, conversations.c.id == conversation))

    def begin(self, author, agent, conversation, key, *, question, domain=None, run_id=None) -> Reserved:
        now = timestamp()
        with self._conn(write=True) as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                pk = c.execute(conversations.insert().values(
                    author=author, agent=agent, id=conversation, started_at=now, updated_at=now)).inserted_primary_key[0]
            else:
                c.execute(conversations.update().where(conversations.c.pk == pk).values(updated_at=now))
            turn = c.one(sa.select(turns.c.seq, turns.c.attempt).where(turns.c.conversation == pk, turns.c.key == key))
            if turn:
                c.execute(turns.update().where(turns.c.conversation == pk, turns.c.seq == turn["seq"])
                          .values(attempt=turns.c.attempt + 1, run_id=run_id))
                return Reserved(turn["seq"], turn["attempt"] + 1)
            seq = (c.scalar(sa.select(sa.func.max(turns.c.seq)).where(turns.c.conversation == pk)) or 0) + 1
            c.execute(turns.insert().values(conversation=pk, seq=seq, key=key, attempt=1, run_id=run_id, status=PENDING,
                                            domain=domain, asked_at=now, question=question[:TEXT_LIMIT]))
            c.execute(turns.delete().where(turns.c.conversation == pk, turns.c.seq <= seq - TURNS_KEPT))
            return Reserved(seq, 1)

    def finish(self, author, agent, conversation, key, attempt, *, status, answer=None, plan=None, outcome=None,
               row_count=None, continued=None) -> bool:
        encoded = json.dumps(plan, ensure_ascii=False, separators=(",", ":")) if plan is not None else None
        if encoded is not None and len(encoded) > TEXT_LIMIT:
            encoded = None  # A plan is kept whole or not at all: part of one would not parse.
        values = {"status": status, "answer": answer[:TEXT_LIMIT] if isinstance(answer, str) else None, "plan": encoded,
                  "outcome": outcome, "row_count": row_count}
        if continued is not None:
            values["continued"] = int(continued)
        with self._conn(write=True) as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                return False
            kept = c.execute(turns.update().where(turns.c.conversation == pk, turns.c.key == key,
                                                  turns.c.attempt == attempt).values(**values)).rowcount == 1
            if kept:
                c.execute(conversations.update().where(conversations.c.pk == pk).values(updated_at=timestamp()))
            return kept

    @staticmethod
    def _turn(r) -> Turn:
        return Turn(r["seq"], r["key"], r["status"], r["question"], r["answer"],
                    json.loads(r["plan"]) if r["plan"] else None, r["outcome"], r["row_count"], r["domain"],
                    bool(r["continued"]))

    def get(self, author, agent, conversation, key) -> Turn | None:
        if self._unmade():
            return None
        with self._conn() as c:
            pk = self._pk(c, author, agent, conversation)
            row = pk is not None and c.one(sa.select(*COLUMNS).where(turns.c.conversation == pk, turns.c.key == key))
        return self._turn(row) if row else None

    def earlier(self, author, agent, conversation, key=None, *, limit, domain=None) -> tuple[list[Turn], int]:
        with self._conn() as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                return [], 0
            where = [turns.c.conversation == pk]
            if key is not None:
                at = c.scalar(sa.select(turns.c.seq).where(turns.c.conversation == pk, turns.c.key == key))
                if at is not None:
                    where.append(turns.c.seq < at)
            if domain is not None:
                where.append(turns.c.domain == domain)
            total = c.scalar(sa.select(sa.func.count()).select_from(turns).where(*where))
            rows = c.all(sa.select(*COLUMNS).where(*where).order_by(turns.c.seq.desc()).limit(max(0, limit)))
        return [self._turn(r) for r in reversed(rows)], total

    def prune(self, days: int) -> int:
        cutoff = timestamp(datetime.now(timezone.utc) - timedelta(days=days))
        idle = sa.select(conversations.c.pk).where(conversations.c.updated_at < cutoff)
        with self._conn(write=True) as c:
            c.execute(turns.delete().where(turns.c.conversation.in_(idle)))
            return c.execute(conversations.delete().where(conversations.c.updated_at < cutoff)).rowcount

    def clear(self) -> None:
        if self._unmade():
            return
        storage.require_emptying(self._db(), "conversations")
        with self._conn(write=True) as c:
            c.execute(turns.delete())
            c.execute(conversations.delete())


_default = SqlConversationStore()


def current() -> ConversationStore:
    """The store conversations are kept in: the one the wiring injected, or the deployment's own store."""
    return ai.current().conversations or _default
