"""Stored conversations: the earlier turns a follow-up question is read with.

A conversation belongs to one person and one agent, and is named by the id their page chose. A turn is one
question and what came of it: the reply of the modeling assistant, or the plan and outcome of an answer. It is
reserved when its run starts, so turns keep the order they were asked in, and completed when the run ends.
Asking a turn again (a retry, a refinement) keeps its place and its stored answer until the new one is in.

`ConversationStore` is the contract another database implements: `begin` is atomic and `finish` only writes
for the newest attempt. The SQLite store here keeps its own file beside the catalog and the runs.

Every read is bounded whatever the conversation's length, and a conversation keeps its latest `TURNS_KEPT`
turns. Writes never wait long for a lock: the caller treats a failed write as a turn that was not stored.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from typing import Protocol

from . import ai, config

VERSION = 1
# The most text one turn keeps of its question and of its answer, in characters, and the turns one conversation keeps.
TEXT_LIMIT = 32_000
TURNS_KEPT = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
 pk INTEGER PRIMARY KEY, author TEXT NOT NULL, agent TEXT NOT NULL, id TEXT NOT NULL,
 started_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(author, agent, id)
);
CREATE INDEX IF NOT EXISTS conversations_updated ON conversations(updated_at);
CREATE TABLE IF NOT EXISTS conversation_turns (
 conversation INTEGER NOT NULL, seq INTEGER NOT NULL, key TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1,
 run_id TEXT, status TEXT NOT NULL, domain TEXT, asked_at TEXT NOT NULL, question TEXT NOT NULL,
 answer TEXT, plan TEXT, outcome TEXT, row_count INTEGER, continued INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(conversation, seq), UNIQUE(conversation, key)
);
"""
PENDING = "pending"  # reserved, and no attempt has finished yet
COLUMNS = "seq, key, status, question, answer, plan, outcome, row_count, domain, continued"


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


class SqliteConversationStore:
    """Conversations in one SQLite file: the deployment's `conversations.db` unless a path is given."""

    def __init__(self, path=None):
        self.path = path

    @contextmanager
    def _conn(self, *, write: bool = False):
        path = self.path or config.CONVERSATIONS_DB
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=1)
        conn.row_factory = sqlite3.Row
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] < VERSION:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA + f"PRAGMA user_version={VERSION};")
            conn.execute("PRAGMA synchronous=NORMAL")
            if write:
                # Take the write lock before reading, so the place a turn is given is still free when it is written.
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _pk(c, author: str, agent: str, conversation: str) -> int | None:
        row = c.execute("SELECT pk FROM conversations WHERE author=? AND agent=? AND id=?",
                        (author, agent, conversation)).fetchone()
        return row["pk"] if row else None

    def begin(self, author, agent, conversation, key, *, question, domain=None, run_id=None) -> Reserved:
        now = timestamp()
        with self._conn(write=True) as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                pk = c.execute("INSERT INTO conversations (author, agent, id, started_at, updated_at) VALUES (?,?,?,?,?)",
                               (author, agent, conversation, now, now)).lastrowid
            else:
                c.execute("UPDATE conversations SET updated_at=? WHERE pk=?", (now, pk))
            turn = c.execute("SELECT seq, attempt FROM conversation_turns WHERE conversation=? AND key=?", (pk, key)).fetchone()
            if turn:
                c.execute("UPDATE conversation_turns SET attempt=attempt+1, run_id=? WHERE conversation=? AND seq=?",
                          (run_id, pk, turn["seq"]))
                return Reserved(turn["seq"], turn["attempt"] + 1)
            seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_turns WHERE conversation=?", (pk,)).fetchone()[0]
            c.execute("INSERT INTO conversation_turns (conversation, seq, key, attempt, run_id, status, domain, asked_at, question) "
                      "VALUES (?,?,?,1,?,?,?,?,?)", (pk, seq, key, run_id, PENDING, domain, now, question[:TEXT_LIMIT]))
            c.execute("DELETE FROM conversation_turns WHERE conversation=? AND seq<=?", (pk, seq - TURNS_KEPT))
            return Reserved(seq, 1)

    def finish(self, author, agent, conversation, key, attempt, *, status, answer=None, plan=None, outcome=None,
               row_count=None, continued=None) -> bool:
        encoded = json.dumps(plan, ensure_ascii=False, separators=(",", ":")) if plan is not None else None
        if encoded is not None and len(encoded) > TEXT_LIMIT:
            encoded = None  # A plan is kept whole or not at all: part of one would not parse.
        with self._conn(write=True) as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                return False
            kept = c.execute(
                "UPDATE conversation_turns SET status=?, answer=?, plan=?, outcome=?, row_count=?, "
                "continued=COALESCE(?, continued) WHERE conversation=? AND key=? AND attempt=?",
                (status, answer[:TEXT_LIMIT] if isinstance(answer, str) else None, encoded, outcome, row_count,
                 None if continued is None else int(continued), pk, key, attempt)).rowcount == 1
            if kept:
                c.execute("UPDATE conversations SET updated_at=? WHERE pk=?", (timestamp(), pk))
            return kept

    @staticmethod
    def _turn(r) -> Turn:
        return Turn(r["seq"], r["key"], r["status"], r["question"], r["answer"],
                    json.loads(r["plan"]) if r["plan"] else None, r["outcome"], r["row_count"], r["domain"],
                    bool(r["continued"]))

    def get(self, author, agent, conversation, key) -> Turn | None:
        if not (self.path or config.CONVERSATIONS_DB).exists():
            return None
        with self._conn() as c:
            pk = self._pk(c, author, agent, conversation)
            row = pk is not None and c.execute(
                f"SELECT {COLUMNS} FROM conversation_turns WHERE conversation=? AND key=?", (pk, key)).fetchone()
        return self._turn(row) if row else None

    def earlier(self, author, agent, conversation, key=None, *, limit, domain=None) -> tuple[list[Turn], int]:
        with self._conn() as c:
            pk = self._pk(c, author, agent, conversation)
            if pk is None:
                return [], 0
            where, args = "conversation=?", [pk]
            if key is not None:
                at = c.execute("SELECT seq FROM conversation_turns WHERE conversation=? AND key=?", (pk, key)).fetchone()
                if at:
                    where += " AND seq<?"
                    args.append(at["seq"])
            if domain is not None:
                where += " AND domain=?"
                args.append(domain)
            total = c.execute(f"SELECT count(*) FROM conversation_turns WHERE {where}", args).fetchone()[0]
            rows = c.execute(f"SELECT {COLUMNS} FROM conversation_turns WHERE {where} ORDER BY seq DESC LIMIT ?",
                             (*args, max(0, limit))).fetchall()
        return [self._turn(r) for r in reversed(rows)], total

    def prune(self, days: int) -> int:
        cutoff = timestamp(datetime.now(timezone.utc) - timedelta(days=days))
        with self._conn(write=True) as c:
            c.execute("DELETE FROM conversation_turns WHERE conversation IN (SELECT pk FROM conversations WHERE updated_at<?)",
                      (cutoff,))
            return c.execute("DELETE FROM conversations WHERE updated_at<?", (cutoff,)).rowcount

    def clear(self) -> None:
        if not (self.path or config.CONVERSATIONS_DB).exists():
            return
        with self._conn(write=True) as c:
            c.execute("DELETE FROM conversation_turns")
            c.execute("DELETE FROM conversations")


_default = SqliteConversationStore()


def current() -> ConversationStore:
    """The store conversations are kept in: the one the deployment chose, or this deployment's SQLite file."""
    return ai.current().conversations or _default
