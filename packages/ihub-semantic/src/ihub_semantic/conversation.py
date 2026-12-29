"""What an agent is shown of a conversation when a follow-up question arrives.

`window` is the whole policy, and it is deliberately plain: the latest turns whole, a few before them as short
excerpts, the rest counted as left out, all within the agent's `HistoryBudget`. Summaries or a memory would
replace `window` and nothing around it.

Text is cut at a word and says how much of it is shown. A plan is never cut part way: it is shown whole, then
as a line naming what it used, then not at all.

`open` ties one turn to its stored conversation (`conversation_store`): what was asked before it, and where
to keep what comes of it. A conversation that cannot be read or written costs the follow-up its context,
never the answer.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import json
import logging
import re

from . import ai, conversation_store
from .budgets import HistoryBudget
from .conversation_store import PENDING, Reserved, Turn

logger = logging.getLogger(__name__)

# Turns before the whole ones that may be shown as excerpts, and about how large an excerpt of one text is.
EXCERPTS = 6
EXCERPT_TOKENS = 60
# What a typed query carries for the trace of its own answer: not part of what was asked for.
TRACE_KEYS = ("resolved_from", "overridden")
NO_REPLY = "(no reply)"


@dataclass(frozen=True)
class Unit:
    """One earlier turn as its agent would show it: the question, and what came of it from the fullest
    rendering to the briefest. `prose` says the answer is text that may be cut at a word; a plan is not."""
    question: str
    answers: tuple[str, ...] = ("",)
    prose: bool = True


@dataclass(frozen=True)
class Shown:
    question: str
    answer: str
    form: str  # whole, shortened or excerpt
    tokens: int


@dataclass(frozen=True)
class Window:
    """The turns to show, oldest first. `omitted` counts earlier turns that are not shown in any form."""
    shown: tuple[Shown, ...] = ()
    omitted: int = 0
    tokens: int = 0

    @property
    def sent(self) -> int:
        return len(self.shown)

    @property
    def shortened(self) -> int:
        return sum(s.form != "whole" for s in self.shown)

    def counts(self) -> dict:
        return {"sent": self.sent, "shortened": self.shortened, "omitted": self.omitted, "tokens": self.tokens}


def policy(agent: str) -> HistoryBudget:
    """The history budget of `agent` (assistant or answering): the deployment's, or the environment's."""
    return getattr(ai.current(), f"{agent}_history") or HistoryBudget.from_env(agent.upper())


def shorten(text: str, tokens: int, measure: Callable[[str], int]) -> str:
    """`text` within `tokens`: whole when it fits, otherwise its start up to a word, saying how much is shown."""
    if not text or tokens <= 0:
        return ""
    if measure(text) <= tokens:
        return text
    total, keep = len(text), min(len(text), tokens * 16)
    for _ in range(4):
        piece = text[:keep]
        if keep < total and (at := re.search(r"\s+\S*$", piece)) and at.start() > keep // 2:
            piece = piece[:at.start()]
        cut = f"{piece.rstrip()} … (the first {len(piece.rstrip()):,} of {total:,} characters)"
        used = measure(cut)
        if used <= tokens:
            return cut
        keep = int(len(piece) * tokens / used * 0.9)
        if keep < 8:
            break
    return ""


def _fitted(unit: Unit, tokens: int, measure) -> Shown:
    """The fullest rendering of the turn within `tokens`."""
    asked = measure(unit.question)
    for n, answer in enumerate(unit.answers):
        size = asked + measure(answer)
        if size <= tokens:
            return Shown(unit.question, answer, "shortened" if n else "whole", size)
    # Nothing fits whole. The question is what a follow-up refers to: it keeps up to half the room.
    question = unit.question if asked <= tokens // 2 else shorten(unit.question, tokens // 2, measure)
    asked = measure(question)
    answer = shorten(unit.answers[0], tokens - asked, measure) if unit.prose and unit.answers else ""
    return Shown(question, answer, "shortened", asked + measure(answer))


def _excerpt(unit: Unit, measure) -> Shown:
    question = shorten(unit.question, EXCERPT_TOKENS, measure)
    answer = shorten(unit.answers[0], EXCERPT_TOKENS, measure) if unit.prose and unit.answers else ""
    return Shown(question, answer, "excerpt", measure(question) + measure(answer))


def window(units: Sequence[Unit], budget: HistoryBudget, measure: Callable[[str], int], *, room: int | None = None,
           total: int | None = None) -> Window:
    """What to show of the earlier turns `units` (oldest first) with the next question.

    The latest `budget.turns` are shown whole, each within `budget.turn_tokens`; up to `EXCERPTS` before them as
    excerpts; all within `budget.tokens`, and within `room` when the request has less left than that. Newer
    turns are kept before older ones. `total` is how many earlier turns there are when `units` holds only the
    latest of them."""
    limit = budget.tokens if room is None else max(0, min(budget.tokens, room))
    total = max(total or 0, len(units))
    shown: list[Shown] = []
    used, at = 0, len(units)
    if budget.turns:
        while at > 0 and len(shown) < budget.turns:
            entry = _fitted(units[at - 1], budget.turn_tokens, measure)
            if not entry.tokens or used + entry.tokens > limit:
                break
            shown.append(entry)
            used += entry.tokens
            at -= 1
        for _ in range(EXCERPTS):
            if at <= 0:
                break
            entry = _excerpt(units[at - 1], measure)
            if not entry.tokens or used + entry.tokens > limit:
                break
            shown.append(entry)
            used += entry.tokens
            at -= 1
    return Window(tuple(reversed(shown)), total - len(shown), used)


# ---------------------------------------------------------------- the modeling assistant: messages

def units_of(messages: Sequence[dict]) -> list[Unit]:
    """Group messages into turns: a user message and the assistant messages after it. A list that does not
    alternate still groups: an unanswered question is a turn, and so are replies with no question before them."""
    units: list[Unit] = []
    question, replies = None, []

    def close():
        if question is not None or replies:
            units.append(Unit(question or "", ("\n\n".join(replies),)))
    for message in messages:
        if message["role"] == "user":
            close()
            question, replies = message["content"], []
        else:
            replies.append(message["content"])
    close()
    return units


def messages_of(turns: Sequence[Turn]) -> list[dict]:
    """Stored assistant turns as the messages they were. A question with no reply says so: its run failed,
    or is still running."""
    out = []
    for turn in turns:
        out += [{"role": "user", "content": turn.question}, {"role": "assistant", "content": turn.answer or NO_REPLY}]
    return out


# ---------------------------------------------------------------- the answering agent: plans

def compact_plan(query) -> dict:
    """A typed query as it was asked for: without defaults and without what the planner noted for its trace.
    A count without groups stays (`"count": {}`): it is what says the turn counted rows."""
    data = query.model_dump(exclude_defaults=True) if hasattr(query, "model_dump") else dict(query)

    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if k not in TRACE_KEYS
                    and (v not in (None, [], {}) or (k == "count" and v == {}))}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value
    kind = getattr(query, "type", None) or data.get("type") or ("metric" if "metrics" in data else "rows")
    return {"type": kind, **{k: v for k, v in clean(data).items() if k != "type"}}


def plan_line(plan: dict) -> str:
    """One line naming what a plan used, for when the plan itself does not fit."""
    def fields(filters):
        return ", ".join(dict.fromkeys(f.get("field", "") for f in filters or [] if isinstance(f, dict)))
    if plan.get("type") == "verified":
        return f"the approved query {plan.get('query')}"
    if plan.get("type") == "metric":
        parts = ["metric " + ", ".join(m.get("metric", "") if isinstance(m, dict) else str(m) for m in plan.get("metrics") or [])]
        if plan.get("dimensions"):
            parts.append("by " + ", ".join(d.get("field", "") if isinstance(d, dict) else str(d) for d in plan["dimensions"]))
    else:
        parts = [f"rows of {plan.get('dataset')}"]
        if (plan.get("count") or {}).get("group_by"):
            parts.append("counted by " + ", ".join(plan["count"]["group_by"]))
        elif "count" in plan:
            parts.append("counted")
    if plan.get("filters"):
        parts.append("filtered on " + fields(plan["filters"]))
    related = [r.get("relationship", "") for key in ("related", "include") for r in plan.get(key) or [] if isinstance(r, dict)]
    if related:
        parts.append("across " + ", ".join(dict.fromkeys(related)))
    return "; ".join(parts)


OUTCOMES = {"error": "it failed", "declined": "declined: the catalog could not answer it",
            "suggestions": "the person was asked to choose an approved question",
            "inputs": "the person was asked for the approved query's inputs"}


def answered(turn: Turn) -> bool:
    """Whether an answering turn came to anything a follow-up could continue from or refer to."""
    return turn.status != PENDING and turn.outcome is not None


def answer_units(turns: Sequence[Turn]) -> list[Unit]:
    """Answering turns as the planner is shown them: the plan whole, then as one line, then the question alone."""
    units = []
    for turn in turns:
        if turn.outcome == "ok":
            outcome = "Outcome: " + (f"{turn.row_count:,} rows" if turn.row_count is not None else "answered")
        else:
            outcome = "Outcome: " + OUTCOMES.get(turn.outcome or "", "no answer")
        plan = turn.plan
        if not plan:
            answers = (outcome, "")
        elif plan.get("type") == "verified":
            answers = (f"Plan: {plan_line(plan)}\n{outcome}", outcome, "")
        else:
            whole = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
            answers = (f"Plan: {whole}\n{outcome}", f"Plan (in brief): {plan_line(plan)}\n{outcome}", "")
        units.append(Unit(turn.question, answers, prose=False))
    return units


def outcome_of(result: dict) -> str:
    """How an answer ended, as a class: what was said is kept apart from it."""
    if not result.get("error"):
        return "ok"
    if result.get("unanswerable"):
        return "declined"
    if result.get("suggestions"):
        return "suggestions"
    return "inputs" if result.get("inputs") else "error"


# ---------------------------------------------------------------- one turn of a stored conversation

@dataclass
class Thread:
    """One turn of a stored conversation. `earlier` are the latest turns asked before it, oldest first, of
    `total`. `plan` is for the code answering the turn to say what it was planned as, before anything the
    person adjusted for this answer only. `run_id` is the run answering it, which the turn names once what
    came of it is kept."""
    agent: str
    author: str
    conversation: str
    key: str
    reserved: Reserved | None = None
    earlier: list[Turn] = field(default_factory=list)
    total: int = 0
    plan: dict | None = None
    stored: bool = False
    run_id: str | None = None

    def complete(self, status: str, *, answer: str | None = None, plan: dict | None = None,
                 outcome: str | None = None, row_count: int | None = None, continued: bool | None = None) -> bool:
        """Keep what came of the turn. False when it could not be kept or a newer attempt at it has started.
        `continued` says the plan depended on the earlier turns; None leaves what an earlier attempt said."""
        if self.reserved is None:
            return False
        try:
            self.stored = conversation_store.current().finish(
                self.author, self.agent, self.conversation, self.key, self.reserved.attempt, status=status,
                answer=answer, plan=plan if plan is not None else self.plan, outcome=outcome, row_count=row_count,
                continued=continued, run_id=self.run_id)
        except Exception:
            logger.exception("A conversation turn could not be stored")
            self.stored = False
        return self.stored


def open(agent: str, session: str | None, turn: str | None, user: dict, *, question: str, domain: str | None = None,
         run_id: str | None = None, same_domain: bool = False) -> Thread | None:
    """Start the turn `turn` of the conversation `session` and read what was asked before it.

    None when the request names no turn or the agent keeps no history. `same_domain` reads only the earlier
    turns asked in `domain`. A store that cannot be reached gives a thread with nothing before it."""
    if not session or not turn:
        return None
    budget = policy(agent)
    if not budget.turns:
        return None
    thread = Thread(agent, user["name"], session, turn, run_id=run_id)
    try:
        store = conversation_store.current()
        thread.reserved = store.begin(thread.author, agent, session, turn, question=question, domain=domain, run_id=run_id)
        thread.earlier, thread.total = store.earlier(thread.author, agent, session, turn, limit=budget.turns + EXCERPTS,
                                                     domain=domain if same_domain else None)
    except Exception:
        logger.exception("A conversation could not be read")
    return thread


def stored_turn(agent: str, session: str | None, turn: str | None, user: dict) -> Turn | None:
    """The person's turn `turn` of the conversation `session` as it is stored. None when there is none, the
    agent keeps no history or the store cannot be reached: the caller goes on without it."""
    if not session or not turn or not policy(agent).turns:
        return None
    try:
        return conversation_store.current().get(user["name"], agent, session, turn)
    except Exception:
        logger.exception("A conversation turn could not be read")
        return None
