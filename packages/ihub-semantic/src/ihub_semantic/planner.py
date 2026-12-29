"""Turn a business question into a typed semantic query (see semantic_query.py).

The rule-based planner is deliberately simple and deterministic: it resolves dataset names, identifier
tokens (via the domain's identifier default), and value-mapping labels and synonyms (`values`). An optional LLM
planner proposes the same typed query; both go through the same compiler validation, and neither
writes SQL.
"""

from __future__ import annotations

import json
import re

from ihub_core import ChatRequest, InvalidRequestError, Message, ProviderError

from . import accounting, ai, conversation, progress, refs, tracing, values
from .budgets import BudgetStop
from .compiler import PlanError, compile_semantic, metric_home, normalize_fields, resolve_field
from .model import Model
from .dates import find_dates
from .routing import rank_datasets
from .semantic_query import (Filter, MetricQuery, Related, RowCount, RowsQuery, parse_query, rejection_reason,
                             schema_text)

COMPARISON = re.compile(r"\b(?:more than|less than|greater than|fewer than|over|under|at least|at most|above|below|"
                        r"exceeding)\s+\$?\d[\d,.]*", re.I)
DATE_TYPES = ("Date", "DateTime", "DateTimeTz")
COUNT = re.compile(r"\b(how many|count|number of)\b", re.I)


def routing_of(ranking: dict, chosen: str | None = None, reason: str | None = None) -> dict:
    """How the planner arrived at its dataset, for the answer and the developer trace."""
    chosen = chosen or next((c["ref"] for c in ranking["candidates"] if c["chosen"]), None)
    return {"decision": "dataset", "chosen": chosen, "reason": reason or ranking["reason"],
        "fallback": ranking["fallback"], "mode": ranking["mode"], "candidates": ranking["candidates"][:8]}


