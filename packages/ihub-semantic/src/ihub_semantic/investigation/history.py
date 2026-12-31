"""A person's own investigations: what each was asked, what it used, by reference, and what came of it.

They are kept beside the person's conversations (`conversation_store`), for as long and deleted in the same ways. A
row names its inputs and holds none of them: the files by path and commit, the definitions by id with a digest that
says whether one has changed since. Prompts, results of reads and what the model wrote on the way are in the run's
record (`runlog`), which has the same id.

One press of Run runs once. The page sends a key of its own with it, and `begin` keeps the first request of that key:
a second one is answered with what came of the first.

Every read is by person. What of a row that person may still see is the application's to decide: it knows which
repositories are open to them now.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json

import sqlalchemy as sa

from .. import config, conversation_store, refs, storage, store
from ..conversation_store import timestamp
from ..model import Model
from ..storage.tables import CONVERSATIONS, investigations as T
from .evidence import Item
from .plan import Plan
from .run import Outcome

RUNNING, INTERRUPTED = "running", "interrupted"
PAGE_SIZE, PAGE_MAX = 30, 100
# A run is over at the latest this long after its own time limit: a model call in flight ends first.
GRACE_S = 60


@dataclass(frozen=True)
class Kept:
    """An investigation as its person's list has it. `status` is `run.Outcome.status`, or `running`, or `interrupted`
    for one whose server stopped before it ended."""
    id: str
    ref: str
    label: str
    repository: str
    agent: str
    status: str
    started_at: str
    question: str


@dataclass(frozen=True)
class Whole(Kept):
    """One investigation with `body`: what it used (`inputs`) and what came of it (`results`)."""
    asked: str
    body: dict


_LISTED = [T.c[name] for name in ("id", "ref", "label", "repository", "agent", "status", "started_at", "question", "ends_by")]


def _database() -> storage.Database:
    return storage.database("conversations", config.CONVERSATIONS_DB)


def _unmade() -> bool:
    """Whether nothing has been kept yet, so that a read need not make the SQLite file."""
    path = _database().path
    return path is not None and not path.exists()


@contextmanager
def _conn(*, write: bool = False):
    db = _database()
    db.ready(CONVERSATIONS, "conversations", conversation_store.VERSION)
    with db.connect(write=write) as conn:
        yield conn


def _kept(row) -> dict:
    lost = row["status"] == RUNNING and row["ends_by"] < timestamp()
    return {name: row[name] for name in ("id", "ref", "label", "repository", "agent", "started_at", "question")} | {
        "status": INTERRUPTED if lost else row["status"]}


# ---------------------------------------------------------------- what is kept

def inputs(plan: Plan, model: Model) -> dict:
    """What a run uses, by reference."""
    agent, commit = plan.agent, plan.snapshot
    return {"branch": commit.branch, "commit": commit.commit, "read_at": commit.read_at, "profile": commit.profile,
            "catalog_version": plan.catalog_version, "agent": {"id": agent.detail.id, "name": agent.name, "path": agent.path},
            "skills": [{"name": skill.name, "path": skill.path} for skill in plan.skills],
            "directory": plan.asked.directory, "targets": list(plan.asked.targets),
            "files": [{"path": one.path, "kind": one.kind, "name": one.name, "reason": one.reason, "digest": one.digest} for one in plan.files],
            "tools": [spec.name for spec in plan.specs], "model": {"id": plan.model, "whose": plan.whose},
            "limits": {"reads": plan.budget.reads if plan.specs else 0, "seconds": plan.budget.seconds},
            "evidence": [_evidence(model, item, "given") for item in plan.evidence]}


def _evidence(model: Model, item: Item, how: str) -> dict:
    return {"id": item.id, "kind": item.kind, "label": item.label, "state": item.state, "partly": item.partly, "how": how,
            "digest": digest(model, item.id)}


def digest(model: Model, ref: str) -> str | None:
    """Stands for a definition as this catalog publishes it. None for one it does not have, and for a lineage."""
    body = refs.body_of(model, ref)
    return None if body is None else refs.digest(body)


def results(outcome: Outcome, model: Model) -> dict:
    """What came of a run."""
    return {"reason": outcome.reason, "statements": [asdict(one) for one in outcome.statements],
            "open_points": [asdict(one) for one in outcome.points], "reads": [asdict(one) for one in outcome.calls],
            "read": [_evidence(model, item, "read") for item in outcome.read], "usage": outcome.usage}


# ---------------------------------------------------------------- one run

def begin(author: str, key: str, asked: str, run_id: str, *, plan: Plan, model: Model, question: str) -> tuple[Whole, bool]:
    """Keep that this run started, and return it. When the person already sent `key`, what they sent it with is
    returned instead, with False, and nothing is kept. `asked` is a digest of the request, to tell one that was
    repeated from another one."""
    now, used = datetime.now(timezone.utc), inputs(plan, model)
    made = Whole(run_id, plan.asked.ref, plan.label, plan.asked.repository, plan.agent.name, RUNNING, timestamp(now), question, asked, used)
    row = {**asdict(made), "author": author, "key": key, "body": json.dumps(used, ensure_ascii=False),
           "ends_by": timestamp(now + timedelta(seconds=plan.budget.seconds + GRACE_S))}
    with _conn(write=True) as c:
        if c.insert_new(T, row, keys=("author", "key")):
            return made, True
    return sent(author, key) or made, False


def finish(author: str, run_id: str, status: str, came: dict) -> None:
    """Keep how it ended. One that was deleted while it ran stays deleted."""
    with _conn(write=True) as c:
        mine = (T.c.id == run_id, T.c.author == author)
        body = c.scalar(sa.select(T.c.body).where(*mine))
        if body is not None:
            c.execute(T.update().where(*mine).values(status=status, body=json.dumps(json.loads(body) | came, ensure_ascii=False)))


def asked_owner(author: str, run_id: str, point: int, question: str) -> None:
    """Keep which question to an owner an open point became."""
    with _conn(write=True) as c:
        mine = (T.c.id == run_id, T.c.author == author)
        body = c.scalar(sa.select(T.c.body).where(*mine))
        if body is not None:
            found = json.loads(body)
            found["open_points"][point]["question"] = question
            c.execute(T.update().where(*mine).values(body=json.dumps(found, ensure_ascii=False)))


# ---------------------------------------------------------------- what a person has

def _whole(row) -> Whole | None:
    return None if row is None else Whole(**_kept(row), asked=row["asked"], body=json.loads(row["body"]))


def get(author: str, run_id: str) -> Whole | None:
    """The person's investigation of this id."""
    if _unmade():
        return None
    with _conn() as c:
        return _whole(c.one(sa.select(T).where(T.c.id == run_id, T.c.author == author)))


