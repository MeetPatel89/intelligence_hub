"""What an answer's rows say: a few sentences, what the catalog knows about them and what to ask next.

The summary is written by the chat model, which is not given the rows. It is given the question, how it was
answered, a profile of the result (`frames.profile`) and the catalog's account of the datasets involved, and
it may ask typed questions of the rows through one tool, `query_result` (`frames.run`). A result small
enough to read at a glance is shown whole, since its summary is the result.

The rows are the ones the answer returned. When an answer stopped at its limit, one statement asks the source
how many rows there are (`compiler.compile_total`), within the source's time limit, and the model is told the
rows are the first of that many, or of a number nobody counted. Nothing else is read from the source.

Everything the model is shown is bounded whatever the result's size: the profile and the catalog section are
fitted to a budget in whole lines, a query returns at most `frames.QUERY_ROWS` rows within the run's tool
result limit, and a summary takes at most `MODEL_CALLS` model calls and `QUERIES` queries.

A summary never costs the answer. `summarize` returns what was written, or why nothing was (`status`), and
raises nothing for a provider failure, a limit of the run or a person's Stop.
"""
from __future__ import annotations

from datetime import date
import json
import logging

from pydantic import ValidationError

from ihub_core import ChatRequest, Message, ProviderError, ToolSpec

from . import accounting, ai, frames, progress, refs, tracing
from .budgets import BudgetStop
from .compiler import PlanError, compile_total, metric_home
from .db import QueryRejected, run_source_query
from .model import Model
from .semantic_query import MetricQuery, RowsQuery, parse_query

logger = logging.getLogger(__name__)

# The most model calls and queries of the rows one summary takes.
MODEL_CALLS = 4
QUERIES = 6
# The most the profile (characters) and the catalog section (tokens) take of the prompt.
PROFILE_CHARS = 6000
CATALOG_TOKENS = 2500
# Datasets named to the catalog section: the ones the answer used, then those one relationship away.
DATASETS_TOLD = 50
STEPS_TOLD = 20
NOTES_TOLD = 6
LINE_CHARS = 300
SUMMARY_CHARS = 1500
# Kept of a query's size for what is added to its output: how many queries are left.
NOTE_BYTES = 120

SYSTEM = (
    "You write the short summary a person reads above the result table of a business question they asked of a "
    "data catalog. You are not given the rows. You are given what the result holds, column by column, and a "
    "tool, query_result, that answers typed questions of those rows with filters, groups and measures. Use it "
    "for a figure worth telling that the profile does not give. A few queries are enough, and a result shown "
    "whole needs none.\n"
    "Rules:\n"
    "- Every figure you write comes from the profile, the result shown whole or a query's output. Never "
    "estimate or round a figure into a different one.\n"
    "- The rows are the ones the answer returned. When the basis says they are not all of them, say that what "
    "you describe is the first rows returned, give the counted total when there is one, and do not describe "
    "the whole from a part.\n"
    "- Say what the data shows, not why. No causes, advice or judgements the rows do not show.\n"
    "- Name columns by their business labels, not their keys. Write plainly for a business reader, with no "
    "preamble and no mention of profiles, queries or tools.\n"
    "Finish with a JSON object only: {\"summary\": str, \"highlights\": [str], \"context\": [str], "
    "\"follow_ups\": [str]}. summary is two to four sentences that answer the question from the result. "
    "highlights are up to five short findings, each with its figure. context is up to three things from the "
    "catalog section that help read this result rightly: what a metric or field it used means, or a caveat or "
    "instruction its authors wrote; leave it empty when nothing there bears on the result. follow_ups are up "
    "to four next questions the person could ask of this dataset or of the related datasets listed, each a "
    "full question that stands on its own and uses only datasets, fields, metrics and values the catalog "
    "section lists."
)
TOOL = ToolSpec(
    "query_result",
    "Ask a question of the rows this answer returned. Keep rows with filters, group them and compute measures "
    "(count, count_distinct, sum, mean, median, min, max, std, quantile); without measures or group_by it "
    f"returns rows. At most {frames.QUERY_ROWS} rows come back. Name columns as the profile lists them.",
    frames.QUERY_PARAMETERS)


