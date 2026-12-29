"""Modeling assistant: scoped context assembly, tools, an LLM tool loop, and a deterministic offline fallback.

The assistant only ever creates proposals (in the active change set) and questions (in an owner's inbox).
It cannot accept, certify, or publish.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging
import re

from sqlalchemy.exc import DBAPIError
from ihub_core import (
    AuthenticationError, InvalidRequestError, ProviderError,
    ProviderTimeoutError, RateLimitError, ResponseFormatError, ToolSpec, UnavailableError,
)

from . import (accounting, ai, assistant_context, conversation, progress, refs, rename, retrieval, runlog, store,
               technical, tracing)
from .assistant_window import AssistantWindow, WRITE_TOOLS
from .budgets import BudgetStop, payload_bytes
from .compiler import PlanError
from .db import QueryRejected
from .describe import describe_relationship
from .diff import get_at, parse_dotted, set_at
from .extract import DraftChanged, apply_options, extract, humanize
from .model import Model, field_column
from .runtime import ask, execute_query, expected_operations
from .semantic_query import Related, RowsQuery, parse_query, schema_text
from .sources import active_source, dialect_name

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You help business owners and developers maintain a semantic catalog.
You produce proposals and questions, never final decisions.

The semantic layer describes source data in business terms, so questions can be answered without writing SQL:
- A domain is a business area. Its datasets, metrics and verified queries belong to it.
- A dataset reads one source table or view and states what one row means and which fields form its key.
- A field is a dataset column with a business label, data type, description and optional value mapping.
- A value mapping turns stored codes into business labels and synonyms.
- A relationship joins two datasets on matching columns, with an expected cardinality.
- A metric is a named aggregate over a dataset.
- A verified query is reviewed SQL that answers a stated business question.
The prompt holds the current selection with the definitions it depends on, then catalog candidates found from
the user's words and from the selection. Source tables are the physical layer the datasets read.

Rules:
- Use only datasets, fields, and values that exist in the catalog or in tool results.
  Never invent table names, columns, codes, or business definitions.
- Grain, primary keys, relationships, expected cardinality, and business definitions require confirmation
  by the owning role. Propose them with evidence and set needs_confirmation_by.
- When a decision belongs to a business owner and the current user is not one, use ask_owner instead of guessing.
- A question to an owner is read later by someone who has not seen this conversation. Ask one thing in one
  sentence. Give the background, what you measured with its figures, and what each answer leads to. Name
  datasets and fields by their labels; table and column names go in `technical`.
- Prefer existing definitions. Before proposing a new element, search for one that already means the same thing.
- Every proposal cites evidence: a tool result, a SQL span, a recorded decision, or the user's statement.
- Objects follow Apache Ossie: fields have an `expression` ({sql: portable Ossie SQL}), or a `lookup`
  ({via: [relationships], field}) that reads a field of the one row a related dataset holds; relationships have
  `from` (the many side), `to`, `from_columns` and `to_columns`. A dataset reads one table or view.
- A join whose key comes from several datasets (b.code = c.code AND a.state = c.state) is one relationship from
  one of them, which reads the others' columns as lookup fields; a calculated key (c.type = CASE ... END over
  another table) is a calculated field of that table, looked up the same way. Take the option
  parse_reference_query offers for it, which stages everything in order. Never split such a join into
  relationships on part of its key: each would match rows the join does not. With no option, the finding names
  the key to declare first; other logic that needs several tables stays in a verified query.
- Respect recorded decisions and rejections; if you think one should be revisited, say so and explain why.
- To answer data questions use run_query with a typed semantic query; never write SQL. A related dataset can
  keep rows that have a match (related, exists: true), that have none (exists: false), or add its columns (include).
When authoring from trusted SQL, follow this order:
1. Identify the domain. If it is missing, ask its name and propose a domain with an id and label.
2. Extract the query and propose draft datasets for its source tables.
3. Confirm what one row means and which fields form its primary key.
4. Reconcile coded values with the domain's value mappings.
5. Review relationships, match conditions and their effects on row counts.
6. Save the SQL and its question as a reference query in the active domain.
7. Verify the modeled answer against the trusted query.
Use the current Query workbench section when the user refers to their SQL or a finding. A query written in the
user's message is read the same way, and its tables' definitions are in the "Named in your SQL" sections.
Use parse_reference_query to inspect it, then apply_extraction_option to stage the options you choose, the ones
that belong together in one call. Its result lists the options that remain, so parse again only when the SQL changes.
Answer concisely in plain business language. Mention which proposals or questions you created."""


# ---------------------------------------------------------------- context assembly

def build_context(selection: dict | None, cs_id: str | None, model: Model, user: dict,
                  messages: list[dict] | None = None, workbench: dict | None = None,
                  earlier_turns: int | None = None) -> dict:
    with accounting.run("assistant_context", author=user["name"], domain=(selection or {}).get("domain") or model.default_domain()) as account:
        return assistant_context.build(selection, cs_id, model, user, system=SYSTEM_PROMPT, tools=TOOL_SPECS,
                                       messages=messages, workbench=workbench, accountant=account,
                                       earlier_turns=earlier_turns)


# ---------------------------------------------------------------- tools

OFFSET = {"type": "integer", "minimum": 0, "description": "Start at next_offset to read the next page."}