def plan_rule_based(question: str, model: Model, domain_id: str | None = None, *, ranking: dict | None = None,
                    dense: bool = True) -> dict:
    domain = model.get("domain", domain_id or model.default_domain() or "") or {}
    if ranking is None:
        ranking = rank_datasets(question, model, domain.get("name"), dense=dense)
    base = ranking["dataset"]
    if not base:
        raise PlanError("No datasets are published in this domain yet")
    notes: list[str] = [ranking["reason"]] if ranking["fallback"] else []
    consumed: list[tuple[int, int]] = []

    base_filters: dict[tuple[str, bool], Filter] = {}
    rel_filters: dict[tuple[str, bool], list[Filter]] = {}
    related = model.relationships_of(base["name"])

    def add_filter(scope: str | None, field_id: str, literal: str, negated: bool, how: str | None):
        if scope is None:
            key = (field_id, negated)
            f = base_filters.setdefault(key, Filter(field=field_id, op="not_in" if negated else "in", resolved_from=how))
            if literal not in f.values:
                f.values.append(literal)
        else:
            lst = rel_filters.setdefault((scope, negated), [])
            f = next((x for x in lst if x.field == field_id), None)
            if not f:
                f = Filter(field=field_id, resolved_from=how)
                lst.append(f)
            if literal not in f.values:
                f.values.append(literal)

    # 1. identifiers (explicitly named field first, then the domain default)
    ident = domain.get("identifier_default") if domain else None
    if ident:
        for m in re.finditer(r"\b[\w-]+\b", question):
            tok = m.group(0)
            if not re.fullmatch(ident["pattern"], tok):
                continue
            before = question[max(0, m.start() - 30): m.start()].lower()
            named = next(
                (f for f in base["fields"]
                 if f["label"].lower() in before and not f.get("value_mapping")),
                None,
            )
            consumed.append((m.start(), m.end()))
            if named:
                add_filter(None, named["name"], tok, False, f"named in question: {named['label']}")
                notes.append(f'Interpreted "{tok}" as {named["label"]} because the question names it.')
                continue
            ds_id, field_id = ident["field"].split(".", 1)
            if ds_id == base["name"]:
                label = model.field(ds_id, field_id)["label"]
                add_filter(None, field_id, tok, False, f"bare identifier → domain default: {label}")
                notes.append(f'Interpreted "{tok}" as {label} (domain default for bare identifiers).')
            else:
                rel = next((r for r, other in related if other == ds_id), None)
                if rel:
                    add_filter(rel["name"], field_id, tok, False, "bare identifier → domain default")
                else:
                    notes.append(f'Could not apply identifier default to "{tok}" from {base["label"]}.')

    # 2. explicit dates, on the one date field the question names or the dataset has
    date_filters: list[Filter] = []
    conditions, unapplied = find_dates(question, consumed)
    date_fields = [f for f in base["fields"] if f.get("datatype") in DATE_TYPES]
    if conditions:
        ql = question.lower()
        named = [f for f in date_fields if f["label"].lower() in ql or f["name"].replace("_", " ") in ql]
        target = named[0] if len(named) == 1 else date_fields[0] if len(date_fields) == 1 and not named else None
        for c in conditions:
            consumed.append(c.span)
            if target:
                date_filters.append(Filter(field=target["name"], op=c.op, values=c.values,
                                           resolved_from=f'"{c.text}" → {target["label"]}'))
            elif date_fields:
                notes.append(f'The condition "{c.text}" was not applied: {base["label"]} has several date fields '
                             f'({", ".join(f["label"] for f in date_fields)}). Name the one you mean.')
            else:
                notes.append(f'The condition "{c.text}" was not applied: {base["label"]} has no date field.')
    for text in unapplied:
        notes.append(f'The condition "{text}" was not applied. Write dates out, such as 2025-09-01 or '
                     f'1st September 2025, or use the LLM planner.')
    for m in COMPARISON.finditer(question):
        if not any(m.start() < end and m.end() > start for start, end in consumed):
            notes.append(f'The condition "{m[0]}" was not applied: the rule-based planner applies stored values, '
                         f'identifiers and dates. Use the LLM planner for comparisons.')

    # 3. vocabulary values and aliases
    for scope, field_id, literals, _, negated, how in values.bind(question, model, base, consumed):
        for literal in literals:
            add_filter(scope, field_id, literal, negated, how)

    # 4. conditions on related datasets keep (or, when negated, drop) rows that have a match
    relations = [Related(relationship=rel_name, exists=not negated, where=filters)
                 for (rel_name, negated), filters in rel_filters.items()]

    # 5. aggregation
    aggregate = None
    if COUNT.search(question):
        group_by = []
        m = re.search(r"\bby ([\w\s]+?)(?:\s+(?:in|for|with|where)\b|[?.!]|$)", question, re.I)
        if m:
            phrase = m.group(1).strip().lower()
            f = next((f for f in base["fields"]
                      if phrase in (f["label"].lower(), f["name"].replace("_", " "))
                      or f["label"].lower().endswith(phrase)), None)
            if f:
                group_by.append(f["name"])
            else:
                notes.append(f'Could not find a field for "by {phrase}".')
        aggregate = RowCount(group_by=group_by)

    if ranking["fallback"] and not ranking["named"] and not (base_filters or date_filters or relations):
        # Nothing was understood: no catalog text matched, no dataset is named and no condition was found.
        # Listing every row of a default dataset would read as an answer to a question that was not asked.
        tracing.add_step("Declined", data={"reason": ranking["reason"]})
        raise unanswerable(domain, ranking, "rules")
    query = RowsQuery(dataset=base["name"], filters=[*base_filters.values(), *date_filters], related=relations,
                      count=aggregate)
    return {"query": query, "notes": notes, "planner": "rules", "routing": routing_of(ranking)}


class Unanswerable(PlanError):
    """Nothing in the domain answers the question. Carries questions the domain does answer, and what the
    model that declined it was shown of the conversation (see `plan_llm`)."""
    def __init__(self, message: str, planner: str, examples: list[str], trace: dict | None = None):
        super().__init__(message)
        self.planner, self.examples, self.trace = planner, examples, trace
        self.conversation: dict | None = None


class _Declined(Exception):
    """The model answered that the listed datasets cannot answer the question."""


# Datasets an "unanswerable" message names before it counts the rest.
HOLDS_NAMED = 8