class _Unwritten(Exception):
    """The model ended without a summary to show."""


def available() -> bool:
    """Whether this deployment writes summaries: it has a chat model and has not turned them off."""
    services = ai.current()
    return services.chat is not None and services.answer_summary


def _cut(text: str, chars: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= chars else text[:chars - 1] + "…"


def basis_of(result: dict, model: Model) -> dict:
    """What the summary describes: how many `rows` the answer returned, whether they are all of them
    (`complete`) and, when the answer stopped at its limit, how many the source says there are
    (`total_rows`), or why that was not counted (`uncounted`). `summarize` adds `profiled_rows` when the
    rows returned were too many cells to frame and the first of them were read.

    An answer that returned fewer rows than its limit is complete, and so is one that is a single row by its
    shape. Otherwise one statement counts the rows. A verified query runs as it was reviewed: it is complete
    unless the source cut it."""
    rows = len(result.get("rows") or [])
    basis = {"rows": rows, "complete": not result.get("truncated"), "total_rows": None}
    try:
        query = parse_query(result["query"]) if isinstance(result.get("query"), dict) else None
    except (ValidationError, ValueError, TypeError):
        query = None
    if not isinstance(query, (RowsQuery, MetricQuery)):
        return basis
    single = (query.count is not None and not query.count.group_by) if isinstance(query, RowsQuery) else not query.dimensions
    if single or rows < query.limit:
        return basis
    with tracing.span("Counting the rows behind the limit") as step:
        try:
            counted = compile_total(query, model)
            found = run_source_query(counted["sql"], counted["params"], max_rows=1, dialect=counted["dialect"])
            total = int(found["rows"][0][0])
        except (QueryRejected, PlanError, IndexError, TypeError, ValueError) as error:
            step["error"] = _cut(str(error) or type(error).__name__, 200)
            return basis | {"complete": False, "uncounted": step["error"]}
        step.update(total=total)
    return basis | {"complete": total <= rows, "total_rows": total}


def _basis_line(basis: dict) -> str:
    rows = f"{basis['rows']:,} row{'' if basis['rows'] == 1 else 's'} returned."
    if basis["complete"]:
        line = f"{rows} They are all the rows of the answer."
    elif basis.get("total_rows") is not None:
        line = f"{rows} They are the first {basis['rows']:,} of {basis['total_rows']:,} rows the answer has, counted on the source."
    else:
        line = f"{rows} The answer has more rows than these. How many was not counted."
    if basis.get("profiled_rows") is not None:
        line += f" The profile and the queries read the first {basis['profiled_rows']:,} of the rows returned, no more."
    return line


def datasets_of(result: dict, model: Model) -> list[str]:
    """The datasets the answer's steps used, then the ones a relationship away from them, at most
    `DATASETS_TOLD`."""
    used: list[str] = []
    for step in result.get("steps") or []:
        ref = step.get("element") if isinstance(step, dict) else None
        if not isinstance(ref, str):
            continue
        kind, name, _, _ = refs.parse(ref)
        if kind == "dataset":
            used.append(name)
        elif kind == "relationship" and (rel := model.relationship(name)):
            used += [rel["from"], rel["to"]]
        elif kind == "metric" and (metric := model.get("metric", name)):
            try:
                used.append(metric_home(model, metric))
            except PlanError:
                pass
    used = [name for name in dict.fromkeys(used) if model.dataset(name)]
    near = [other for name in used for _, other in model.relationships_of(name) if model.dataset(other)]
    return list(dict.fromkeys(used + near))[:DATASETS_TOLD]


def _asked(question: str, result: dict, basis: dict, profile: str, shown: dict | None, catalog: str) -> str:
    steps = [_cut(step.get("text", ""), LINE_CHARS) for step in (result.get("steps") or []) if isinstance(step, dict)]
    lines = [f"Question: {_cut(question, 2000)}", f"Today: {date.today().isoformat()}", "", "How it was answered:"]
    lines += [f"{n}. {text}" for n, text in enumerate(steps[:STEPS_TOLD], 1)]
    if len(steps) > STEPS_TOLD:
        lines.append(f"and {len(steps) - STEPS_TOLD} more steps")
    if result.get("grain"):
        lines.append(f"Result grain: {_cut(result['grain'], LINE_CHARS)}")
    notes = [_cut(note, LINE_CHARS) for note in (result.get("notes") or []) if isinstance(note, str) and note.strip()]
    lines += [f"Note: {note}" for note in notes[:NOTES_TOLD]]
    lines += ["", f"Basis: {_basis_line(basis)}", "", "Result profile:", profile]
    if shown is not None:
        lines += ["", "The result, whole:", json.dumps(shown, ensure_ascii=False, separators=(",", ":"), default=str)]
    lines += ["", "Catalog:", catalog]
    return "\n".join(lines)


def _label(args: dict) -> str | None:
    """A query in a few words, for the person watching the summary being written."""
    try:
        measures = [f"{m.get('fn')} of {m['column']}" if isinstance(m, dict) and m.get("column") else
                    str(m.get("fn") if isinstance(m, dict) else m) for m in args.get("measures") or []]
        groups = [str(g.get("column") if isinstance(g, dict) else g) for g in args.get("group_by") or []]
        parts = [", ".join(measures) or ("count" if groups else "rows")]
        if groups:
            parts.append("by " + ", ".join(groups))
        if args.get("filters"):
            parts.append(f"with {len(args['filters'])} filter{'' if len(args['filters']) == 1 else 's'}")
        return " ".join(parts)
    except (AttributeError, KeyError, TypeError):
        return None


def _query(frame: frames.Frame, call, byte_limit: int) -> dict:
    """Answer one tool call from the frame. A call that cannot be answered says why, so the model can ask again."""
    try:
        args = call.parse_arguments()
    except (ValueError, TypeError) as error:
        args, refused = {}, str(error)
    else:
        refused = None if call.name == TOOL.name else f"There is no tool {call.name}. Use {TOOL.name}."
    with tracing.span("Querying the result", shown=_label(args), kind="tool", tool=TOOL.name) as step:
        if refused is None:
            try:
                output = frames.run(frame, args, byte_limit - NOTE_BYTES)
            except ValueError as error:
                refused = str(error)
        if refused is not None:
            output = {"error": _cut(refused, 600)}
            step["error"] = output["error"]
        else:
            step.update(rows=output["returned"])
        tracing.attach(call_id=call.id, arguments=args, result=output)
    return output


def _write(meter, messages: list, frame: frames.Frame, byte_limit: int, tools: tuple) -> tuple[str, int]:
    """Run the model until it writes: its text and how many queries it asked."""
    queries = 0
    for attempt in range(1, MODEL_CALLS + 1):
        progress.check()
        with tracing.span("Writing the summary", kind="model", attempt=attempt):
            reply = meter.complete(ChatRequest(tuple(messages), tools)).message
        for thought in reply.reasoning:
            progress.thought(thought, "reasoning")
        if not reply.tool_calls:
            return reply.text, queries
        if attempt == MODEL_CALLS:
            break
        progress.thought(reply.text, "note")
        messages.append(reply)  # as returned: its provider data carries the calls and any reasoning forward
        for call in reply.tool_calls:
            progress.check()
            meter.check_execution()
            if queries >= QUERIES:
                output = {"error": "No queries are left for this summary. Write it from what you have."}
            else:
                queries += 1
                output = _query(frame, call, byte_limit)
                left = QUERIES - queries if attempt < MODEL_CALLS - 1 else 0
                output["queries_left"] = left
                if not left:
                    output["then"] = "That was the last query. Write the summary now."
            messages.append(Message.from_text("tool", json.dumps(output, ensure_ascii=False, separators=(",", ":"), default=str),
                                              tool_call_id=call.id))
    raise _Unwritten("The model did not finish the summary within its calls.")


def read(text: str) -> dict:
    """The model's last message as `{text, highlights, context, follow_ups}`. Text that is no JSON object is
    the summary itself, with nothing beside it."""
    text = (text or "").strip()
    data = None
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1]):
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            data = value
            break
    if data is None:
        return {"text": _cut(text, SUMMARY_CHARS), "highlights": [], "context": [], "follow_ups": []}

    def lines(key: str, most: int, chars: int) -> list[str]:
        told = []
        for item in data.get(key) if isinstance(data.get(key), list) else []:
            if isinstance(item, dict):
                item = item.get("question") or item.get("text")
            if isinstance(item, str) and item.strip():
                told.append(_cut(item, chars))
        return list(dict.fromkeys(told))[:most]
    summary = data.get("summary")
    return {"text": _cut(summary, SUMMARY_CHARS) if isinstance(summary, str) else "",
            "highlights": lines("highlights", 5, LINE_CHARS), "context": lines("context", 3, LINE_CHARS),
            "follow_ups": lines("follow_ups", 4, 200)}