TOOL_SPECS = tuple(ToolSpec(**spec) for spec in [
    {"name": "search_catalog", "description": "Search datasets, fields, relationships, metrics, value mappings, verified queries and source tables.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"},
         "domain": {"type": "string"}, "kinds": {"type": "array", "items": {"type": "string"}}},
                    "required": ["query"]}},
    {"name": "get_element", "description": "Get a catalog element definition (draft state).",
     "parameters": {"type": "object", "properties": {"kind": {"type": "string"}, "name": {"type": "string"},
         "ref": {"type": "string", "description": "Stable reference, e.g. dataset:licenses/fields/status"}}}},
    {"name": "sample_values", "description": "Read up to 50 distinct values of a known column or field.",
     "parameters": {"type": "object", "properties": {"table": {"type": "string"}, "dataset": {"type": "string"},
         "column": {"type": "string"}, "n": {"type": "integer", "minimum": 1, "maximum": 50}}, "required": ["column"]}},
    {"name": "profile_column", "description": "Profile a column of a source table or a field of a dataset.",
     "parameters": {"type": "object", "properties": {"table": {"type": "string"}, "dataset": {"type": "string"},
                                                     "column": {"type": "string"}}, "required": ["column"]}},
    {"name": "check_cardinality", "description": "Measure match rate and cardinality between two datasets.",
     "parameters": {"type": "object", "properties": {
         "dataset": {"type": "string"}, "target": {"type": "string"},
         "match": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}},
         "required": ["dataset", "target", "match"]}},
    {"name": "list_source_tables", "description": "Find source tables by part of a table or column name, with row counts and mapped datasets. Without query it lists tables by name; total counts the matches, and a large schema needs query rather than paging through it. matched_columns names columns that matched. row_count_estimated marks a count read from database statistics, which can lag recent changes.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "offset": OFFSET}}},
    {"name": "describe_table", "description": "Get one source table's columns, primary key and foreign key references.",
     "parameters": {"type": "object", "properties": {"table": {"type": "string"}, "offset": OFFSET}, "required": ["table"]}},
    {"name": "parse_reference_query", "description": "Inspect a query's findings, each with its number (id) and numbered options. Defaults to the workbench SQL, dialect and question, or to the query in the user's message.",
     "parameters": {"type": "object", "properties": {"sql": {"type": "string"},
                                                     "dialect": {"type": "string", "description": "Leave out to read the query in the source's dialect."},
                                                     "question": {"type": "string"}, "offset": OFFSET,
                                                     "title": {"type": "string", "description": "Return only findings with this exact title."}}}},
    {"name": "apply_extraction_option",
     "description": "Stage options of findings parse_reference_query numbered in this turn, as pending proposals "
                    "for review: one (finding_id, option_index), or several of different findings at once (options). "
                    "All are staged or none. The result names what was staged and lists the findings that still "
                    "have options: one that changed has a new number.",
     "parameters": {"type": "object", "properties": {"finding_id": {"type": "integer", "minimum": 1},
         "option_index": {"type": "integer", "minimum": 0},
         "options": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object", "properties": {
             "finding_id": {"type": "integer", "minimum": 1},
             "option_index": {"type": "integer", "minimum": 0}}, "required": ["finding_id", "option_index"]}}}}},
    {"name": "run_question", "description": "Answer a business question against the draft model.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
    {"name": "run_query", "description": "Run a typed semantic query against the draft model and return the "
                                         f"first rows, the compiled SQL and its trace. Shape: {schema_text()}",
     "parameters": {"type": "object", "properties": {"query": {"type": "object"}}, "required": ["query"]}},
    {"name": "propose_change",
     "description": "Create a proposal in the active change set. edits: list of {op: set|add_item|remove_item|create|"
                    "delete, path: dotted path like 'fields.status.value_mapping', value}.",
     "parameters": {"type": "object", "properties": {
         "kind": {"type": "string"}, "element_id": {"type": "string"},
         "edits": {"type": "array", "items": {"type": "object"}}, "summary": {"type": "string"},
         "evidence": {"type": "array", "items": {"type": "string"}},
         "needs_confirmation_by": {"type": "string", "enum": ["business_owner", "developer", "reviewer"]}},
         "required": ["kind", "element_id", "edits", "evidence", "needs_confirmation_by"]}},
    {"name": "ask_owner", "description": "Route a question to a role's inbox instead of guessing. Its reader has "
                                         "not seen this conversation, and a business owner reads labels, not "
                                         "table or column names.",
     "parameters": {"type": "object", "properties": {
         "about": {"type": "string", "description": "element ref like dataset:licenses/fields/status"},
         "text": {"type": "string", "description": "The question, in one sentence."},
         "background": {"type": "string", "description": "Why you ask: what is being modelled, what you propose "
                        "and what depends on the answer, in two to five plain sentences."},
         "evidence": {"type": "array", "items": {"type": "string"},
                      "description": "What you measured, one fact per item, with its figures."},
         "ask_role": {"type": "string", "enum": ["business_owner", "developer", "reviewer"]},
         "options": {"type": "array", "description": "Answers to choose from. effect says what happens to the "
                     "model when that answer is chosen.",
                     "items": {"type": "object", "properties": {"label": {"type": "string"},
                                                                "effect": {"type": "string"}}, "required": ["label"]}},
         "technical": {"type": "string", "description": "Table and column names, join conditions or SQL, for a "
                       "developer. Shown apart from the question."},
         "blocking": {"type": "boolean"},
         "action": {"type": "object", "description":
                    'What the answer becomes: {"path": "row_meaning"} sets that attribute of the element the '
                    'question is about; {"type": "value_mapping"} turns "CODE = Name" pairs into a value mapping.'}},
         "required": ["about", "text", "ask_role"]}},
    {"name": "get_memory", "description": "Decision log, rejections and answers recorded for an element.",
     "parameters": {"type": "object", "properties": {"element": {"type": "string"}}, "required": ["element"]}},
])


def _arg(*keys):
    return lambda a: next((a[k] for k in keys if isinstance(a.get(k), str) and a[k].strip()), None)


def _joined(*keys, sep="."):
    return lambda a: sep.join(a[k] for k in keys if isinstance(a.get(k), str) and a[k].strip()) or None


# What a person watching the run sees for each tool: a label and the argument that tells calls apart.
TOOL_LABELS = {
    "search_catalog": ("Searching the catalog", _arg("query")),
    "get_element": ("Reading a definition", _arg("ref", "name")),
    "sample_values": ("Sampling values", _joined("table", "dataset", "column")),
    "profile_column": ("Profiling a column", _joined("table", "dataset", "column")),
    "check_cardinality": ("Checking how two datasets match", _joined("dataset", "target", sep=" → ")),
    "list_source_tables": ("Listing source tables", _arg()),
    "describe_table": ("Reading a table's structure", _arg("table")),
    "parse_reference_query": ("Reading the SQL", _arg("title", "question")),
    "apply_extraction_option": ("Staging a suggestion", _arg()),
    "run_question": ("Trying a question", _arg("question")),
    "run_query": ("Running a query", _arg()),
    "propose_change": ("Drafting a change", _arg("summary", "element_id")),
    "ask_owner": ("Asking an owner", _arg("text")),
    "get_memory": ("Reading past decisions", _arg("element")),
}


def tool_label(name: str, args: dict, ctx: "Ctx | None" = None) -> tuple[str, str | None]:
    label, detail = TOOL_LABELS.get(name, (f"Using {name}", _arg()))
    args = args if isinstance(args, dict) else {}
    if name == "apply_extraction_option" and ctx is not None:
        # The call names findings by number; a person watching is shown what they are.
        wanted = args["options"] if isinstance(args.get("options"), list) else [args]
        titles = [ctx.numbered[w["finding_id"]]["title"] for w in wanted
                  if isinstance(w, dict) and type(w.get("finding_id")) is int and w["finding_id"] in ctx.numbered]
        return label, "; ".join(titles) or None
    return label, detail(args)


@dataclass
class Reading:
    """What one reading of a reference query found, kept for the turn so that an option is staged as it was
    read and not worked out a second time."""
    query: dict  # sql, dialect, question
    cs_id: str | None
    revision: str | None  # `store.draft_revision` of the draft the findings were read from
    findings: list[dict]  # whole, with every option's proposals
    numbers: list[int]  # the number of each finding, in the same order
    errors: list[str]


class Ctx:
    def __init__(self, cs_id: str | None, user: dict, workbench: dict | None = None, *, account=None):
        self.cs_id, self.user = cs_id, user
        self.workbench = workbench
        self.parsed_query: dict | None = None
        self.read_at: str | None = None  # the revision of the model `model()` last returned
        self.reading: Reading | None = None
        # A finding is named to the model by a small number, which means that finding for the whole turn: the
        # key of what a finding is and would write -> its number, and each number -> what it was given to.
        self.numbers: dict[str, int] = {}
        self.numbered: dict[int, dict] = {}
        self.domain: str | None = None
        self.proposals: list[str] = []
        self.questions: list[str] = []
        self.briefed = False  # the model writes the questions, so each needs a brief a business reader can follow
        self.reworded: set[str] = set()
        self.log: list[dict] = []
        self.account = account or accounting.TokenAccountant("assistant", author=user["name"])
        self.limits = self.account.limits

    def check_tool(self):
        progress.check()
        self.account.check_execution()
        if len(self.log) >= self.limits.max_tool_calls:
            raise BudgetStop("iterations", "The run reached its tool call limit.")

    def record_tool(self, name, args, result):
        limit = self.limits.tool_result_bytes
        if payload_bytes(json.dumps(result, default=str, ensure_ascii=False, separators=(",", ":"))) > limit:
            if name in WRITE_TOOLS:
                result = {k: result[k] for k in ("proposal", "proposals", "question", "change_set_id") if k in result} or {
                    "truncated": True, "note": "Write returned a large result. Check the saved receipts."}
                if payload_bytes(result) > limit:
                    # The complete ID lists live on the run and in restart context.
                    result = {"change_set_id": self.cs_id, "note": "Review the saved writes in this change set."}
            else:
                result = {"truncated": True, "note": "Result exceeds the tool limit. Request a smaller result."}
        log_args = args if payload_bytes(args) <= limit else {"truncated": True}
        self.log.append({"tool": name, "args": log_args, "result": result})
        return result

    def model(self) -> Model:
        model, self.read_at = store.model_at(self.cs_id)
        return model

    def ensure_cs(self, title: str) -> str:
        if not self.cs_id:
            self.cs_id = store.create_change_set(title, self.user["name"])["id"]
        return self.cs_id


def apply_edits(doc: dict | None, edits: list[dict]) -> dict | None:
    for e in edits:
        op = e.get("op", "set")
        if op == "create":
            doc = e["value"]
        elif op == "delete":
            return None
        elif op == "set":
            doc = set_at(doc, parse_dotted(doc, e["path"]), e.get("value"))
        elif op == "add_item":
            path = parse_dotted(doc, e["path"])
            items = list(get_at(doc, path) or []) + [e["value"]]
            doc = set_at(doc, path, items)
        elif op == "remove_item":
            doc = set_at(doc, parse_dotted(doc, e["path"]), None)
    return doc


