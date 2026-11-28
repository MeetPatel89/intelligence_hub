"""Turn a business question into a typed Plan.

The rule-based planner is deliberately simple and deterministic: it resolves dataset names, identifier
tokens (via the domain's identifier default), and vocabulary values/aliases. An optional LLM planner
produces the same Plan type; both go through the same compiler validation.
"""

from __future__ import annotations

import json
import re

from ihub_core import ChatRequest, InvalidRequestError, Message, ProviderError

from . import accounting, ai
from .budgets import BudgetStop
from .compiler import Aggregate, Filter, Plan, PlanError, RelStep, compile_plan
from .describe import USE_SHORT
from .model import Model

NEGATION = re.compile(r"\b(without|no|not|excluding|except)\b[\w\s]{0,20}$", re.I)
COUNT = re.compile(r"\b(how many|count|number of)\b", re.I)


def _terms(ds: dict) -> list[str]:
    label = ds["label"].lower()
    terms = {label, ds["id"].replace("_", " ")}
    if label.endswith("s"):
        terms.add(label[:-1])
    return sorted(terms, key=len, reverse=True)


def _choose_dataset(question: str, datasets: list[dict]) -> dict | None:
    ql = question.lower()
    best, best_pos = None, None
    for ds in datasets:
        for t in _terms(ds):
            m = re.search(rf"\b{re.escape(t)}\b", ql)
            if m and (best_pos is None or m.start() < best_pos):
                best, best_pos = ds, m.start()
    return best or (datasets[0] if datasets else None)


def _vocabulary_matches(question, model, base, consumed):
    """Resolve the longest terms first. A label covers its entire set and a source literal covers itself."""
    cands = []
    scopes = [(None, base)] + [(r["id"], model.dataset(r["to"])) for r in base["relationships"]]
    for scope, ds in scopes:
        if not ds:
            continue
        for f in ds["fields"]:
            vocab = model.vocab(f.get("values"))
            if not vocab:
                continue
            for v in vocab["values"]:
                if not v["literals"]:
                    continue
                for phrase in [v["label"], *v.get("aliases", [])]:
                    cands.append((phrase, False, scope, f["id"], v["literals"], v))
                for literal in v["literals"]:
                    if len(literal) >= 2:
                        cands.append((literal, True, scope, f["id"], [literal], v))
    cands.sort(key=lambda c: (-len(c[0]), c[2] is not None))
    for phrase, case_sensitive, scope, field_id, literals, value in cands:
        flags = 0 if case_sensitive else re.I
        for m in re.finditer(rf"(?<![\w&]){re.escape(phrase)}(?![\w&])", question, flags):
            if any(m.start() < end and m.end() > start for start, end in consumed):
                continue
            consumed.append((m.start(), m.end()))
            negated = bool(NEGATION.search(question[: m.start()]))
            how = f'"{m.group(0)}" → {value["label"]} ({", ".join(literals)})'
            yield scope, field_id, literals, value["literals"], negated, how


def plan_rule_based(question: str, model: Model, domain_id: str | None = None) -> dict:
    domain = model.get("domain", domain_id or model.default_domain() or "") or {}
    datasets = model.datasets(domain.get("id")) if domain else model.datasets()
    base = _choose_dataset(question, datasets)
    if not base:
        raise PlanError("No datasets are published in this domain yet")
    notes: list[str] = []
    consumed: list[tuple[int, int]] = []

    base_filters: dict[tuple[str, bool], Filter] = {}
    rel_filters: dict[tuple[str, bool], list[Filter]] = {}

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
                 if f["label"].lower() in before and not f.get("values")),
                None,
            )
            consumed.append((m.start(), m.end()))
            if named:
                add_filter(None, named["id"], tok, False, f"named in question: {named['label']}")
                notes.append(f'Interpreted "{tok}" as {named["label"]} because the question names it.')
                continue
            ds_id, field_id = ident["field"].split(".", 1)
            if ds_id == base["id"]:
                label = model.field(ds_id, field_id)["label"]
                add_filter(None, field_id, tok, False, f"bare identifier → domain default: {label}")
                notes.append(f'Interpreted "{tok}" as {label} (domain default for bare identifiers).')
            else:
                rel = next((r for r in base["relationships"] if r["to"] == ds_id), None)
                if rel:
                    add_filter(rel["id"], field_id, tok, False, "bare identifier → domain default")
                else:
                    notes.append(f'Could not apply identifier default to "{tok}" from {base["label"]}.')

    # 2. vocabulary values and aliases
    for scope, field_id, literals, _, negated, how in _vocabulary_matches(question, model, base, consumed):
        for literal in literals:
            add_filter(scope, field_id, literal, negated, how)

    # 3. relationship uses
    relations = []
    for (rel_id, negated), filters in rel_filters.items():
        rel = next(r for r in base["relationships"] if r["id"] == rel_id)
        prefs = ["exclude"] if negated else ["qualify", "expand", "enrich"]
        use = next((u for u in prefs if u in rel["uses"]), None)
        if not use:
            notes.append(f"“{rel['label']}” allows {', '.join(USE_SHORT[u] for u in rel['uses'])} only; "
                         f"could not apply this condition.")
            continue
        if use != prefs[0]:
            notes.append(f"“{rel['label']}” does not allow {USE_SHORT[prefs[0]]}; used {USE_SHORT[use]} instead.")
        relations.append(RelStep(relationship=rel_id, use=use, filters=filters))

    # 4. aggregation
    aggregate = None
    if COUNT.search(question):
        group_by = []
        m = re.search(r"\bby ([\w\s]+?)(?:\s+(?:in|for|with|where)\b|[?.!]|$)", question, re.I)
        if m:
            phrase = m.group(1).strip().lower()
            f = next((f for f in base["fields"]
                      if phrase in (f["label"].lower(), f["id"].replace("_", " "))
                      or f["label"].lower().endswith(phrase)), None)
            if f:
                group_by.append(f["id"])
            else:
                notes.append(f'Could not find a field for "by {phrase}".')
        aggregate = Aggregate(group_by=group_by)

    plan = Plan(dataset=base["id"], filters=list(base_filters.values()), relations=relations, aggregate=aggregate)
    return {"plan": plan, "notes": notes, "planner": "rules"}