def unanswerable(domain: dict, ranking: dict, planner: str, reason: str = "", trace: dict | None = None) -> Unanswerable:
    total = ranking.get("total", len(ranking["candidates"]))
    named = ranking["candidates"] if total <= HOLDS_NAMED else ranking["candidates"][:HOLDS_NAMED]
    labels = sorted(c["label"] for c in named)
    if total > len(labels):
        labels.append(f"{total - len(labels)} more datasets")
    holds = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
    catalog = f"the {domain['label']} catalog" if domain.get("label") else "this catalog"
    reason = " ".join(reason.split())[:300]
    if reason and reason[-1] not in ".!?":
        reason += "."
    message = f"{reason or f'Nothing in the question matches {catalog}.'} {catalog[0].upper() + catalog[1:]} holds {holds}."
    examples = [text for text in (domain.get("ai_context") or {}).get("examples") or [] if isinstance(text, str)][:4]
    return Unanswerable(message, planner, examples, trace)


class PlannerFailed(ValueError):
    """The model's plan failed twice; carries what it was shown and what it returned."""
    def __init__(self, message: str, trace: dict):
        super().__init__(message)
        self.trace = trace


SYSTEM = (
    "You convert business questions into a typed semantic query over a catalog. Never write SQL. "
    "Use only the dataset, field, relationship and metric names and the stored codes listed. Use `related` "
    "to keep rows that have (exists: true) or have no (exists: false) a match across a relationship, and "
    "`include` only to show the related rows' columns: to count or measure rows by a condition on a related "
    "dataset, use `related`. Filters on a related dataset go in that step's `where`, on that dataset's "
    "fields. Use a metric query when a listed metric measures what is asked. Any field can be filtered: "
    "use gt, gte, lt, lte or between for numbers and dates, and resolve written or relative dates against "
    "today's date. People name things by other words than the catalog's: a field, metric, relationship or "
    "concept lists them after `also called`, and a value after `also:`. When the catalog lists values named in "
    "the question, filter on the stored codes it gives for each, on the field it names. Filter a field that "
    "lists values by stored codes; for a value among the ones a field counts but does not list, write its "
    "business label. Never invent a code. Schema: {schema}. When the listed datasets cannot answer the question, do not pick the "
    'nearest one: respond with {{"type": "none", "reason": str}}, the reason one sentence on what the catalog '
    "lacks. Respond with the JSON object only."
)


# Added to the planner's instructions only when a conversation is shown, so a question asked on its own is
# planned from the same prompt as before.
CONTINUES = (
    " The question may continue the conversation shown before it. When it leaves something unsaid (the dataset, "
    "a filter, a grouping, a period), take that from the latest earlier plan and change only what the question "
    "asks to change. When the question stands on its own, ignore the conversation. Add \"uses_conversation\": "
    "true to the JSON object when the plan depends on the conversation."
)
# Room kept free of conversation for the one repair attempt: the rejected plan and the request to correct it.
REPAIR_RESERVE = 1024
# Datasets of the earlier plan described in full ahead of what the question alone ranks.
CARRIED = 2


def _flagged(text: str) -> tuple[object, bool]:
    """The model's JSON without `uses_conversation`, which is said about the plan and is not part of it."""
    plan = json.loads(text)
    used = isinstance(plan, dict) and plan.pop("uses_conversation", None) is True
    return plan, used


def _carried(model: Model, plan: dict | None) -> list[str]:
    """The datasets an earlier plan read: its own, then the first it reached across a relationship, by a step or
    by a group or dimension that names a related field."""
    if not plan:
        return []
    names = []
    if plan.get("type") == "metric":
        first = (plan.get("metrics") or [{}])[0]
        metric = model.get("metric", first.get("metric", "") if isinstance(first, dict) else str(first))
        try:
            names.append(metric_home(model, metric) if metric else None)
        except PlanError:
            pass
    elif plan.get("type") == "rows":
        names.append(plan.get("dataset"))
    for key in ("related", "include"):
        for item in plan.get(key) or []:
            rel = model.get("relationship", item.get("relationship", "")) if isinstance(item, dict) else None
            names += [rel["from"], rel["to"]] if rel else []
    base = model.dataset(names[0]) if names and names[0] else None
    count = plan.get("count") if plan.get("type") == "rows" else None
    grouped = (count.get("group_by") if isinstance(count, dict) else None) or plan.get("dimensions") or []
    for spec in grouped if base else ():
        try:
            names.append(resolve_field(model, base, spec.get("field", "") if isinstance(spec, dict) else str(spec)).dataset["name"])
        except PlanError:
            pass
    known = [n for n in dict.fromkeys(names) if n and model.get("dataset", n)]
    return known[:CARRIED]


