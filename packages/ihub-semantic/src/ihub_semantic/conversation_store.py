"""Stored conversations: the earlier turns a follow-up question is read with.

A conversation belongs to one person and one agent, and is named by the id their page chose. A turn is one
question and what came of it: the reply of the modeling assistant, or the plan and outcome of an answer. It is
reserved when its run starts, so turns keep the order they were asked in, and completed when the run ends.
Asking a turn again (a retry, a refinement) keeps its place and its stored answer until the new one is in.

`ConversationStore` is the contract: `begin` is atomic and `finish` only writes for the newest attempt.
`SqlConversationStore` keeps conversations where the deployment keeps its state (`storage`): its own SQLite
file beside the catalog and the runs, or tables of the configured PostgreSQL or Azure SQL database.

A person's conversations can be listed and opened again (`listed`, `read`) and deleted by them (`delete`). A
conversation is called by its first question. A turn names a run (`run_id`): the one whose answer it holds,
so what a person was shown can be read from that run's record, or its latest attempt while it holds none.

Every read is bounded whatever the conversation's length or how many a person has, and a conversation keeps
its latest `TURNS_KEPT` turns. Writes never wait long for a lock: the caller treats a failed write as a turn
that was not stored.
"""
from __future__ import annotations

import base64
import binascii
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
# The most conversations one page of a person's list holds and the most turns one page of a conversation does,
# and how much of its first question a conversation is called by.
LIST_MAX = 50
PAGE_MAX = 50
TITLE_CHARS = 200
COLUMNS = [turns.c[name] for name in ("seq", "key", "status", "question", "answer", "plan", "outcome", "row_count",
                                      "domain", "continued", "run_id", "asked_at")]
# What a conversation is called by: the start of the first question it still keeps. Written out, not bound,
# as the day of a usage row is (`usage_ledger`).
_TITLE = (sa.select(sa.func.substring(turns.c.question, sa.literal_column("1"), sa.literal_column(str(TITLE_CHARS))))
          .where(turns.c.conversation == conversations.c.pk).order_by(turns.c.seq).limit(1)
          .correlate(conversations).scalar_subquery())
_LISTED = (conversations.c.pk, conversations.c.id, conversations.c.started_at, conversations.c.updated_at,
           _TITLE.label("title"))


@dataclass(frozen=True)
class Turn:
    """One question and what came of it. `answer` is text a person could read (a reply, an error); `plan` is
    the typed query an answer was planned as; `outcome` classifies an answer and holds no text. `continued`
    says the plan depended on the turns before it, so the question does not stand on its own. `run_id` names
    the run whose answer the turn holds, or its latest attempt while it holds none."""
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
    run_id: str | None = None
    asked_at: str | None = None


@dataclass(frozen=True)
class Listed:
    """A conversation as a person's list shows it: the id its page chose, the start of its first question,
    and when it was started and last added to."""
    id: str
    title: str
    started_at: str
    updated_at: str


@dataclass(frozen=True)
class Reserved:
    """A turn's place in its conversation, and which attempt at it this is."""
    seq: int
    attempt: int


class ConversationStore(Protocol):
    def begin(self, author: str, agent: str, conversation: str, key: str, *, question: str,
              domain: str | None = None, run_id: str | None = None) -> Reserved:
        """Reserve the turn `key`, after every turn already asked, or start another attempt at it. Atomic: two
        requests for one conversation never get the same place. An earlier attempt's answer stays, and the
        turn goes on naming that answer's run: `run_id` is kept for a new turn and for one that holds no
        answer yet."""

    def finish(self, author: str, agent: str, conversation: str, key: str, attempt: int, *, status: str,
               answer: str | None = None, plan: dict | None = None, outcome: str | None = None,
               row_count: int | None = None, continued: bool | None = None, run_id: str | None = None) -> bool:
        """Keep what came of the turn, unless a newer attempt has started. Returns whether it was kept.
        `continued` left as None keeps what an earlier attempt said of it. `run_id` is the run that produced
        what is kept: the turn names it from now on."""

    def get(self, author: str, agent: str, conversation: str, key: str) -> Turn | None:
        """The turn `key` as it is stored, or None."""

    def earlier(self, author: str, agent: str, conversation: str, key: str | None = None, *, limit: int,
                domain: str | None = None) -> tuple[list[Turn], int]:
        """The latest `limit` turns asked before `key` (before the end without one), oldest first, and how many
        there are in all. With `domain`, only that domain's turns."""

    def listed(self, author: str, agent: str, *, limit: int, domain: str | None = None, q: str | None = None,
               cursor: str | None = None) -> tuple[list[Listed], str | None, int]:
        """A page of the person's conversations, the one added to last first: the conversations, the cursor
        of the page after or None, and how many match in all. With `domain`, those with a turn asked of it;
        with `q`, those with a question that holds it, whatever the case of its letters."""

    def read(self, author: str, agent: str, conversation: str, *, limit: int,
             before: int | None = None) -> tuple[Listed | None, list[Turn], int]:
        """The conversation, or None when the person has none by that id, with its latest `limit` turns
        (those asked before the place `before`, given one), oldest first, and how many it keeps in all."""

    def delete(self, author: str, agent: str, conversation: str) -> bool:
        """Delete the person's conversation and its turns. Returns whether there was one."""

    def prune(self, days: int) -> int:
        """Delete conversations nobody has added to for `days`. Returns how many."""

    def clear(self) -> None:
        """Delete every conversation."""


def timestamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _cursor(updated_at: str, pk: int) -> str:
    """Where a page of a list ended, for the caller to hand back. Callers treat it as opaque."""
    return base64.urlsafe_b64encode(f"{updated_at} {pk}".encode()).decode().rstrip("=")


def _position(cursor: str | None) -> tuple[str, int] | None:
    if not cursor:
        return None
    try:
        updated_at, _, pk = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().rpartition(" ")
        position = int(pk)
    except (ValueError, binascii.Error):
        updated_at, position = "", -1
    if not 0 <= position < 2 ** 63 or "\0" in updated_at:  # what a database counts to, and holds
        raise ValueError("Unknown page cursor")
    return updated_at, position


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
            turn = c.one(sa.select(turns.c.seq, turns.c.attempt, turns.c.status)
                         .where(turns.c.conversation == pk, turns.c.key == key))
            if turn:
                # A turn that holds an answer goes on naming the run that answer came from: the attempt
                # starting now may be stopped, and the person's page would still show the earlier one.
                held = {} if turn["status"] != PENDING else {"run_id": run_id}
                c.execute(turns.update().where(turns.c.conversation == pk, turns.c.seq == turn["seq"])
                          .values(attempt=turns.c.attempt + 1, **held))
                return Reserved(turn["seq"], turn["attempt"] + 1)
            seq = (c.scalar(sa.select(sa.func.max(turns.c.seq)).where(turns.c.conversation == pk)) or 0) + 1
            c.execute(turns.insert().values(conversation=pk, seq=seq, key=key, attempt=1, run_id=run_id, status=PENDING,
                                            domain=domain, asked_at=now, question=question[:TEXT_LIMIT]))
            c.execute(turns.delete().where(turns.c.conversation == pk, turns.c.seq <= seq - TURNS_KEPT))
            return Reserved(seq, 1)

    def finish(self, author, agent, conversation, key, attempt, *, status, answer=None, plan=None, outcome=None,
               row_count=None, continued=None, run_id=None) -> bool:
        encoded = json.dumps(plan, ensure_ascii=False, separators=(",", ":")) if plan is not None else None
        if encoded is not None and len(encoded) > TEXT_LIMIT:
            encoded = None  # A plan is kept whole or not at all: part of one would not parse.
        values = {"status": status, "answer": answer[:TEXT_LIMIT] if isinstance(answer, str) else None, "plan": encoded,
                  "outcome": outcome, "row_count": row_count}
        if continued is not None:
            values["continued"] = int(continued)
        if run_id is not None:
            values["run_id"] = run_id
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
                    bool(r["continued"]), r["run_id"], r["asked_at"])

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

    @staticmethod
    def _listed(r) -> Listed:
        return Listed(r["id"], r["title"] or "", r["started_at"], r["updated_at"])

    def listed(self, author, agent, *, limit, domain=None, q=None, cursor=None) -> tuple[list[Listed], str | None, int]:
        if self._unmade():
            return [], None, 0
        limit, at = max(1, min(int(limit), LIST_MAX)), _position(cursor)
        with self._conn() as c:
            # One person's conversations are one range of the index that names them, whoever else has some.
            where = [conversations.c.author == author, conversations.c.agent == agent]
            inside = turns.c.conversation == conversations.c.pk
            if domain is not None:
                where.append(sa.exists().where(inside, turns.c.domain == domain))
            if q:
                where.append(sa.exists().where(inside, c.database.holding(turns.c.question, q)))
            total = c.scalar(sa.select(sa.func.count()).select_from(conversations).where(*where))
            if at is not None:
                # By position after the cursor, not by offset: a page costs its own rows however deep it is.
                where.append(sa.or_(conversations.c.updated_at < at[0],
                                    sa.and_(conversations.c.updated_at == at[0], conversations.c.pk < at[1])))
            rows = c.all(sa.select(*_LISTED).where(*where)
                         .order_by(conversations.c.updated_at.desc(), conversations.c.pk.desc()).limit(limit + 1))
        more, rows = len(rows) > limit, rows[:limit]
        following = _cursor(rows[-1]["updated_at"], rows[-1]["pk"]) if more else None
        return [self._listed(r) for r in rows], following, total

    def read(self, author, agent, conversation, *, limit, before=None) -> tuple[Listed | None, list[Turn], int]:
        if self._unmade():
            return None, [], 0
        with self._conn() as c:
            found = c.one(sa.select(*_LISTED).where(conversations.c.author == author, conversations.c.agent == agent,
                                                    conversations.c.id == conversation))
            if found is None:
                return None, [], 0
            where = [turns.c.conversation == found["pk"]]
            total = c.scalar(sa.select(sa.func.count()).select_from(turns).where(*where))
            if before is not None:
                where.append(turns.c.seq < before)
            rows = c.all(sa.select(*COLUMNS).where(*where).order_by(turns.c.seq.desc())
                         .limit(max(1, min(int(limit), PAGE_MAX))))
        return self._listed(found), [self._turn(r) for r in reversed(rows)], total

    def delete(self, author, agent, conversation) -> bool:
        if self._unmade():
            return False
        with self._conn(write=True) as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                return False
            c.execute(turns.delete().where(turns.c.conversation == pk))
            c.execute(conversations.delete().where(conversations.c.pk == pk))
        return True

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