def _catalog_brief(model: Model, domain_id: str | None) -> str:
    lines = []
    dom = model.get("domain", domain_id) if domain_id else None
    if dom and dom.get("identifier_default"):
        lines.append(f"Bare identifiers matching /{dom['identifier_default']['pattern']}/ mean "
                     f"{dom['identifier_default']['field']}.")
    for ds in model.datasets(domain_id):
        lines.append(f"DATASET {ds['id']} ({ds['label']}): {ds['row_meaning']}")
        for f in ds["fields"]:
            vocab = model.vocab(f.get("values"))
            vals = ""
            if vocab:
                vals = " values: " + "; ".join(f"{v['label']}={v['literals']}" for v in vocab["values"])
            lines.append(f"  field {f['id']} ({f['label']}){vals}")
        for r in ds["relationships"]:
            lines.append(f"  relationship {r['id']} -> {r['to']} uses={r['uses']} cardinality={r['cardinality']}")
    return "\n".join(lines)


def plan_llm(question: str, model: Model, domain_id: str | None, examples: list[dict]) -> dict:
    system = (
        "You convert business questions into a JSON query plan over a semantic catalog. "
        "Use only dataset, field, relationship ids and source literals listed. Relationship uses must be "
        "one of the relationship's allowed uses. Filters on related datasets go inside the relation step. "
        'Schema: {"dataset": str, "filters": [{"field": str, "op": "in"|"not_in"|"is_null"|"not_null", '
        '"values": [str]}], "relations": [{"relationship": str, "use": "qualify"|"exclude"|"enrich"|"expand", '
        '"filters": [...]}], "columns": [str], "aggregate": null | {"count": true, "group_by": [str]}}. '
        "Respond with the JSON object only."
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
    plan = Plan.model_validate(json.loads(text))
    base = model.dataset(plan.dataset)
    if base:
        # The catalog decides which raw codes a named value covers, including
        # case-sensitive raw literals. Keep other LLM-inferred constraints.
        matches = list(_vocabulary_matches(question, model, base, []))
        scopes = [(None, False, plan.filters)] + [(r.relationship, r.use == "exclude", r.filters) for r in plan.relations]
        for scope, excluded, filters in scopes:
            for f in filters:
                if f.op not in ("in", "not_in"):
                    continue
                negated_filter = not excluded if f.op == "not_in" else excluded
                replacements = [(literals, group) for owner, field, literals, group, negated, _ in matches
                                if (owner, field, negated) == (scope, f.field, negated_filter)
                                and set(f.values).intersection(group)]
                if replacements:
                    covered = {v for _, group in replacements for v in group}
                    codes = [v for literals, _ in replacements for v in literals]
                    f.values = list(dict.fromkeys(codes + [v for v in f.values if v not in covered]))
    compile_plan(plan, model)
    return {"plan": plan, "notes": ["Planned by LLM; validated by the compiler."], "planner": "llm"}


def plan_question(question: str, model: Model, domain_id: str | None = None, prefer_llm: bool = False) -> dict:
    chat_model = ai.current().chat
    if prefer_llm and chat_model and chat_model.capabilities.json_output:
        try:
            examples = [e for e in model.all("verified_example") if not domain_id or e["domain"] == domain_id]
            return plan_llm(question, model, domain_id, examples)
        except BudgetStop as exc:
            res = plan_rule_based(question, model, domain_id)
            res["notes"].insert(0, f"{exc} Used the rule-based planner.")
            return res
        except (ProviderError, ValueError, TypeError, KeyError, PlanError):
            res = plan_rule_based(question, model, domain_id)
            res["notes"].insert(0, "The model could not produce a valid plan. Used the rule-based planner.")
            return res
    return plan_rule_based(question, model, domain_id)