# Filter operators that compare a field with listed values, and whether each excludes them.
_LISTED = {"in": False, "not_in": True, "eq": False, "ne": True}


def _home(query, model: Model) -> dict | None:
    """The dataset a rows or metric query starts from."""
    if isinstance(query, MetricQuery):
        metric = model.get("metric", query.metrics[0].metric)
        return model.dataset(metric_home(model, metric)) if metric else None
    return model.dataset(query.dataset) if isinstance(query, RowsQuery) else None


def _filter_scopes(query, model: Model, base: dict) -> list[tuple]:
    """Each list of filters of a query: the relationship it is across (None for the home dataset), the dataset
    whose fields it names, whether the step excludes its matches, and the filters."""
    def across(name: str) -> dict | None:
        rel = model.relationship(name)
        return model.dataset(rel["to"] if rel["from"] == base["name"] else rel["from"]) if rel else None

    scopes = [(None, base, False, query.filters)]
    scopes += [(r.relationship, across(r.relationship), not r.exists, r.where) for r in query.related]
    scopes += [(i.relationship, across(i.relationship), False, i.where) for i in getattr(query, "include", [])]
    return scopes


def written_as_given(query, model: Model) -> list[str]:
    """Notes for an empty answer to a model's plan: the text it compared with a field that lists no values.

    A field without a value mapping gives a model nothing to choose a stored value from, so it writes what the
    question says ("Texas" where the column holds TX). That matches nothing, and an empty answer then reads as
    "there are none". Nothing can be resolved here, so the answer says what was compared. Keys and numbers are
    left out: an identifier that finds nothing is a plain answer."""
    base = _home(query, model)
    if not base:
        return []
    notes = []
    for _, ds, excluded, filters in _filter_scopes(query, model, base):
        keys = set((ds or {}).get("primary_key") or [])
        for f in filters:
            field = next((x for x in ds["fields"] if x["name"] == f.field), None) if ds else None
            if not field or f.op not in ("in", "eq") or excluded or field.get("value_mapping") or f.field in keys:
                continue
            text = [v for v in f.values if isinstance(v, str) and re.search(r"[^\W\d_]", v)]
            if text:
                notes.append(f"Nothing matched. {field['label']} lists no values in the catalog, so "
                             + ", ".join(f'"{v}"' for v in text[:5]) + " was compared as written; the data may "
                             "store it another way.")
    return notes