TABLES_PER_CALL = 50  # source tables one list_source_tables call returns at most, before the byte budget
TABLE_KEYS = ("name", "column_count", "row_count", "row_count_estimated", "dataset", "matched_columns")


def _offset(args: dict) -> int:
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    return offset


def _page(key: str, items: list, offset: int, byte_limit: int, *, total: int | None = None, **metadata) -> dict:
    """Send complete entries under the tool-loop budget, with a cursor for larger schemas or queries.

    `items` is the whole list, or with `total` the entries from `offset` on of `total` in all, as a search
    returns them a page at a time."""
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    window = items[offset:] if total is None else items
    total = len(items) if total is None else total
    page = {**metadata, key: [], "total": total, "next_offset": None}
    size = payload_bytes(page) + len(str(total))
    for index, item in enumerate(window, offset):
        cost = payload_bytes(item) + 1
        if page[key] and size + cost > byte_limit:
            page["next_offset"] = index
            return page
        page[key].append(item)
        size += cost
    if offset + len(window) < total:
        page["next_offset"] = offset + len(window)
    return page


def _reference_query(args: dict, ctx: Ctx) -> dict:
    wb = ctx.workbench or {}
    sql = args.get("sql", wb.get("sql", ""))
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Enter SQL in Knowledge Studio or supply sql to parse_reference_query.")
    dialect = args.get("dialect") or wb.get("dialect") or active_source().dialect
    question = args.get("question", wb.get("question", ""))
    if not isinstance(dialect, str) or not isinstance(question, str):
        raise ValueError("Supply the SQL dialect and question as text.")
    try:
        dialect = dialect_name(dialect)
    except ValueError:
        raise ValueError(f"Unknown SQL dialect “{dialect}”. Leave dialect out to read the query in the source's "
                         f"dialect ({active_source().dialect}).") from None
    return {"sql": sql, "dialect": dialect, "question": question}


def _what(finding_id) -> str:
    """The part of an extraction's finding ID that says what the finding is and would write. The number before
    it is the finding's place in the list, which moves when a warning comes or goes."""
    return str(finding_id).partition("-")[2]


def _read(query: dict, ctx: Ctx, model: Model | None = None) -> Reading:
    """Read the query against the draft and keep what was found as the turn's reading. `model` is the draft as
    `ctx.model()` just returned it.

    Each finding gets a number. A finding that is the same as one read earlier in the turn keeps that one's
    number, and a number is never given to another finding: what the model names by a number is what it read."""
    model = ctx.model() if model is None else model
    cs_id, revision = ctx.cs_id, ctx.read_at
    res = extract(**query, model=model, domain=ctx.domain)
    numbers, seen = [], set()
    for finding in res["findings"]:
        key = _what(finding["id"])
        while key in seen:  # two findings of one reading that say the same
            key += "+"
        seen.add(key)
        number = ctx.numbers.setdefault(key, len(ctx.numbers) + 1)
        ctx.numbered[number] = {"query": query, "title": finding["title"], "writes": [
            [f"{p['kind']} {p['element_id']}" for p in option["proposals"]] for option in finding["options"]]}
        numbers.append(number)
    ctx.reading = Reading(query, cs_id, revision, res["findings"], numbers, res["errors"])
    return ctx.reading


def _current(reading: Reading, ctx: Ctx) -> bool:
    """Whether the draft holds what it held at the reading, so its findings are the draft's. A write to another
    change set leaves it so."""
    return reading.revision is not None and reading.cs_id == ctx.cs_id and \
        store.draft_revision(ctx.cs_id) == reading.revision


def _options(finding: dict) -> list[dict]:
    return [{"index": i, "label": o["label"], "needs_confirmation_by": o.get("needs_confirmation_by") or "developer"}
            for i, o in enumerate(finding["options"])]


def _parse_query(args: dict, ctx: Ctx, model: Model) -> dict:
    previous_page = args.get("offset") and not any(k in args for k in ("sql", "dialect", "question"))
    query = ctx.parsed_query if previous_page and ctx.parsed_query else _reference_query(args, ctx)
    ctx.parsed_query = query
    held = ctx.reading
    # A further page, or the same query asked again, is what was read: the draft is where it stood.
    if held is None or held.query != query or held.cs_id != ctx.cs_id or held.revision is None or \
            held.revision != ctx.read_at:
        held = _read(query, ctx, model)
    findings = [{"id": number} | {k: f[k] for k in ("kind", "title", "detail", "severity", "conflict", "spans")} | {
        "evidence": [e for e in f["evidence"] if isinstance(e, str)], "options": _options(f)}
        for number, f in zip(held.numbers, held.findings) if "title" not in args or f["title"] == args["title"]]
    return _page("findings", findings, args.get("offset", 0), ctx.limits.tool_result_bytes,
                 errors=held.errors, dialect=query["dialect"], domain=ctx.domain)


ELEMENT_PROPOSALS = 10  # proposals get_element tells of the element it reads
OPTIONS_PER_CALL = 8  # options one apply_extraction_option call stages at most


def _open(reading: Reading, byte_limit: int) -> dict:
    """The findings of a reading that offer options, as many as fit `byte_limit`, with how many were left out."""
    open_findings = [{"id": number, "title": f["title"], "severity": f["severity"], "options": _options(f)}
                     for number, f in zip(reading.numbers, reading.findings) if f["options"]]
    out = {"findings": [], "more": 0}
    size = payload_bytes(out) + 8
    for n, finding in enumerate(open_findings):
        cost = payload_bytes(finding) + 1
        if size + cost > byte_limit:
            out["more"] = len(open_findings) - n
            break
        out["findings"].append(finding)
        size += cost
    return out


def _remaining(query: dict, ctx: Ctx, byte_limit: int) -> dict:
    """The findings that still offer options once the draft holds what was just staged. Staging changes the
    findings that build on it, which then have new numbers, so the next choice is made from these."""
    try:
        return _open(_read(query, ctx), byte_limit)
    except (DBAPIError, QueryRejected, PlanError, ValueError) as error:
        ctx.reading = None
        return {"error": f"Could not read the query again: {str(error).splitlines()[0]}. Use parse_reference_query."}


def _refusal(reason: str, reading: Reading, ctx: Ctx) -> dict:
    """Nothing was staged, and why, with the findings to choose from, so that no second reading is needed."""
    reason += " Nothing was staged."
    room = ctx.limits.tool_result_bytes - payload_bytes({"error": reason}) - 64
    return {"error": reason} | (_open(reading, room) if room > 256 else {})


def _listed(numbers: list) -> str:
    return " and ".join(filter(None, [", ".join(map(str, numbers[:-1])), str(numbers[-1])])) if numbers else "none"


def _choices(wanted: list[dict], reading: Reading, ctx: Ctx) -> tuple[list[tuple[dict, int, int]], list[str]]:
    """Each choice as (finding, option index, number) of `reading`, and what is wrong with the ones that cannot
    be: a number no finding has, a finding the draft has since changed, an option it does not offer."""
    chosen, problems = [], []
    by_number = dict(zip(reading.numbers, reading.findings))
    with_options = [n for n, f in by_number.items() if f["options"]]
    for want in wanted:
        number, index = want.get("finding_id"), want.get("option_index")
        if isinstance(number, str) and number.strip().isdigit():
            number = int(number)
        if type(number) is not int or number not in ctx.numbered:
            problems.append(f"There is no finding {number if isinstance(number, (int, str)) else '(not a number)'}: "
                            f"the findings with options are {_listed(with_options)}.")
            continue
        was = ctx.numbered[number]
        finding = by_number.get(number)
        if finding is None and was["query"] != reading.query:
            problems.append(f"Finding {number} is of a query read earlier in this turn. Read that query again to "
                            "stage from it.")
        elif finding is None:
            now = next((n for n, f in by_number.items() if f["title"] == was["title"]), None)
            if now is None:
                problems.append(f"Finding {number} “{was['title']}” is no longer offered: the draft changed after "
                                "it was read.")
            else:
                wrote = was["writes"][index] if type(index) is int and 0 <= index < len(was["writes"]) else None
                writes = ctx.numbered[now]["writes"]
                told = "" if wrote is None or not 0 <= index < len(writes) else \
                    f" It would have written {_listed(wrote)}; it now writes {_listed(writes[index])}."
                problems.append(f"Finding {number} “{was['title']}” changed after it was read, because the draft "
                                f"changed. It is now finding {now}.{told}")
        elif not finding["options"]:
            problems.append(f"Finding {number} “{finding['title']}” has no option: it needs no change.")
        elif type(index) is not int or not 0 <= index < len(finding["options"]):
            problems.append(f"Unknown option index for finding {number}: it has options "
                            f"{_listed(list(range(len(finding['options']))))}.")
        elif any(finding is other for other, _, _ in chosen):
            problems.append(f"Choose one option of finding {number} “{finding['title']}”.")
        else:
            chosen.append((finding, index, number))
    return chosen, problems


