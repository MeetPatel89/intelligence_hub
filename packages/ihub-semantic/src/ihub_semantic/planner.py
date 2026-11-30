"""Turn a business question into a typed semantic query (see semantic_query.py).

The rule-based planner is deliberately simple and deterministic: it resolves dataset names, identifier
tokens (via the domain's identifier default), and value-mapping labels and synonyms. An optional LLM
planner proposes the same typed query; both go through the same compiler validation, and neither
writes SQL.
"""

from __future__ import annotations

import json
import re

from ihub_core import ChatRequest, InvalidRequestError, Message, ProviderError

from . import accounting, ai
from .budgets import BudgetStop
from .compiler import PlanError, compile_semantic, metric_home
from .model import Model, value_groups
from .routing import rank_datasets
from .semantic_query import Filter, MetricQuery, Related, RowCount, RowsQuery, parse_query, schema_text

NEGATION = re.compile(r"\b(without|no|not|excluding|except)\b[\w\s]{0,20}$", re.I)
COUNT = re.compile(r"\b(how many|count|number of)\b", re.I)


def _vocabulary_matches(question, model, base, consumed):
    """Resolve the longest terms first. A label covers every code that carries it; a code covers itself.

    Yields (relationship name or None for the base, field, matched codes, all codes of the label,
    negated, explanation)."""
    cands = []
    scopes = [(None, base)] + [(r["name"], model.dataset(other)) for r, other in model.relationships_of(base["name"])]
    for scope, ds in scopes:
        if not ds:
            continue
        for f in ds["fields"]:
            mapping = model.value_mapping(f.get("value_mapping"))
            if not mapping:
                continue
            groups = value_groups(mapping)
            synonyms: dict[str, set[str]] = {}
            for v in mapping["values"]:
                synonyms.setdefault(v["label"], set()).update(v.get("synonyms", []))
            for label, codes in groups.items():
                codes = [str(c) for c in codes]
                for phrase in [label, *sorted(synonyms[label])]:
                    cands.append((phrase, False, scope, f["name"], codes, codes, label))
                for code in codes:
                    if len(code) >= 2:
                        cands.append((code, True, scope, f["name"], [code], codes, label))
    cands.sort(key=lambda c: (-len(c[0]), c[2] is not None))
    for phrase, case_sensitive, scope, field_name, literals, group, label in cands:
        flags = 0 if case_sensitive else re.I
        for m in re.finditer(rf"(?<![\w&]){re.escape(phrase)}(?![\w&])", question, flags):
            if any(m.start() < end and m.end() > start for start, end in consumed):
                continue
            consumed.append((m.start(), m.end()))
            negated = bool(NEGATION.search(question[: m.start()]))
            how = f'"{m.group(0)}" → {label} ({", ".join(literals)})'
            yield scope, field_name, literals, group, negated, how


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

    # 2. vocabulary values and aliases
    for scope, field_id, literals, _, negated, how in _vocabulary_matches(question, model, base, consumed):
        for literal in literals:
            add_filter(scope, field_id, literal, negated, how)

    # 3. conditions on related datasets keep (or, when negated, drop) rows that have a match
    relations = [Related(relationship=rel_name, exists=not negated, where=filters)
                 for (rel_name, negated), filters in rel_filters.items()]

    # 4. aggregation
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

    query = RowsQuery(dataset=base["name"], filters=list(base_filters.values()), related=relations, count=aggregate)
    return {"query": query, "notes": notes, "planner": "rules", "routing": routing_of(ranking)}


def _catalog_brief(model: Model, domain_id: str | None) -> str:
    from .cards import catalog_brief
    return catalog_brief(model, domain_id)