def hold_values(query, model: Model, question: str = "") -> list[str]:
    """Hold the filters of a plan on fields with a value mapping to the mapping's stored codes.

    A model, or a caller, can write a value by its business label or a synonym, or a code in the wrong case.
    Sent to the source as written, that matches no row and the answer is empty without a reason. So for `in`,
    `not_in`, `eq` and `ne` on a mapped field: a stored code stays; a label or synonym of the field's mapping
    becomes its codes, and so does a code in another case that one code matches (`values.Lexicon.resolve`); any
    other value stays, with a note, since a mapping can be incomplete. A value `question` names decides which
    codes it covers: every code of a label, or the one code written. `eq` and `ne` become `in` and `not_in` when
    they end with several codes.

    Returns notes for the person: values that are not listed, and, for a rows query, values the question names
    that no filter of the plan uses. Nothing is added to the plan."""
    base = _home(query, model)
    if not base or not model.elements.get("value_mapping"):
        return []
    lexicon = values.lexicon(model)
    matches = list(values.bind(question, model, base, [])) if question else []
    applied: set[int] = set()
    notes: list[str] = []

    def across(name: str) -> dict | None:
        rel = model.relationship(name)
        return model.dataset(rel["to"] if rel["from"] == base["name"] else rel["from"]) if rel else None

    for scope, ds, excluded, filters in _filter_scopes(query, model, base):
        for f in filters:
            field = next((x for x in ds["fields"] if x["name"] == f.field), None) if ds else None
            mapping = (field or {}).get("value_mapping")
            if f.op not in _LISTED or not model.value_mapping(mapping):
                continue
            given, how = [], []
            for value in f.values:
                found = lexicon.resolve(mapping, value)
                if found:
                    given += found[1]
                    how.append(f'"{value}" → {found[0]} ({", ".join(found[1])})')
                    continue
                given.append(str(value))
                if not lexicon.is_code(mapping, value):
                    notes.append(f'"{value}" is not a listed value of {field["label"]}; it was used as written.')
            # A value the question names decides its codes: every code of the label, or the one code written.
            said = [n for n, (owner, name, _, group, _, _) in enumerate(matches)
                    if (owner, name) == (scope, f.field) and set(given).intersection(group)]
            applied.update(said)
            agreeing = [matches[n] for n in said if matches[n][4] == (_LISTED[f.op] != excluded)]
            if agreeing:
                covered = {code for match in agreeing for code in match[3]}
                given = [code for match in agreeing for code in match[2]] + [v for v in given if v not in covered]
            given = list(dict.fromkeys(given))
            if given != [str(v) for v in f.values]:
                f.values = given
                if how and not f.resolved_from:
                    f.resolved_from = "; ".join(how)
            if f.op in ("eq", "ne") and len(f.values) > 1:
                f.op = "in" if f.op == "eq" else "not_in"
    if isinstance(query, RowsQuery):
        grouped = set()  # (relationship or None, field) of each group: a value grouped by is not one left out
        for spec in query.count.group_by if query.count else ():
            try:
                found = resolve_field(model, base, spec)
                grouped.add((found.relationship and found.relationship["name"], found.field["name"]))
            except PlanError:
                pass
        for n, (owner, name, _, _, _, how) in enumerate(matches):
            if n in applied or (owner, name) in grouped:
                continue
            phrase, _, meaning = how.partition(" → ")
            holder = base if owner is None else across(owner)
            label = (model.field(holder["name"], name) or {}).get("label", name) if holder else name
            notes.append(f"The question says {phrase}, which is {meaning.rpartition(' (')[0]} in {label}; "
                         f"this answer does not filter on it.")
    return notes


def _validated(question: str, model: Model, plan):
    """The typed query of a model's plan and the notes of `hold_values`, or the reason the plan is refused."""
    if isinstance(plan, dict) and plan.get("type") == "none":
        raise _Declined(plan["reason"] if isinstance(plan.get("reason"), str) else "")
    query = parse_query(plan)
    if not isinstance(query, (RowsQuery, MetricQuery)):
        raise ValueError("The planner proposes rows or metric queries")
    normalize_fields(query, model)  # before the values are held: a filter is found by its field's bare name
    notes = hold_values(query, model, question)
    compile_semantic(query, model)
    return query, notes


def _conversation_block(shown) -> str:
    lines = ["Conversation so far, oldest first. A plan is what its question was answered with."]
    for entry in shown.shown:
        lines.append(("Q (in brief): " if entry.form == "excerpt" else "Q: ") + entry.question)
        if entry.answer:
            lines.append(entry.answer)
    if shown.omitted:
        lines.insert(1, f"({shown.omitted} earlier turns are not shown.)")
    return "\n".join(lines)