def _apply_finding(args: dict, ctx: Ctx, model: Model) -> dict:
    """Stage one option, or several of different findings of one query in one call, as the turn read them.

    The model names a finding by its number and the server holds what that is. Nothing is read again while the
    draft holds what it held at the reading (`store.draft_revision`, compared under the catalog's write lock).
    When the draft was written since, the query is read once more: a finding that is still the same is staged, and
    one that changed is refused with what it is now. Every choice is checked before anything is written, and
    they are written together."""
    if not model.get("domain", ctx.domain):
        raise ValueError("Create a domain before applying an extraction option.")
    wanted = args["options"] if "options" in args else [args]
    if not isinstance(wanted, list) or not 1 <= len(wanted) <= OPTIONS_PER_CALL or \
            not all(isinstance(w, dict) for w in wanted):
        raise ValueError(f"options lists 1 to {OPTIONS_PER_CALL} choices, each with finding_id and option_index.")
    reading = ctx.reading
    if reading is None:
        # A number says nothing before a reading: earlier turns' numbers were of a draft that may have changed.
        reading = _read(ctx.parsed_query or _reference_query({}, ctx), ctx, model)
        ctx.parsed_query = reading.query
        return _refusal("Findings are numbered when a query is read, and none was read in this turn. The query "
                        "has now been read: choose from these findings.", reading, ctx)
    query = reading.query
    sql = query["sql"]
    result = None
    for _ in range(2):
        if not _current(reading, ctx):
            reading = _read(query, ctx)
        chosen, problems = _choices(wanted, reading, ctx)
        if problems:
            return _refusal(" ".join(problems), reading, ctx)
        # In the order of the findings, whatever order they were chosen in: a finding that builds on an earlier
        # join (a lookup that follows its relationship) is then written on top of it.
        chosen.sort(key=lambda choice: reading.numbers.index(choice[2]))
        choices = []
        for finding, index, _ in chosen:
            snippets = [sql[a:b] for a, b in finding["spans"]]
            evidence = [f"Reference query: {query['question'] or '(no question)'}", finding["title"],
                        *(f"SQL: {s}" for s in snippets or [sql]), *(e for e in finding["evidence"] if isinstance(e, str))]
            choices.append((finding["options"][index], evidence))
        try:
            # The revision is compared again with the lock held, so what was read is what is written onto.
            out = apply_options(ctx.cs_id, choices, ctx.user["name"], revision=reading.revision, as_assistant=True)
        except DraftChanged:
            continue  # written between the check and the lock: read once more
        result = {"change_set_id": out["change_set_id"], "proposals": [p["id"] for p in out["proposals"]],
                  "staged": [{"finding_id": number, "title": finding["title"],
                              "option": finding["options"][index]["label"], "proposals": made}
                             for (finding, index, number), made in zip(chosen, out["staged"])]}
        break
    if result is None:
        return _refusal("The draft was being changed while this was staged.", reading, ctx)
    ctx.cs_id = result["change_set_id"]
    ctx.proposals.extend(result["proposals"])
    room = ctx.limits.tool_result_bytes - payload_bytes(result) - 64
    if room > 256:
        result["remaining"] = _remaining(query, ctx, room)
    else:
        ctx.reading = None  # the draft moved on: the next choice is made from a new reading
    return result


_UNDERSCORED = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b")
_DOTTED = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")


def physical_names(text: str, model: Model, about: str) -> dict[str, str | None]:
    """Table and column names written in `text`, each with the label to write instead (None when the catalog
    has none). A name is a word joined by underscores, or `a.b` where a part names a table, dataset, column or
    field of what the question is about."""
    kind, eid, _, _ = refs.parse(about) if ":" in about else (None, None, None, None)
    body = model.get(kind, eid) if kind else None
    names = [eid] if kind == "dataset" else [body["from"], body["to"]] if kind == "relationship" and body else []
    known: dict[str, str] = {}
    for ds in filter(None, (model.dataset(name) for name in names)):
        known.update({ds["name"].casefold(): ds["label"], ds["source"].split(".")[-1].casefold(): ds["label"]})
        for f in ds["fields"]:
            label = f"{f['label']} of {ds['label']}"
            known.setdefault(f["name"].casefold(), label)
            if column := field_column(f):
                known.setdefault(column.casefold(), label)
    found: dict[str, str | None] = {}
    for match in _DOTTED.finditer(text):
        parts = [p for p in match.groups() if p.casefold() in known or "_" in p]
        for part in parts:
            found[part] = known.get(part.casefold())
    for match in _UNDERSCORED.finditer(text):
        found.setdefault(match.group(), known.get(match.group().casefold()))
    return found


def _unclear(args: dict, model: Model, ctx: Ctx) -> str | None:
    """Why a question the model wrote for a business owner should be written again, once: it has no
    background, or it names tables and columns. The second attempt about the same element is kept as it is."""
    about = args["about"]
    if about in ctx.reworded:
        return None
    options = [o if isinstance(o, str) else f"{o.get('label', '')} {o.get('effect', '')}" for o in args.get("options") or []
               if isinstance(o, (str, dict))]
    written = "\n".join([args["text"], args.get("background") or "", *(args.get("evidence") or []), *options])
    # A question whose answer becomes a value mapping quotes codes as they are stored.
    physical = {} if args.get("action") else physical_names(written, model, about)
    problems = []
    if not (args.get("background") or "").strip():
        problems.append("Add background: what is being modelled, what you propose and what depends on the answer, "
                        "for a reader who has not seen this conversation.")
    if physical:
        named = "; ".join(f"{name} → “{label}”" if label else name for name, label in list(physical.items())[:12])
        problems.append(f"Write labels instead of table and column names ({named}). Physical names go in technical.")
    if problems:
        ctx.reworded.add(about)
    return " ".join(problems) or None


def call_tool(name: str, args: dict, ctx: Ctx, call_id: str | None = None) -> tuple[dict, dict]:
    """Run a tool as a step, so a person watching sees which tool is working and on what, and the run's
    record keeps what it was given and what it returned. Returns the result and the result as logged for the
    model, which is cut when it exceeds the tool limit."""
    label, shown = tool_label(name, args, ctx)
    with tracing.span(label, shown=shown, kind="tool", tool=name) as step:
        result = run_tool(name, args, ctx)
        if isinstance(result, dict) and isinstance(result.get("error"), str):
            step["error"] = result["error"]
        logged = ctx.record_tool(name, args, result)
        tracing.attach(call_id=call_id, arguments=args, result=result, truncated=logged is not result)
    return result, logged


def _refused(call, args: dict, reason: str, ctx: Ctx) -> dict:
    """Answer a tool call that was not run. The record keeps it as a failed step; it is not shown live."""
    result = {"error": reason}
    tracing.add_step(tool_label(call.name, args)[0], kind="tool", status="error", tool=call.name, refused=True,
                     data={"call_id": call.id, "arguments": call.arguments, "result": result, "error": reason})
    return ctx.record_tool(call.name, args, result)


