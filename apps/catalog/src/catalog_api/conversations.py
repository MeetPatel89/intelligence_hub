"""A person's own conversations with the answering agent: the list of them, one opened again, one deleted.

A conversation is kept on the server so a follow-up can be read with what came before it
(`ihub_semantic.conversation`). Here the person who had it sees it again: their conversations a page at a
time, one conversation a page of turns at a time, and for one turn the answer they were shown.

A turn keeps its question, its plan and its outcome, never rows. What the person was shown is in the turn's
run (`ihub_semantic.runlog`), so a turn's answer is read from there: the part of the run that was the answer,
and none of its prompts or steps. Runs otherwise stay with developers and reviewers (`runs`).

Everyone reads and deletes only their own. A conversation is found under the caller's name, and a run is read
only when it carries that name, this conversation and this turn. Nothing here asks the source or a model, and
every read is bounded: a page of the list, a page of turns, one run for one answer.
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from ihub_semantic import conversation, conversation_store, run_store, runlog, store, trust

from .auth import current_user

router = APIRouter(prefix="/api/conversations", tags=["Conversations"])

AGENT = "answering"
NAME = r"^[A-Za-z0-9_.:-]+$"  # what /api/ask takes as `session` and `turn`
Conversation = Path(max_length=64, pattern=NAME, description="The conversation's id: what its page sent /api/ask as `session`.")
TurnKey = Path(max_length=64, pattern=NAME, description="The turn's id: what its page sent /api/ask as `turn`.")
NOT_FOUND = "No such conversation"
# The text one page of turns carries at most. A page of long questions ends early and never exceeds it by
# more than one turn.
PAGE_CHARS = 100_000
# Whether a turn's answer can be shown again, and why not, in fixed words the page reads.
RECORDED, PENDING, RUNNING, OFF, PRUNED, MISSING = "recorded", "pending", "running", "off", "pruned", "missing"


def _kept() -> conversation_store.ConversationStore | None:
    """The store of conversations, or None where the answering agent keeps none (`ANSWERING_HISTORY_TURNS=0`)."""
    return conversation_store.current() if conversation.policy(AGENT).turns else None


def _turn(turn: conversation_store.Turn) -> dict:
    """A turn as a conversation's page lists it: no rows, its plan in a line, and what was said instead of an
    answer (an error, a refusal, a request for a choice or inputs)."""
    return {"key": turn.key, "seq": turn.seq, "asked_at": turn.asked_at, "domain": turn.domain,
            "question": turn.question, "status": turn.status, "outcome": turn.outcome, "row_count": turn.row_count,
            "plan": conversation.plan_line(turn.plan) if turn.plan else None, "continued": turn.continued,
            "said": turn.answer}


@router.get("")
def list_conversations(domain: str | None = Query(default=None, max_length=180, description="Only those with a question asked of this domain."),
                       q: str | None = Query(default=None, max_length=200, description="Text that one of a conversation's questions holds."),
                       limit: int = Query(default=30, ge=1, le=conversation_store.LIST_MAX),
                       cursor: str | None = Query(default=None, max_length=200), user=Depends(current_user)):
    """A page of the caller's conversations with the answering agent, the one added to last first:
    {items, next, total}. Each is called by the start of its first question. Pass `next` back as `cursor`
    for the page after. A deployment that keeps no conversations (ANSWERING_HISTORY_TURNS=0) lists none."""
    kept = _kept()
    if kept is None:
        return {"items": [], "next": None, "total": 0}
    items, following, total = kept.listed(user["name"], AGENT, limit=limit, domain=domain or None,
                                          q=(q or "").strip() or None, cursor=cursor)
    return {"items": [asdict(item) for item in items], "next": following, "total": total}


@router.get("/{conversation_id}")
def read_conversation(conversation_id: str = Conversation,
                      limit: int = Query(default=20, ge=1, le=conversation_store.PAGE_MAX),
                      before: int | None = Query(default=None, ge=1, description="The `seq` of the earliest turn already read."),
                      user=Depends(current_user)):
    """One of the caller's conversations with its latest turns, oldest first: at most `limit` of them, fewer
    when their questions are long. `before` reads the turns ahead of one already read, and `total` is how
    many the conversation keeps. A turn here has no rows: its answer is read from its run (`/turns/{key}`).
    Someone else's conversation, like one that never was, is 404."""
    kept = _kept()
    found, turns, total = kept.read(user["name"], AGENT, conversation_id, limit=limit, before=before) if kept else (None, [], 0)
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    shown, size = [], 0
    for turn in reversed(turns):
        one = _turn(turn)
        size += sum(len(one[part] or "") for part in ("question", "said", "plan"))
        if shown and size > PAGE_CHARS:
            break
        shown.append(one)
    return {**asdict(found), "total": total, "turns": shown[::-1]}


