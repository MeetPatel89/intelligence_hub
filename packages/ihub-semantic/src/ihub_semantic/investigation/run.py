"""Run an investigation: send its plan, make the reads the chat model asks for, and check what the answer cites.

The model decides what to read next and this module decides whether it may. A read is made when the plan allows it,
when it is allowed still (`may`, asked again at each call), when it names a definition of the published catalog the
plan was made from, and while reads are left. Any other call is answered with the reason and reads nothing. Every
call counts, so a run makes at most `InvestigationBudget.reads` of them whatever a file or the model asks for.

A statement is verified when each id it cites names something this run was given or read in full
(`evidence.Item.covers`). That says where the statement comes from. It does not say that the statement follows from
it, and wherever an answer is shown the page says so.

`run` returns what came of it however it ended: an answer, or the reason there is none, beside what the app itself
found open. It raises nothing for a provider's failure, a limit or a person's Stop.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
import json
import logging
import math
from time import monotonic

from ihub_core import ChatRequest, Message, ProviderError, ToolCall

from .. import accounting, ai, progress, runlog, tracing
from ..budgets import BudgetStop, RunBudget
from ..model import Model
from . import evidence, gaps, tools
from .evidence import Item
from .gaps import Gap
from .plan import MARGIN, Plan, said

logger = logging.getLogger(__name__)

# The part of its time in which a run may still read. The rest is for writing the answer.
READING = .7
# What is kept of an answer: far more than is asked for, so that nothing a model writes fills a store.
STATEMENTS, STATEMENT_CHARS = 40, 600
POINTS, POINT_CHARS = 20, 300
CITES, ID_CHARS = 40, 200
# An answer that is not in the form asked for is one statement, shown up to here.
UNFORMED_CHARS = 4_000
# Open points one read tells the model of, and calls a run keeps a record of.
OPEN_TOLD, CALLS_KEPT = 5, 20
CLOSING = ("This is the last step of this run, so do not call a tool. Answer the question now from the definitions you have, as "
           "the one JSON object described above.")
# Why a read was refused, as its person is shown it, and beside that what the model is told to do about it.
UNPUBLISHED, NO_ROOM = "There is no published definition with this id.", "It does not fit in the room that is left."
HAD = "The run has this already."
THEN = {UNPUBLISHED: "Write an id exactly as it is given to you.", NO_ROOM: "Answer from what you have."}


@dataclass(frozen=True)
class Statement:
    """One thing the answer says and the ids it says it rests on. `missing` are those the run did not have, and it is
    `verified` when it cites something and the run had all of it."""
    text: str
    cites: tuple[str, ...]
    missing: tuple[str, ...]
    verified: bool


@dataclass(frozen=True)
class Point:
    """Something left open. `kind` says what the app found (`gaps.Gap.kind`), or is `model` for what the chat model
    says is open. `role` is who can settle it."""
    text: str
    about: str
    label: str
    kind: str
    role: str


@dataclass(frozen=True)
class Call:
    """One call the chat model made: what it asked for and whether it was read. Not what came back."""
    tool: str
    id: str
    label: str
    status: str
    reason: str
    ms: int


@dataclass(frozen=True)
class Outcome:
    """What came of a run. `status` is `ok`, or `unanswered` when the model stated nothing, `limit`, `stopped` or
    `error`, and those have a `reason` to show. `read` is what it read beside what the plan gave it."""
    status: str
    reason: str = ""
    statements: tuple[Statement, ...] = ()
    points: tuple[Point, ...] = ()
    calls: tuple[Call, ...] = ()
    read: tuple[Item, ...] = ()
    usage: Mapping | None = None


def run(plan: Plan, model: Model, question: str, may: Callable[[str], bool], *, user: Mapping, run_id: str | None = None) -> Outcome:
    """Answer `question` with a plan that nothing blocks. `model` is the catalog the plan was made from, and `may`
    says whether a read of `tools.READS` is allowed to this person at this moment."""
    own = ai.current().budget or RunBudget.from_env()
    limits = replace(own, max_seconds=min(own.max_seconds or math.inf, plan.budget.seconds))
    kind, _, name = plan.asked.ref.partition(":")
    domain = (model.get(kind, name) or {}).get("domain")
    given = {"text": question, "ref": plan.asked.ref, "label": plan.label,
             "files": {"name": plan.asked.repository, "id": plan.snapshot.commit, "names": [one.path for one in plan.files]}}
    with (accounting.run("investigation", author=user["name"], domain=domain, run_id=run_id, limits=limits) as meter,
          runlog.record("investigation", meter, user=user, domain=domain, input=given, reasoning=False) as record):
        exchange = _Exchange(plan, model, question, may, meter)
        status, reason, text = "ok", "", ""
        try:
            text = exchange.answer()
        except BudgetStop as stop:
            status, reason, meter.stop_reason = "stopped" if stop.reason == "stopped" else "limit", str(stop), stop.reason
            record.fail(stop)
        except ProviderError as error:
            status, reason, meter.stop_reason = "error", ai.failure(error), "provider_error"
            record.fail(error)
            logger.warning("The chat model failed during an investigation", exc_info=True)
        statements, points = exchange.checked(text)
        if status == "ok" and not statements:
            status, reason = "unanswered", "The chat model did not answer the question."
        used = meter.summary()
        outcome = Outcome(status, reason, statements, points, tuple(exchange.calls), tuple(exchange.read), {
            "model_calls": used["model_calls"], "tokens": used["execution_tokens"], "cost_micro_usd": used["cost_micro_usd"],
            "ms": round(used["duration_ms"])})
        record.finish(status, {"statements": [{"text": one.text, "names": one.cites, "verified": one.verified} for one in statements],
                               "open_points": [{"text": one.text, "ref": one.about, "kind": one.kind} for one in points]},
                      statements=len(statements), verified=sum(one.verified for one in statements), open_points=len(points),
                      reads=len(exchange.read))
    return outcome


class _Exchange:
    """The talk with the chat model of one run, and what the run has read so far."""

    def __init__(self, plan: Plan, model: Model, question: str, may: Callable[[str], bool], meter: accounting.TokenAccountant):
        self.plan, self.model, self.question, self.may, self.meter = plan, model, question, may, meter
        self.left = min(plan.budget.reads, meter.limits.max_tool_calls) if plan.specs else 0
        self.read: list[Item] = []
        self.told: list[str] = []
        self.gaps: list[Gap] = list(plan.gaps)
        self.calls: list[Call] = []

    # ------------------------------------------------------------ asking

    def answer(self) -> str:
        """What the model writes in the end, or nothing when it wrote no answer. Each reply that calls a tool uses up
        a read, so there are at most two requests more than reads: for the answer, and one more try at it."""
        messages = list(self.plan.request(self.question).messages)
        while True:
            last = self._last(messages)
            reply = self._ask(self._closing(messages) if last else ChatRequest(tuple(messages), self.plan.specs), last)
            if reply.text.strip() and (last or not reply.tool_calls):
                return reply.text
            if last or not reply.tool_calls:
                break
            progress.thought(reply.text, "note")
            messages.append(reply)  # as returned: its provider data carries the calls and any reasoning forward
            messages += [Message.from_text("tool", self._call(call), tool_call_id=call.id) for call in reply.tool_calls]
        # Asked for an answer, it wrote none or called a tool. Once more, with no tool to call.
        if self.meter.model_calls >= self.meter.limits.max_model_calls:
            return ""
        return self._ask(self._afresh(), True).text

    def _ask(self, request: ChatRequest, last: bool) -> Message:
        progress.check()
        with tracing.span("Writing the answer" if last else "Thinking", kind="model"):
            reply = self.meter.complete(request).message
        for thought in reply.reasoning:
            progress.thought(thought, "reasoning")
        return reply

    def _last(self, messages: list[Message]) -> bool:
        """Whether the next reply has to be the answer: no read, call or time is left for more, or what was said so
        far, with the reasoning that has to be sent back, has filled what the model takes."""
        meter = self.meter
        return (self.left == 0 or meter.model_calls >= meter.limits.max_model_calls - 1
                or monotonic() - meter.started > READING * meter.limits.max_seconds or not self._fits(ChatRequest(tuple(messages), self.plan.specs)))

    def _free(self, request: ChatRequest) -> int:
        """How many tokens the model takes beside this request."""
        return self.meter.limits.capacity(self.meter.profile, tools=bool(request.tools)) - self.meter.estimate(request).tokens

    def _fits(self, request: ChatRequest) -> bool:
        return self._free(request) >= 0

    def _afresh(self) -> ChatRequest:
        """The question once more with everything that was read, and without the talk that led to it."""
        return self.plan.request(self.question, read=self.told, tools=False)

    def _closing(self, messages: list[Message]) -> ChatRequest:
        """The request the answer comes back from."""
        if not self.plan.specs:
            return self._afresh()
        role = "system" if ai.current().chat.capabilities.system_prompt else "user"
        request = ChatRequest((*messages, Message.from_text(role, CLOSING)), self.plan.specs, tool_choice="none")
        return request if self._fits(request) else self._afresh()

    # ------------------------------------------------------------ reading

    def _call(self, call: ToolCall) -> str:
        """Make one call the model asked for, or refuse it, and answer with what the model is told of it."""
        progress.check()
        self.meter.check_execution()
        read = next((one.read for one in self.plan.allowed if tools.READS[one.read].tool == call.name), None)
        ref, began = _asked_id(call), monotonic()
        refused = self._refusal(read, ref)
        label = evidence.label(self.model, ref) if not refused else ""
        self.left = max(0, self.left - 1)
        with tracing.span("Reading a definition" if read != "lineage" else "Reading what a definition rests on", shown=label or ref,
                          kind="tool", tool=call.name if read else "unknown") as step:
            if refused:
                step["error"] = refused
                told = _json({"error": refused, **self._after(refused)})
            else:
                told = self._made(read, ref)
                if not told:
                    step["error"] = refused = NO_ROOM
                    told = _json({"error": refused, **self._after(refused)})
            tracing.attach(call_id=call.id, arguments={"id": ref}, result=told)
        if len(self.calls) < CALLS_KEPT:
            self.calls.append(Call(call.name[:ID_CHARS], ref, label, "refused" if refused else "read", refused, round((monotonic() - began) * 1000)))
        return told

    def _refusal(self, read: str | None, ref: str) -> str:
        """Why a call is not made, or nothing when it may be."""
        if read is None:
            return "This run has no tool of that name."
        if self.left == 0:
            return "No reads are left."
        if not self.may(read):
            return "This read is no longer allowed."
        if not evidence.published(self.model, ref):
            return UNPUBLISHED
        id_ = evidence.LINEAGE + ref if read == "lineage" else ref
        if any(item.id == id_ for item in self.read) or any(item.id == id_ and not item.partly for item in self.plan.evidence):
            return HAD
        return ""

    def _made(self, read: str, ref: str) -> str:
        """Read a definition as whole as one result may be, and keep it as evidence. Nothing when not even the start
        of it fits. What is read can always be sent with the question once more (`_afresh`), so a run that has read
        can answer."""
        room = limit = min(self.meter.limits.tool_result_bytes, int(self._free(self._afresh()) / MARGIN * 3))
        told_in = evidence.lineage if read == "lineage" else partial(evidence.definition, states={})
        while True:
            item = told_in(self.model, ref, room)
            opened = [gap for gap in gaps.found(self.model, [item]) if gap not in self.gaps]
            told = self._result(read, item, opened)
            size = len(told.encode("utf-8"))
            if size <= limit:
                break
            if room <= evidence.SMALLEST:
                return ""
            room = max(evidence.SMALLEST, room * limit // size - 1)
        self.read.append(item)
        self.told.append(told)
        self.gaps += opened
        return told

    def _result(self, read: str, item: Item, opened: list[Gap]) -> str:
        values = ai.current().answer_summary
        after = {"open": [said(gap, values) for gap in opened[:OPEN_TOLD]]} if opened else {}
        return f'{{"{read}":{item.text},{_json(after | self._after())[1:]}'

    def _after(self, refused: str = "") -> dict:
        then = THEN.get(refused) if self.left else "That was the last read. Answer now."
        return {"reads_left": self.left} | ({"then": then} if then else {})

    # ------------------------------------------------------------ checking

    def checked(self, text: str) -> tuple[tuple[Statement, ...], tuple[Point, ...]]:
        """The answer's statements, each compared with what the run had, and what is open: what the app found first,
        then what the model says."""
        items = [*self.plan.evidence, *self.read]
        had = {ref for item in items for ref in item.covers}
        given = {item.id for item in items}
        written, open_ = _written(text)
        statements = tuple(Statement(said_, cites, missing := tuple(ref for ref in cites if ref not in had), bool(cites) and not missing)
                           for said_, cites in written)
        points = [Point(gap.text, gap.about, gap.label, gap.kind, gap.role) for gap in dict.fromkeys(self.gaps)]
        for said_, about in open_:
            # What it is about is shown when it is something of this run. A model's own word for it is not.
            known = about.partition("/")[0] in given and evidence.published(self.model, about)
            points.append(Point(said_, about if known else "", evidence.label(self.model, about) if known else "", "model", "business_owner"))
        return statements, tuple(points)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _asked_id(call: ToolCall) -> str:
    """The id a call names, or nothing where it names none."""
    try:
        return _id(call.parse_arguments().get("id"))
    except (ValueError, TypeError):
        return ""


def _text(value) -> str:
    """Text the model wrote, without what no page or database takes: half a character, which JSON can write, and NUL."""
    return value.encode("utf-8", "ignore").decode().replace("\0", "") if isinstance(value, str) else ""


def _id(value) -> str:
    """An id as the model wrote it, without the spaces and quotes around it. It is never read as another id."""
    return _text(value).strip().strip("`\"'").strip()[:ID_CHARS]


def _cut(value, chars: int) -> str:
    text = " ".join(_text(value).split())
    return text if len(text) <= chars else text[:chars - 1] + "…"


def _written(text: str) -> tuple[list[tuple[str, tuple[str, ...]]], list[tuple[str, str]]]:
    """What the model wrote: statements with the ids they cite, and open points with the id each is about. Text that
    is not the JSON object asked for is one statement that cites nothing."""
    text = (text or "").strip()
    if not text:
        return [], []
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1]):
        try:
            found = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(found, dict) and isinstance(found.get("statements"), list):
            return _statements(found["statements"]), _points(found.get("open_points"))
    return [(_cut(text, UNFORMED_CHARS), ())], []


def _statements(found: list) -> list[tuple[str, tuple[str, ...]]]:
    out = []
    for one in found:
        one = one if isinstance(one, dict) else {"text": one}
        cites = one.get("cites")
        cites = cites if isinstance(cites, list) else [cites]
        if text := _cut(one.get("text"), STATEMENT_CHARS):
            out.append((text, tuple(dict.fromkeys(filter(None, map(_id, cites))))[:CITES]))
    return out[:STATEMENTS]


def _points(found) -> list[tuple[str, str]]:
    out = []
    for one in found if isinstance(found, list) else []:
        one = one if isinstance(one, dict) else {"text": one}
        if text := _cut(one.get("text"), POINT_CHARS):
            out.append((text, _id(one.get("about"))))
    return list(dict.fromkeys(out))[:POINTS]