def run_tool(name: str, args: dict, ctx: Ctx) -> dict:
    m = ctx.model()
    try:
        if name == "search_catalog":
            return retrieval.search(m, args["query"], domain=args.get("domain") or ctx.domain,
                                    kinds=args.get("kinds"), limit=20)
        if name == "get_element":
            ref = args.get("ref") or refs.make(args["kind"], args.get("name") or args["id"])
            element = refs.body_of(m, ref)
            published = store.published_model()
            certification = store.certification_status(published).get(ref)
            if element != refs.body_of(published, ref):
                certification = {"state": "draft", "published": certification}
            out = {"element": element, "certification": certification, "dependents": rename.references(m, ref)}
            if ctx.cs_id:  # what the active change set proposes for it, newest last
                about = store.proposals_about(ctx.cs_id, [tuple(refs.parse(ref)[:2])], ELEMENT_PROPOSALS)
                out["proposals"] = [{k: p[k] for k in ("id", "summary", "status", "refs", "needs_confirmation_by")}
                                    for p in about["items"]]
                if about["more"]:
                    out["more_proposals"] = True
            return out
        if name == "sample_values":
            ds = m.dataset(args["dataset"]) if args.get("dataset") else None
            return technical.sample_values(args["column"], table=args.get("table"), dataset=ds, n=args.get("n", 10), model=m)
        if name == "profile_column":
            ds = m.dataset(args["dataset"]) if args.get("dataset") else None
            return technical.profile(args["column"], table=args.get("table"), dataset=ds, model=m)
        if name == "check_cardinality":
            return technical.dataset_match_stats(m, args["dataset"], args["target"], [tuple(p) for p in args["match"]])
        if name == "list_source_tables":
            query, offset = args.get("query", ""), _offset(args)
            if not isinstance(query, str):
                raise ValueError("query must be text")
            # One page searched on the server, counting rows for its tables only, however large the schema.
            found = technical.table_page(m, ctx.domain, query=query, offset=offset, limit=TABLES_PER_CALL)
            rows = [{k: t[k] for k in TABLE_KEYS if k in t} for t in found["tables"]]
            status = found["discovery"]
            extra = {} if status.get("state") in (None, "ready") else {
                "discovery": {k: status.get(k) for k in ("state", "done", "total")}}
            return _page("tables", rows, offset, ctx.limits.tool_result_bytes, total=found["total"], **extra)
        if name == "describe_table":
            name_requested = args["table"]
            if not isinstance(name_requested, str):
                raise ValueError("Supply a source table name.")
            try:
                table = technical.table_detail(name_requested, m, ctx.domain)
            except ValueError:
                raise ValueError("Unknown source table. Use list_source_tables to find its name.") from None
            return _page("columns", table["columns"], _offset(args), ctx.limits.tool_result_bytes,
                         **{k: table.get(k) for k in ("name", "column_count", "row_count", "row_count_estimated",
                                                      "dataset", "foreign_keys")})
        if name == "parse_reference_query":
            return _parse_query(args, ctx, m)
        if name == "apply_extraction_option":
            return _apply_finding(args, ctx, m)
        if name == "run_question":
            res = ask(args["question"], m, ctx.domain)
            return {k: res.get(k) for k in ("error", "notes", "steps", "grain", "row_count")} | {
                "rows": (res.get("rows") or [])[:5]}
        if name == "run_query":
            res = execute_query(parse_query(args["query"]), m)
            return {k: res.get(k) for k in ("sql", "params", "steps", "grain", "columns", "row_count")} | {
                "rows": res["rows"][:5]}
        if name == "propose_change":
            if not args.get("evidence") or not all(isinstance(e, str) and e.strip() for e in args["evidence"]):
                raise ValueError("Every proposal must cite evidence")
            if args.get("needs_confirmation_by") not in store.ROLES:
                raise ValueError("Every assistant proposal must name the role that confirms it")
            cs = ctx.ensure_cs("Assistant proposals")
            current = m.get(args["kind"], args["element_id"])
            after = apply_edits(current, args["edits"])
            p = store.add_proposal(cs, args["kind"], args["element_id"], after=after, channel="assistant",
                                   author=f"assistant (for {ctx.user['name']})", summary=args.get("summary"),
                                   evidence=args.get("evidence"), needs_confirmation_by=args.get("needs_confirmation_by"))
            if p:
                ctx.proposals.append(p["id"])
                if not ctx.domain and args["kind"] == "domain" and after:
                    ctx.domain = args["element_id"]
                return {"proposal": p["id"], "summary": p["summary"]}
            return {"proposal": None, "note": "No change compared with the draft"}
        if name == "ask_owner":
            if ctx.briefed and args["ask_role"] == "business_owner" and (problem := _unclear(args, m, ctx)):
                return {"error": problem}
            qn = store.create_question(args["about"], f"assistant (for {ctx.user['name']})", args["ask_role"],
                                       args["text"], args.get("options"), args.get("evidence"),
                                       blocking=args.get("blocking", False), change_set_id=ctx.cs_id,
                                       action=args.get("action"), background=args.get("background") or "",
                                       technical=args.get("technical") or "")
            ctx.questions.append(qn["id"])
            return {"question": qn["id"]}
        if name == "get_memory":
            return {"decisions": store.list_decisions(args["element"], limit=20)}
        return {"error": f"Unknown tool {name}"}
    except DBAPIError:
        return {"error": "Could not access the configured SQL source. Check its connection in Technical catalog."}
    except (QueryRejected, PlanError, ValueError, KeyError, store.ConflictError) as e:
        return {"error": str(e)}


# ---------------------------------------------------------------- entry point

def _provider_failure(error: ProviderError) -> str:
    if isinstance(error, AuthenticationError):
        return "Provider authentication failed. Check the configured credentials."
    if isinstance(error, RateLimitError):
        return "The provider rate limit was reached. Retry later."
    if isinstance(error, InvalidRequestError):
        return "The provider rejected the request. Check the model and its input limits."
    if isinstance(error, (ProviderTimeoutError, UnavailableError)):
        return "The provider was unreachable or timed out. Retry when the connection is available."
    if isinstance(error, ResponseFormatError):
        return "The provider returned an unreadable response."
    return "The model provider could not complete this turn."


SAVED_SHOWN = 5  # proposals a reply that stopped early names by their summary


def _saved(ctx: Ctx) -> str:
    """What a turn that stopped early leaves for review, said in its reply so the person can carry on from it."""
    made, asked = len(ctx.proposals), len(ctx.questions)
    if not made and not asked:
        return ""
    parts = []
    if made:
        named = [p["summary"] for p in map(store.get_proposal, ctx.proposals[:SAVED_SHOWN]) if p and p.get("summary")]
        listed = f" ({'; '.join(named)}{'; …' if made > len(named) else ''})" if named else ""
        parts.append(f"{made} proposal{'' if made == 1 else 's'}{listed}")
    if asked:
        parts.append(f"{asked} owner question{'' if asked == 1 else 's'}")
    return f" What I had drafted is saved for review: {' and '.join(parts)}. Send “continue” to carry on from here."


@contextmanager
def _stored_turn(session, turn, user, text, domain, run_id):
    """The turn's place in its stored conversation, if it has one. Whatever the turn sets as `reply` and
    `status` is kept when it ends; a turn that raises is kept as a question with no reply."""
    kept = {"thread": conversation.open("assistant", session, turn, user, question=text, domain=domain, run_id=run_id),
            "status": "failed", "reply": None}
    try:
        yield kept
    finally:
        if kept["thread"] is not None:
            kept["thread"].complete(kept["status"], answer=kept["reply"])