def plan_llm(question: str, model: Model, domain_id: str | None, examples: list[dict]) -> dict:
    system = (
        "You convert business questions into a typed semantic query over a catalog. Never write SQL. "
        "Use only the dataset, field, relationship and metric names and the stored codes listed. Use `related` "
        "to keep rows that have (exists: true) or have no (exists: false) a match across a relationship, and "
        "`include` only to show the related rows' columns. Filters on a related dataset go in that step's "
        "`where`. Use a metric query when a listed metric measures what is asked. "
        f"Schema: {schema_text(metrics=bool(model.all('metric')))}. Respond with the JSON object only."
    )
    shots = "\n".join(f"Q: {e['question']}\nExpected operations: {json.dumps(e['expects'])}" for e in examples[:5])
    user = f"Catalog:\n{_catalog_brief(model, domain_id)}\n\nVerified examples:\n{shots}\n\nQuestion: {question}"
    chat_model = ai.current().chat
    if chat_model is None or not chat_model.capabilities.json_output:
        raise InvalidRequestError("The planner requires a chat model with JSON output")
    if chat_model.capabilities.system_prompt:
        messages = (Message.from_text("system", system), Message.from_text("user", user))
    else:
        messages = (Message.from_text("user", system + "\n\n" + user),)
    with accounting.run("planner", domain=domain_id) as meter:
        text = meter.complete(ChatRequest(messages, json_output=True)).message.text
    query = parse_query(json.loads(text))
    if not isinstance(query, (RowsQuery, MetricQuery)):
        raise ValueError("The planner proposes rows or metric queries")
    if isinstance(query, MetricQuery):
        metric = model.get("metric", query.metrics[0].metric)
        base = model.dataset(metric_home(model, metric)) if metric else None
    else:
        base = model.dataset(query.dataset)
    if base:
        # The catalog decides which raw codes a named value covers, including
        # case-sensitive raw literals. Keep other LLM-inferred constraints.
        matches = list(_vocabulary_matches(question, model, base, []))
        scopes = [(None, False, query.filters)] + [(r.relationship, not r.exists, r.where) for r in query.related] + [
            (i.relationship, False, i.where) for i in getattr(query, "include", [])]
        for scope, excluded, filters in scopes:
            for f in filters:
                if f.op not in ("in", "not_in"):
                    continue
                negated_filter = not excluded if f.op == "not_in" else excluded
                values = [str(v) for v in f.values]
                replacements = [(literals, group) for owner, field, literals, group, negated, _ in matches
                                if (owner, field, negated) == (scope, f.field, negated_filter)
                                and set(values).intersection(group)]
                if replacements:
                    covered = {v for _, group in replacements for v in group}
                    codes = [v for literals, _ in replacements for v in literals]
                    f.values = list(dict.fromkeys(codes + [v for v in values if v not in covered]))
    compile_semantic(query, model)
    return {"query": query, "notes": ["Planned by LLM; validated by the compiler."], "planner": "llm"}


def plan_question(question: str, model: Model, domain_id: str | None = None, prefer_llm: bool = False, *,
                  dense: bool = True) -> dict:
    domain = model.get("domain", domain_id or model.default_domain() or "") or {}
    ranking = rank_datasets(question, model, domain.get("name"), dense=dense)
    chat_model = ai.current().chat
    if prefer_llm and chat_model and chat_model.capabilities.json_output:
        try:
            examples = [e for e in model.all("test") if not domain_id or e["domain"] == domain_id]
            planned = plan_llm(question, model, domain_id, examples)
            query = planned["query"]
            chosen = model.ref(query.dataset) if isinstance(query, RowsQuery) else None
            planned["routing"] = routing_of(ranking, chosen, "The model chose from the ranked datasets.")
            return planned
        except BudgetStop as exc:
            res = plan_rule_based(question, model, domain_id, ranking=ranking)
            res["notes"].insert(0, f"{exc} Used the rule-based planner.")
            return res
        except (ProviderError, ValueError, TypeError, KeyError, PlanError):
            res = plan_rule_based(question, model, domain_id, ranking=ranking)
            res["notes"].insert(0, "The model could not produce a valid plan. Used the rule-based planner.")
            return res
    return plan_rule_based(question, model, domain_id, ranking=ranking)