def plan_llm(question: str, model: Model, domain_id: str | None, examples: list[dict], *,
             ranking: dict | None = None, today: str | None = None, history=None) -> dict:
    """Ask the chat model for a typed query. The context leads with the datasets retrieval ranked best for
    the question. A plan that fails to parse or compile is sent back once with the error. The model may
    decline a question the datasets cannot answer; that is final and raises Unanswerable.

    `history` is the conversation the question may continue (`conversation.Thread`). Its turns are shown
    before the question within the answering agent's history budget and the room the request has left, and
    the datasets of its latest plan are described in full, since a short follow-up ranks nothing well alone."""
    from datetime import date
    from .cards import planner_context
    if ranking is None:
        ranking = rank_datasets(question, model, domain_id)
    ranked = [refs.parse(c["ref"])[1] for c in ranking["candidates"]]
    earlier = [turn for turn in (history.earlier if history else []) if conversation.answered(turn)]
    carried = _carried(model, next((turn.plan for turn in reversed(earlier) if turn.plan), None))
    if carried:
        # A dataset the question names stays first. The ranking itself is left as the question ranked it.
        ranked = list(dict.fromkeys((ranked[:1] if ranking.get("named") else []) + carried + ranked))
    catalog, full = planner_context(model, domain_id, ranked, today or date.today().isoformat(), question=question,
                                    matched=ranking.get("matched") or ())
    system = SYSTEM.format(schema=schema_text(metrics=bool(model.all("metric"))))
    shots = "\n".join(f"Q: {e['question']}\nExpected operations: {json.dumps(e['expects'])}" for e in examples[:5])
    chat_model = ai.current().chat
    if chat_model is None or not chat_model.capabilities.json_output:
        raise InvalidRequestError("The planner requires a chat model with JSON output")
    caps = chat_model.capabilities

    def prompt(block: str = ""):
        said = system + (CONTINUES if block else "")
        asks = f"Catalog:\n{catalog}\n\nVerified examples:\n{shots}\n\n" + (f"{block}\n\n" if block else "") + f"Question: {question}"
        if caps.system_prompt:
            return said, asks, [Message.from_text("system", said), Message.from_text("user", asks)]
        return said, asks, [Message.from_text("user", said + "\n\n" + asks)]

    system, user, messages = prompt()
    shown = None
    with accounting.run("planner", domain=domain_id) as meter:
        if earlier:
            with tracing.span("Conversation") as step:
                # The conversation takes what the rest of the prompt leaves, so it is never why a request is too large.
                capacity = meter.limits.capacity(meter.profile, tools=False)
                room = capacity - meter.estimate(ChatRequest(tuple(messages), json_output=True)).tokens - REPAIR_RESERVE
                shown = conversation.window(conversation.answer_units(earlier), conversation.policy("answering"),
                                            meter.text_tokens, room=room, total=history.total)
                step.update(**shown.counts(), carried=[model.ref(name) for name in carried])
                tracing.attach(conversation=[{"tier": entry.form, "question": entry.question, "answer": entry.answer}
                                             for entry in shown.shown])
            if shown.sent:
                system, user, messages = prompt(_conversation_block(shown))
        trace = {"system": system, "context": user, "datasets": full, "attempts": []}
        used = False
        for attempt in range(2):
            with tracing.span("Model call", kind="model", attempt=attempt + 1):
                reply = meter.complete(ChatRequest(tuple(messages), json_output=True)).message
                for summary in reply.reasoning:
                    progress.thought(summary, "reasoning")
                text = reply.text
            try:
                plan, flagged = _flagged(text)
                query, held = _validated(question, model, plan)
                used = bool(shown and shown.sent) and flagged
            except _Declined as exc:
                trace["attempts"].append({"output": text, "error": None, "declined": True})
                tracing.add_step("Declined", attempt=attempt + 1, data={"output": text, "reason": str(exc)})
                domain = model.get("domain", domain_id or model.default_domain() or "") or {}
                declined = unanswerable(domain, ranking, "llm", str(exc), trace)
                declined.conversation = {**shown.counts(), "used": False} if shown else None
                raise declined from None
            except (ValueError, TypeError, KeyError, PlanError) as exc:
                error = rejection_reason(exc)
                trace["attempts"].append({"output": text, "error": error})
                # The run keeps the whole reason. The model and the person are told the fields at fault.
                tracing.add_step("Plan rejected", status="error", attempt=attempt + 1,
                                 data={"output": text, "error": str(exc).strip()[:2000] or error})
                if attempt:
                    raise PlannerFailed(error, trace) from exc
                repair = (f"That plan failed: {error}. Return a corrected JSON object only, using only the "
                          f"names and codes listed.")
                if caps.multi_turn:
                    # The message as it was returned: its provider data carries the model's own state forward.
                    messages += [reply, Message.from_text("user", repair)]
                else:
                    messages = [Message.from_text("user", messages[-1].text + f"\n\nYour answer: {text}\n\n{repair}")]
                continue
            trace["attempts"].append({"output": text, "error": None})
            notes = ["Planned by LLM; validated by the compiler."]
            if attempt:
                notes.append(f"The first plan was corrected after this error: {trace['attempts'][0]['error']}")
            notes += held
            return {"query": query, "notes": notes, "planner": "llm", "llm": trace, "carried": carried,
                    "conversation": {**shown.counts(), "used": used} if shown else None}
    raise AssertionError("unreachable")