def chat(messages: list[dict], selection: dict | None, cs_id: str | None, user: dict, mode: str = "chat",
         workbench: dict | None = None, session: str | None = None, *, turn: str | None = None) -> dict:
    """One assistant turn. `session` names the conversation the turn belongs to in the run record.

    With `turn`, the page's id for this message and its reply, the conversation is kept on the server
    (`conversation`): `messages` ends with the new message, the turns before it are read from the store, and
    the reply is stored however the turn ends. Without it `messages` is the whole conversation."""
    if user["role"] not in store.ROLES:
        raise store.PermissionDenied("The modeling assistant is available to editors")
    if mode not in ("chat", "explain", "interview", "fix"):
        raise ValueError("Unknown assistant mode")
    text = messages[-1].get("content", "") if messages else ""
    requested = mode
    if mode == "chat" and isinstance(text, str):
        if re.match(r"\s*(explain|why)\b", text, re.I):
            mode = "explain"
        elif re.search(r"\b(interview|model this|onboard)\b", text, re.I):
            mode = "interview"
    model = store.get_model(cs_id)
    selected = model.get((selection or {}).get("kind", ""), (selection or {}).get("id", ""))
    domain = (selected or {}).get("domain") or (selection or {}).get("domain") or model.default_domain()
    if selected and (selection or {}).get("kind") == "domain":
        domain = selected["name"]
    chat_model = ai.current().chat
    use_tools = chat_model is not None and chat_model.capabilities.tools
    # A turn of a stored conversation is given its message alone: what it was read with is in the context step.
    given = {"text": text, **({"turn": turn} if turn else {"history": messages}), "mode": requested,
             "selection": selection, "workbench": workbench}
    with accounting.run("assistant", author=user["name"], domain=domain) as account, \
            runlog.record("assistant", account, user=user, domain=domain, cs_id=cs_id, session=session, input=given) as run, \
            _stored_turn(session, turn, user, text if isinstance(text, str) else "", domain, account.run_id) as kept:
        earlier_turns = None
        if kept["thread"] is not None:
            messages = conversation.messages_of(kept["thread"].earlier) + messages[-1:]
            earlier_turns = kept["thread"].total
        ctx = Ctx(cs_id, user, workbench, account=account)
        ctx.domain = domain
        capacity = account.limits.capacity(account.profile, tools=True)
        built = {"budget": {"version": 2, "limit": capacity, "used": 0, "peak": 0, "blocked": False,
                            "compactions": [], "omitted": []}, "sections": [], "retrieval": {}}
        try:
            with tracing.span("Gathering context", kind="context") as step:
                built = build_context(selection, cs_id, model, user, messages, workbench, earlier_turns)
                asked = built.get("query")
                step.update(sections=len(built["sections"]), omitted=len(built["budget"]["omitted"]),
                            estimated_tokens=built["budget"]["used"], named_tables=len(asked["tables"]) if asked else 0)
                tracing.attach(parts=built["parts"], history=built["messages"],
                               **({"named_tables": asked["tables"]} if asked else {}))
            if asked and workbench is None:
                # A query written in the chat is what the tools read when they are given none, as a workbench's is.
                ctx.workbench = {"sql": asked["sql"], "dialect": asked["dialect"], "question": ""}
            if mode == "fix" and selection and selection.get("kind") == "correction":
                use_tools = False
                reply = draft_fix(selection["id"], ctx)
            elif use_tools:
                reply = _llm_loop(account, built, ctx, mode)
            else:
                reply = _fallback(mode if workbench is None and mode in ("explain", "interview") else text, selection, ctx, model)
        except BudgetStop as exc:
            account.stop_reason = exc.reason
            run.fail(exc)
            reply = str(exc)
            if ctx.proposals or ctx.questions:
                reply += _saved(ctx)
        except ProviderError as exc:
            account.stop_reason = "provider_error"
            run.fail(exc)
            logger.exception("Assistant provider call failed")
            reply = _provider_failure(exc)
            if ctx.proposals or ctx.questions:
                reply += _saved(ctx)
        kept.update(status=runlog.status_of(account.stop_reason), reply=reply)
        budget = built["budget"]
        budget.update(account.summary(), tool_calls=len(ctx.log))
        budget.setdefault("peak", budget["used"])
        budget["peak_utilization"] = budget["peak"] / capacity if capacity else None
        budget["peak_reported_input"] = max((c["input_tokens"] for c in account.calls
            if c["operation"] == "chat" and c["input_tokens"] is not None), default=None)
        budget["remaining_capacity"] = max(0, capacity - budget["used"])
        budget["exhausted"] = account.stop_reason == "context"
        run_id = store.record_assistant_run(run_id=account.run_id, cs_id=ctx.cs_id, author=user["name"],
            domain=ctx.domain, mode=mode, selection=selection, model=chat_model.model_id if use_tools else "offline",
            prompt_digest=refs.digest(SYSTEM_PROMPT), proposals=ctx.proposals, questions=ctx.questions, budget=budget)
        for asked in ctx.questions:  # whoever answers sees the changes drafted in the same turn
            store.link_question(asked, ctx.proposals, run_id, ctx.cs_id)
        run.finish(runlog.status_of(account.stop_reason),
                   {"reply": reply, "proposals": ctx.proposals, "questions": ctx.questions},
                   mode=mode, domain=ctx.domain, change_set=ctx.cs_id, llm=bool(use_tools),
                   prompt_digest=refs.digest(SYSTEM_PROMPT), sections=len(built["sections"]),
                   window={k: v for k, v in budget.items() if k not in account.summary()})
    return {"run_id": run_id, "reply": reply, "proposals": [store.get_proposal(p) for p in ctx.proposals],
            "questions": [store.get_question(q) for q in ctx.questions], "tool_log": ctx.log,
            "change_set_id": ctx.cs_id, "context_sections": built["sections"],
            "context_budget": built["budget"], "retrieval": built["retrieval"], "llm": use_tools}


def _llm_loop(account, built, ctx, mode):
    if built["budget"]["blocked"]:
        raise BudgetStop("context", "The required SQL, catalog definitions and current message exceed the context budget. "
                         "Shorten the SQL or select a smaller catalog element.")
    window = AssistantWindow(account, built, ctx, TOOL_SPECS)
    ctx.briefed = True
    while True:
        progress.check()
        # The last model call a turn that has used tools is allowed writes its reply, so the person is told
        # what was done and what is left instead of only that a limit was reached.
        closing = bool(window.exchanges) and account.model_calls >= account.limits.max_model_calls - 1
        with tracing.span("Writing the reply" if closing else "Thinking", kind="model"):
            message = window.complete(closing)
        for summary in message.reasoning:
            progress.thought(summary, "reasoning")
        if closing:
            account.stop_reason = "iterations"
            if message.tool_calls or not message.text.strip():  # asked for a reply, it called a tool: not run
                raise BudgetStop("iterations", "The run reached its model call limit.")
            return message.text
        if not message.tool_calls:
            return message.text
        progress.thought(message.text, "note")
        window.exchanges.append(message)
        for call in message.tool_calls:
            ctx.check_tool()
            try:
                args = call.parse_arguments()
            except (ValueError, TypeError) as error:
                window.result(call, _refused(call, {}, str(error), ctx))
                continue
            if mode == "explain" and call.name in WRITE_TOOLS:
                logged = _refused(call, args, "Explain mode is read-only", ctx)
            else:
                try:
                    _, logged = call_tool(call.name, args, ctx, call.id)
                except (ValueError, TypeError) as error:  # The failed step is already in the record.
                    logged = ctx.record_tool(call.name, {}, {"error": str(error)})
            window.result(call, logged)


# ---------------------------------------------------------------- deterministic fallback

HELP = """The offline assistant supports these commands about the selected dataset:
- "interview" — walk the onboarding checklist (row meaning, primary key, code values, relationships, defaults)
- "describe fields" — draft missing field descriptions from profiling
- "suggest relationships" — find matching keys to other datasets and measure them
- "explain" — explain the selected dataset/relationship and its recorded decisions
- "profile <field>" — profile a field
On the Issues page, "Draft fix" asks me to triage a reported answer and propose a correction."""


def _tool(ctx: Ctx, name: str, args: dict) -> dict:
    ctx.check_tool()
    return call_tool(name, args, ctx)[0]