@router.get("/{conversation_id}/turns/{key}")
def read_answer(conversation_id: str = Conversation, key: str = TurnKey, user=Depends(current_user)):
    """The answer the caller was shown for one turn of their conversation, as its run recorded it.

    `state` is `recorded` when there is one: `answer` then has the shape /api/ask returned (its rows are
    those the run kept, `rows_kept` of `row_count`, and its `query` the plan the turn keeps), `asked` the
    settings of that attempt, for asking it again, and `answered_at` when. The answer's `trust` is worked out now, from the published catalog as it
    stands, not as it stood then. Otherwise `state` says why there is none: `pending` (the turn was stopped
    or failed before it was answered), `running` (it is being answered now), `off` (the deployment keeps no
    run content), `pruned` (the content is past its retention) or `missing` (the record cannot be read).
    The turn itself is returned in every case."""
    kept = _kept()
    turn = kept.get(user["name"], AGENT, conversation_id, key) if kept else None
    if turn is None:
        raise HTTPException(404, NOT_FOUND)
    out = {"turn": _turn(turn), "state": PENDING}
    if turn.status == conversation_store.PENDING or not turn.run_id:
        return out
    run = run_store.get(turn.run_id, include_session=False)
    # The run a turn names is shown only as the caller's own answer to this conversation: anything else is
    # neither shown nor said to exist.
    if run is None or run["author"] != user["name"] or run["agent"] != AGENT or run["session_id"] != conversation_id:
        return out | {"state": MISSING}
    if run["status"] == "running":
        return out | {"state": RUNNING}
    recorded = runlog.recorded_answer(run)
    if recorded is None:
        return out | {"state": run["content_state"] if run["content_state"] in (OFF, PRUNED) else MISSING}
    if recorded["turn"] != key:
        return out | {"state": MISSING}
    answer, asked = recorded["answer"], recorded["asked"]
    answer.update(question=asked["question"] or turn.question, run_id=run["id"])
    if turn.plan:
        answer["query"] = turn.plan  # as it was planned, before anything adjusted for that answer alone
    shown = ((run["meta"] or {}).get("facts") or {}).get("conversation")
    if isinstance(shown, dict):
        answer["conversation"] = shown
    if not answer.get("error"):
        # What the answer rests on, as the published catalog has each definition today.
        trusted = trust.of_answer({"steps": answer["steps"], "query": turn.plan, "columns": answer["columns"]},
                                  store.published_model())
        if trusted:
            answer["trust"] = trusted
    return out | {"state": RECORDED, "answer": answer, "asked": asked, "answered_at": run["started_at"]}


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: str = Conversation, user=Depends(current_user)):
    """Delete one of the caller's conversations with its turns. The runs of its turns are the deployment's
    record of what was asked and stay as long as their retention says."""
    kept = _kept()
    if kept is None or not kept.delete(user["name"], AGENT, conversation_id):
        raise HTTPException(404, NOT_FOUND)
    return {"deleted": conversation_id}