READ_ALONE = "Earlier turns of the conversation were not used: the rule-based planner reads each question on its own."


def plan_question(question: str, model: Model, domain_id: str | None = None, prefer_llm: bool = False, *,
                  dense: bool = True, history=None) -> dict:
    """Plan a question. `history` is the conversation it may continue (see `plan_llm`); only the model
    planner reads it, and a plan made by the rules says so."""
    domain = model.get("domain", domain_id or model.default_domain() or "") or {}
    with tracing.span("Rank datasets") as step:
        ranking = rank_datasets(question, model, domain.get("name"), dense=dense)
        step.update(chosen=ranking["dataset"]["name"] if ranking["dataset"] else None)
    with tracing.span("Plan") as step:
        try:
            planned = _plan(question, model, domain_id, prefer_llm, ranking, history)
        except Unanswerable as exc:
            step.update(planner=exc.planner, declined=True)
            tracing.set_planner({"used": exc.planner, "requested": "llm" if prefer_llm else "rules", "llm": exc.trace})
            raise
        step.update(planner=planned["planner"])
        tracing.set_planner({"used": planned["planner"], "requested": "llm" if prefer_llm else "rules",
                             "llm": planned.get("llm")})
    if planned["planner"] == "rules" and history and any(conversation.answered(turn) for turn in history.earlier):
        planned["notes"].append(READ_ALONE)
    return planned


def _plan(question: str, model: Model, domain_id: str | None, prefer_llm: bool, ranking: dict, history=None) -> dict:
    chat_model = ai.current().chat
    if prefer_llm and chat_model and chat_model.capabilities.json_output:
        try:
            examples = [e for e in model.all("test") if not domain_id or e["domain"] == domain_id]
            planned = plan_llm(question, model, domain_id, examples, ranking=ranking, history=history)
            query = planned["query"]
            chosen = model.ref(query.dataset) if isinstance(query, RowsQuery) else None
            carried = [model.ref(name) for name in planned.pop("carried")]
            continued = chosen in carried and chosen not in [c["ref"] for c in ranking["candidates"] if c["chosen"]]
            planned["routing"] = routing_of(ranking, chosen, "Continued from the previous answer's dataset." if continued
                                            else "The model chose from the ranked datasets.")
            if carried:
                planned["routing"]["carried"] = carried
            return planned
        except Unanswerable:
            raise  # a decline is an answer, not a failure for the rules to make up for
        except PlannerFailed as exc:
            res = plan_rule_based(question, model, domain_id, ranking=ranking)
            res["notes"].insert(0, f"The model's plan failed twice ({exc}). Used the rule-based planner.")
            tracing.attach(fallback=res["notes"][0])
            res["llm"] = exc.trace
            return res
        except BudgetStop as exc:
            res = plan_rule_based(question, model, domain_id, ranking=ranking)
            res["notes"].insert(0, f"{exc} Used the rule-based planner.")
            tracing.attach(fallback=res["notes"][0])
            return res
        except (ProviderError, ValueError, TypeError, KeyError, PlanError):
            res = plan_rule_based(question, model, domain_id, ranking=ranking)
            res["notes"].insert(0, "The model could not produce a valid plan. Used the rule-based planner.")
            tracing.attach(fallback=res["notes"][0])
            return res
    return plan_rule_based(question, model, domain_id, ranking=ranking)