def _fallback(text: str, selection: dict | None, ctx: Ctx, model: Model) -> str:
    if not ctx.domain:
        return ("In Knowledge Studio, choose Create object and select Domain. Name the business area and save it to "
                "the active change set. You can also use Add queries to start from SQL.")
    if ctx.workbench is not None:
        if not ctx.workbench.get("sql", "").strip():
            return "In Knowledge Studio, open Add queries and enter trusted SQL and the question it answers."
        focus = re.match(r"Explain the finding “(.+?)” in my query\.", text, re.S)
        parsed = _tool(ctx, "parse_reference_query", {"title": focus[1]} if focus else {})
        if parsed.get("error") or parsed["errors"]:
            return parsed.get("error") or "\n".join(parsed["errors"])
        if focus and not parsed["findings"]:
            return "This finding changed. Extract the current query and choose the finding again."
        for finding in parsed["findings"]:
            if finding["title"] in text:
                return "\n".join(filter(None, [finding["title"], finding["detail"], *finding["evidence"],
                    *(option["label"] for option in finding["options"])]))
        return "SQL findings:\n" + "\n".join(f"- {f['title']}" for f in parsed["findings"]) + (
            "\nOpen Inspect SQL evidence in Knowledge Studio to review options and add proposals to the draft.")
    t = text.lower()
    if selection and selection.get("kind") == "relationship" and (rel := model.relationship(selection["id"])):
        lines = [f"**{rel['label']}** — " + describe_relationship(model, rel)]
        if rel.get("description"):
            lines.append(rel["description"])
        dec = store.list_decisions(f"relationship:{rel['name']}", limit=8)
        if dec:
            lines.append("Recorded decisions:")
            lines += [f"- {d['text']}" for d in dec]
        return "\n".join(lines)
    ds = model.dataset(selection["id"]) if selection and selection.get("kind") == "dataset" else None
    if not ds:
        return HELP + "\n\nSelect a dataset (Datasets page or Model view) to work on it."
    if "interview" in t or "model this" in t or "onboard" in t:
        return _interview(ds, ctx, model)
    if "describ" in t:
        return _describe_fields(ds, ctx)
    if "explain" in t or "why" in t:
        return _explain(ds, selection, model)
    if "relationship" in t or "relate" in t:
        return _suggest_relationships(ds, ctx, model)
    if m := re.search(r"profile\s+(\w+)", t):
        f = next((f for f in ds["fields"] if f["name"] == m.group(1) or f["label"].lower() == m.group(1)), None)
        if not f:
            return f"No field {m.group(1)} in {ds['label']}."
        p = _tool(ctx, "profile_column", {"dataset": ds["name"], "column": f["name"]})
        if "error" in p:
            return p["error"]
        top = ", ".join(f"{x['value']} ({x['count']})" for x in p["top_values"][:10])
        return f"{f['label']}: {p['rows']} rows, {p['nulls']} empty, {p['distinct']} distinct. Top values: {top}"
    return HELP


def _interview(ds: dict, ctx: Ctx, model: Model) -> str:
    lines = [f"Onboarding checklist for **{ds['label']}**:"]
    kind = "dataset"
    ref = model.ref(ds["name"])
    open_qs = {q["about"]: q for q in store.list_questions(status="open", about_prefix=ref)}
    # 1. row meaning
    if not ds["row_meaning"]:
        if ctx.user["role"] == "business_owner":
            lines.append("1. Row meaning — not set. What does one row represent? Type it on the Overview tab.")
        elif ref not in open_qs:
            _tool(ctx, "ask_owner", {"about": ref, "ask_role": "business_owner", "blocking": True,
                                     "action": {"path": "row_meaning"},
                                     "background": f"{ds['label']} is being added to the catalog. Its row meaning "
                                                   "tells everyone who asks about it what one line stands for, and "
                                                   "counts and totals are read against it.",
                                     "text": f"What does one row of {ds['label']} represent?"})
            lines.append("1. Row meaning — not set; asked the business owner.")
        else:
            lines.append("1. Row meaning — waiting for the business owner.")
    else:
        lines.append(f"1. Row meaning — ✓ {ds['row_meaning']}")
    # 2. primary key
    if not ds["primary_key"]:
        candidates = []
        for f in ds["fields"][:12]:
            p = _tool(ctx, "profile_column", {"dataset": ds["name"], "column": f["name"]})
            if "error" not in p and p["rows"] and p["distinct"] == p["rows"] and not p["nulls"]:
                candidates.append(f["name"])
        if candidates:
            _tool(ctx, "propose_change", {"kind": kind, "element_id": ds["name"],
                                          "edits": [{"op": "set", "path": "primary_key", "value": [candidates[0]]}],
                                          "evidence": [f"{candidates[0]} is unique and never empty in current data"],
                                          "needs_confirmation_by": "reviewer"})
            lines.append(f"2. Primary key — proposed {candidates[0]} (unique and non-empty in the data; needs review).")
        else:
            lines.append("2. Primary key — no single unique column found; the developer should define a composite key.")
    else:
        lines.append(f"2. Primary key — ✓ {', '.join(ds['primary_key']) or '(n/a)'}")
    # 3. code-like columns without value mappings
    asked = 0
    for f in ds["fields"]:
        if f.get("value_mapping") or field_column(f) is None:
            continue
        p = _tool(ctx, "profile_column", {"dataset": ds["name"], "column": f["name"]})
        if "error" in p or not (1 < p["distinct"] <= 12):
            continue
        if all(len(str(x["value"])) <= 12 for x in p["top_values"]):
            about = f"{ref}/fields/{f['name']}"
            if about not in open_qs:
                vals = [str(x["value"]) for x in p["top_values"]]
                _tool(ctx, "ask_owner", {"about": about, "ask_role": "business_owner", "options": vals,
                                         "action": {"type": "value_mapping"},
                                         "background": f"{f['label']} of {ds['label']} holds a few short codes. "
                                                       "With a business name for each, people can ask by name and "
                                                       "answers show the name instead of the code.",
                                         "text": f"What do the {f['label']} values {', '.join(vals)} mean in business "
                                                 f"terms? Answer like “{vals[0]} = name, {vals[-1]} = name”."})
                asked += 1
    lines.append(f"3. Code values — asked the business owner about {asked} field(s)." if asked else
                 "3. Code values — ✓ nothing new to ask.")
    # 4. relationships
    related = model.relationships_of(ds["name"])
    if not related:
        lines.append("4. Relationships — " + _suggest_relationships(ds, ctx, model, brief=True))
    else:
        lines.append(f"4. Relationships — ✓ {len(related)} defined.")
    # 5. defaults
    if not ds["settings"]["default_columns"]:
        cols = [f["name"] for f in ds["fields"][:5]]
        _tool(ctx, "propose_change", {"kind": kind, "element_id": ds["name"],
                                      "edits": [{"op": "set", "path": "settings.default_columns", "value": cols}],
                                      "evidence": ["First five fields as a starting point"],
                                      "needs_confirmation_by": "business_owner"})
        lines.append("5. Default columns — proposed the first five fields.")
    else:
        lines.append("5. Default columns — ✓")
    lines.append("6. Example questions — add two or three real questions on the Ask page and save the good "
                 "answers as tests.")
    return "\n".join(lines)


def _describe_fields(ds: dict, ctx: Ctx) -> str:
    edits, notes = [], []
    for f in ds["fields"]:
        if f["description"]:
            continue
        p = _tool(ctx, "profile_column", {"dataset": ds["name"], "column": f["name"]})
        if "error" in p:
            continue
        if p["distinct"] == p["rows"]:
            desc = f"Identifier ({p['rows']} distinct values)."
        elif p["distinct"] <= 12:
            desc = "Code: " + ", ".join(str(x["value"]) for x in p["top_values"]) + "."
        else:
            desc = f"{humanize(field_column(f) or f['name'])} ({p['distinct']} distinct values)."
        if p["nulls"]:
            desc += f" Empty in {p['nulls']} of {p['rows']} rows."
        edits.append({"op": "set", "path": f"fields.{f['name']}.description", "value": desc})
        notes.append(f"- {f['label']}: {desc}")
    if not edits:
        return "Every field already has a description."
    _tool(ctx, "propose_change", {"kind": "dataset", "element_id": ds["name"],
                                  "edits": edits,
                                  "summary": f"Draft descriptions for {len(edits)} field(s) of {ds['label']}",
                                  "evidence": ["Column profiling"], "needs_confirmation_by": "business_owner"})
    return "Drafted descriptions from profiling (business owner should confirm):\n" + "\n".join(notes)