def sent(author: str, key: str) -> Whole | None:
    """The investigation the person started with this key."""
    if _unmade():
        return None
    with _conn() as c:
        return _whole(c.one(sa.select(T).where(T.c.author == author, T.c.key == key)))


def page(author: str, *, ref: str | None = None, q: str = "", limit: int = PAGE_SIZE, cursor: str | None = None,
         ) -> tuple[list[Kept], str | None, int]:
    """A page of the person's investigations, the latest first: of one definition with `ref`, and with `q` those whose
    question or definition holds it. Also the cursor of the page after, or None, and how many there are in all."""
    if _unmade():
        return [], None, 0
    where = [T.c.author == author]
    if ref:
        where.append(T.c.ref == ref)
    if q.strip():
        holding = _database().holding
        where.append(sa.or_(holding(T.c.question, q.strip()), holding(T.c.label, q.strip())))
    with _conn() as c:
        rows, following, total = store.page_rows(c, T, where, min(limit, PAGE_MAX), cursor, columns=_LISTED)
    return [Kept(**_kept(row)) for row in rows], following, total


def delete(author: str, run_id: str) -> bool:
    """Delete the person's investigation. Returns whether there was one."""
    if _unmade():
        return False
    with _conn(write=True) as c:
        return c.execute(T.delete().where(T.c.id == run_id, T.c.author == author)).rowcount == 1


def prune(days: int) -> int:
    """Delete those started more than `days` ago. Returns how many."""
    with _conn(write=True) as c:
        return c.execute(T.delete().where(T.c.started_at < timestamp(datetime.now(timezone.utc) - timedelta(days=days)))).rowcount


def clear() -> None:
    """Delete everybody's."""
    if _unmade():
        return
    storage.require_emptying(_database(), "investigations")
    with _conn(write=True) as c:
        c.execute(T.delete())