def _summarize(question: str, result: dict, model: Model, domain: str | None, kept: dict) -> dict:
    from .cards import planner_context
    chat = ai.current().chat
    if chat is None:
        raise _Unwritten("No chat model is configured.")
    caps = chat.capabilities
    kept["basis"] = basis = basis_of(result, model)
    frame = frames.frame_of(result.get("columns") or [], result.get("rows") or [])
    if frame.rows < frame.of:
        # A very wide and long answer is described by its first rows (`frames.MAX_CELLS`), and says so.
        basis["profiled_rows"] = frame.rows
    with accounting.run("summary", domain=domain) as meter:
        tools = (TOOL,) if caps.tools else ()
        # Each part takes a share of what the model can read, so a small context shortens the parts and
        # is never why the summary fails.
        share = max(256, meter.limits.capacity(meter.profile, tools=bool(tools)) // 4)
        byte_limit = min(meter.limits.tool_result_bytes, max(600, share * 4 // QUERIES))
        told = frames.profile(frame)
        profile = frames.profile_text(told, min(PROFILE_CHARS, share * 4))
        shown = frames.whole(frame, min(2000, byte_limit))
        named = datasets_of(result, model)
        catalog, _ = planner_context(model, domain, named, date.today().isoformat(),
                                     max_tokens=min(CATALOG_TOKENS, share), question=question)
        system, user = SYSTEM, _asked(question, result, basis, profile, shown, catalog)
        if not tools:
            system += " You have no tool here: write from the profile alone."
        tracing.attach(basis=basis, profile=told, datasets=named, shown_whole=shown is not None)
        messages = ([Message.from_text("system", system), Message.from_text("user", user)] if caps.system_prompt
                    else [Message.from_text("user", system + "\n\n" + user)])
        text, queries = _write(meter, messages, frame, byte_limit, tools)
    written = read(text)
    if not written["text"]:
        raise _Unwritten("The model returned no summary.")
    tracing.attach(summary=written)
    return {"status": "ok", **written, "basis": basis, "queries": queries}


def summarize(question: str, result: dict, model: Model, domain: str | None = None) -> dict:
    """The summary of the answer `result` to `question`, as one step of the run being recorded.

    `{status: "ok", text, highlights, context, follow_ups, basis, queries}` when it was written. Otherwise
    `status` is `stopped` (the person stopped it), `limit` (a limit of the run) or `failed`, with a
    `reason` to show, and the `basis` when it was already known."""
    kept: dict = {}

    def unwritten(status: str, reason: str) -> dict:
        return {"status": status, "reason": reason, **kept}
    try:
        with tracing.span("Summarizing the result") as step:
            summary = _summarize(question, result, model, domain, kept)
            step.update(queries=summary["queries"], follow_ups=len(summary["follow_ups"]))
            return summary
    except BudgetStop as stop:
        return unwritten("stopped" if stop.reason == "stopped" else "limit", str(stop))
    except ProviderError:
        return unwritten("failed", "The model could not be reached to write the summary.")
    except _Unwritten as error:
        return unwritten("failed", str(error))
    except Exception:
        logger.exception("An answer's summary could not be written")
        return unwritten("failed", "The summary could not be written.")