def _suggest_relationships(ds: dict, ctx: Ctx, model: Model, brief: bool = False) -> str:
    found = []
    for other in model.datasets(ds["domain"]):
        if other["name"] == ds["name"] or model.relationships_between(ds["name"], other["name"]):
            continue
        for f in ds["fields"]:
            column = field_column(f)
            if not column:
                continue
            g = next((g for g in other["fields"] if field_column(g) and
                      (field_column(g).lower() == column.lower() or g["name"] == f["name"])), None)
            if not g:
                continue
            stats = _tool(ctx, "check_cardinality", {"dataset": ds["name"], "target": other["name"],
                                                     "match": [[f["name"], g["name"]]]})
            if "error" in stats or stats["unmatched_share"] > 0.9:
                continue
            card = stats["observed_cardinality"]
            frm, to, fc, tc = (other, ds, g, f) if card == "one_to_many" else (ds, other, f, g)
            rel = {"name": f"{frm['name']}_to_{to['name']}", "domain": ds["domain"],
                   "label": f"{frm['label']} to {to['label']}", "from": frm["name"], "to": to["name"],
                   "from_columns": [fc["name"]], "to_columns": [tc["name"]],
                   "cardinality": "many_to_one" if card == "one_to_many" else card}
            ev = (f"{stats['unmatched_left']} of {stats['left_rows']} rows have no match; observed "
                  f"{card.replace('_', ' ')}; max {stats['matches_per_left']['max']} matches per row")
            _tool(ctx, "propose_change", {"kind": "relationship", "element_id": rel["name"],
                                          "edits": [{"op": "create", "value": rel}],
                                          "evidence": [ev, f"Same key column {column}"],
                                          "needs_confirmation_by": "reviewer"})
            found.append(f"{other['label']} on {f['name']} = {g['name']} ({ev})")
            break
    if not found:
        return "no matching keys to other datasets found."
    return ("proposed " if brief else "Proposed relationships (reviewer must confirm):\n- ") + \
        ("; ".join(found) if brief else "\n- ".join(found))


def _explain(ds: dict, selection: dict, model: Model) -> str:
    lines = [f"**{ds['label']}** — one row = {ds['row_meaning'] or '(not defined)'}; primary key: "
             f"{', '.join(ds['primary_key']) or '(not defined)'}."]
    for r, _ in model.relationships_of(ds["name"]):
        lines.append("- " + describe_relationship(model, r))
    dec = store.list_decisions(model.ref(ds["name"]), limit=8)
    if dec:
        lines.append("Recorded decisions:")
        lines += [f"- {d['text']}" for d in dec]
    return "\n".join(lines)


# ---------------------------------------------------------------- correction fix (Fix mode)

def draft_fix(correction_id: str, ctx: Ctx) -> str:
    corr = store.get_correction(correction_id)
    if not corr:
        return "Issue not found."
    trace = corr["trace"] or {}
    steps = trace.get("steps") or []
    step = steps[corr["step_index"]] if corr["step_index"] is not None and corr["step_index"] < len(steps) else None
    query_dict = trace.get("query")
    cs = ctx.ensure_cs(f"Fix {corr['id']}: {corr['question'][:50]}")
    store.update_change_set(cs, description=f"{corr['id']}: {corr['observed']} Expected: {corr['expected']}")
    model = ctx.model()
    lines = []

    if step and step.get("kind") == "relationship" and step.get("use") in ("expand", "enrich") and \
            corr["category"] == "wrong_rows_included" and query_dict:
        rel_name = step["element"].removeprefix("relationship:")
        rel = model.relationship(rel_name)
        decisions = store.list_decisions(step["element"])
        rejected = [d for d in decisions if d["type"] == "rejected"]
        lines.append(f"Triage: **model defect**. Step {corr['step_index'] + 1} showed the related rows of "
                     f"“{rel['label']}” (keeping rows with no match), but the question asks for rows that *have* "
                     f"a match.")
        if rejected:
            lines.append("Note: a similar proposal was rejected before — " + rejected[0]["text"])
        query = RowsQuery.model_validate(query_dict)
        moved = [i for i in query.include if i.relationship == rel_name]
        query.include = [i for i in query.include if i.relationship != rel_name]
        query.related += [Related(relationship=rel_name, exists=True, where=i.where) for i in moved]
        domain = model.get("domain", model.dataset(query.dataset)["domain"])
        instruction = (f"Questions about {model.dataset(query.dataset)['label'].lower()} \u201cwith\u201d a related "
                       f"value keep the rows that have a match via \u201c{rel['label']}\u201d; show the related rows "
                       f"only when asked.")
        current = (domain.get("ai_context") or {}).get("instructions", "")
        if instruction not in current:
            p = _tool(ctx, "propose_change", {
                "kind": "domain", "element_id": domain["name"],
                "edits": [{"op": "set", "path": "ai_context.instructions",
                           "value": (current + "\n\n" + instruction).strip()}],
                "summary": f"Instruct agents to keep matching rows via “{rel['label']}”",
                "evidence": [f"{corr['id']}: {corr['observed']}", f"Trace step: {step['text']}"],
                "needs_confirmation_by": "reviewer"})
            lines.append(f"Proposed: {p.get('summary', p)}.")
        ds = model.dataset(query.dataset)
        try:
            res = execute_query(query, ctx.model())
            keys_idx = [i for i, c in enumerate(res["columns"]) if c["key"] in ds["primary_key"]]
            key_set = sorted({"|".join(str(row[i]) for i in keys_idx) for row in res["rows"]}) if keys_idx else None
            row_count = res["row_count"]
        except (PlanError, QueryRejected):
            key_set, row_count = None, None
        ex_id = f"ex_{corr['id'].lower().replace('-', '_')}"
        if (trace.get("conversation") or {}).get("used"):
            # A test asks its question alone. This one was a follow-up: without the turns before it, it asks something else.
            lines.append("No regression test proposed: the reported answer continued earlier turns of its conversation, "
                         "so its question does not stand on its own. Ask it in full on the Ask page to save one.")
            tests = []
        else:
            test = {"name": ex_id, "domain": ds["domain"], "question": corr["question"],
                    "expects": {"dataset": query.dataset, "operations": expected_operations(query),
                                "row_count": row_count, "key_set": key_set},
                    "origin": corr["id"], "note": corr["expected"]}
            pe = _tool(ctx, "propose_change", {"kind": "test", "element_id": ex_id,
                                               "edits": [{"op": "create", "value": test}],
                                               "summary": f"Add regression test from {corr['id']}",
                                               "evidence": [f"Corrected query returns {row_count} rows"],
                                               "needs_confirmation_by": "business_owner"})
            lines.append(f"Proposed regression test ({row_count} expected rows): {pe.get('summary', pe)}.")
            tests = [ex_id]
        store.update_correction(corr["id"], triage="model_defect", change_set_id=cs, tests_added=tests,
                                status="in_change_set")
    elif step and step.get("kind") == "filter" and "identifier" in step.get("text", "").lower():
        _tool(ctx, "ask_owner", {"about": step["element"], "ask_role": "business_owner", "blocking": False,
                                 "text": f"{corr['id']}: “{corr['question']}” — {step['text']}. Reporter says: "
                                         f"{corr['observed']} Should bare identifiers mean something else here?"})
        lines.append("Triage: **ambiguity** — the identifier default was applied. Asked the business owner whether "
                     "the default is right for this context.")
        store.update_correction(corr["id"], triage="ambiguity", change_set_id=cs, status="triaged")
    else:
        about = (step or {}).get("element") or corr.get("element") or "domain"
        _tool(ctx, "ask_owner", {"about": about, "ask_role": "reviewer",
                                 "text": f"{corr['id']}: {corr['observed']} Expected: {corr['expected']}. "
                                         f"Step: {(step or {}).get('text', 'whole answer')}"})
        lines.append("I could not match this to a known defect pattern, so I routed it to the reviewer with the trace.")
        store.update_correction(corr["id"], triage="needs_review", change_set_id=cs, status="triaged")
    lines.append(f"Everything is in change set {cs}; review it on the Change sets page.")
    return "\n".join(lines)
