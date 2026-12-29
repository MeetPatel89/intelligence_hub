"""Answer questions against a model (published or draft) and run tests as regression checks."""

from __future__ import annotations

from collections import Counter
import re

from .compiler import PlanError, compile_semantic, normalize_fields
from . import conversation, tracing
from .db import QueryRejected, run_source_query
from .model import Model
from .planner import Unanswerable, hold_values, plan_question, written_as_given
from .semantic_query import Include, MetricQuery, Related, RowsQuery, VerifiedCall, parse_query, rejection_reason

USE_LABEL = {"qualify": "keep rows that have a match", "exclude": "keep rows that have no match",
             "enrich": "add related columns", "expand": "show each related row"}


def execute_query(query: RowsQuery | MetricQuery | VerifiedCall, model: Model) -> dict:
    """Compile a typed semantic query and run it on the source."""
    from .sources import active_source
    with tracing.span("Compile"):
        compiled = compile_semantic(query, model)
    limit = getattr(query, "limit", 1000)
    with tracing.span("Run SQL", dialect=compiled["dialect"]) as step:
        if compiled.get("native"):
            # A verified query runs as reviewed, in its own dialect.
            res = active_source().query(compiled["sql"], tuple(compiled["params"]), max_rows=limit, trace=True,
                                        dialect=compiled["dialect"], preserve_native=True)
            compiled["columns"] = [{"key": c, "label": c} for c in res["columns"]]
        else:
            res = run_source_query(compiled["sql"], compiled["params"], max_rows=limit, trace=True,
                                   dialect=compiled["dialect"])
        step.update(rows=len(res["rows"]))
    return {**compiled, "sql": res["sql"], "params": res["params"], "rows": res["rows"], "truncated": res["truncated"],
            "row_count": len(res["rows"])}


def _nothing(rows: list) -> bool:
    """No rows, or the one row of a count or a measure that found nothing."""
    return not rows or (len(rows) == 1 and all(v in (0, None) for v in rows[0]))


def apply_overrides(query, model: Model, overrides: list[dict]) -> list[str]:
    """Session overrides change how one answer uses a relationship. They are never saved; the notes say so.
    Each override: {element: "relationship:<name>", use?: qualify|exclude|enrich|expand, keep_unmatched?}."""
    notes = []
    if not isinstance(query, RowsQuery):
        return notes
    for o in overrides or []:
        name = o.get("element", "").removeprefix("relationship:")
        rel = model.relationship(name)
        related = next((r for r in query.related if r.relationship == name), None)
        include = next((i for i in query.include if i.relationship == name), None)
        if not rel or not (related or include):
            continue
        changes = []
        use = o.get("use")
        current = ("qualify" if related.exists else "exclude") if related else (
            "enrich" if model.keeps_grain(rel, query.dataset) else "expand")
        if use and use != current:
            if use in ("qualify", "exclude"):
                where = related.where if related else include.where
                query.include = [i for i in query.include if i.relationship != name]
                query.related = [r for r in query.related if r.relationship != name]
                query.related.append(Related(relationship=name, exists=use == "qualify", where=where))
            elif related:
                query.related = [r for r in query.related if r.relationship != name]
                include = Include(relationship=name, where=related.where)
                query.include.append(include)
            changes.append(f"{USE_LABEL.get(current, current)} → {USE_LABEL.get(use, use)}")
        include = next((i for i in query.include if i.relationship == name), None)
        keep = o.get("keep_unmatched")
        if keep is not None and include and keep != (rel["join_type"] == "left_outer"):
            include.keep_unmatched = keep
            changes.append("keep rows with no match" if keep else "drop rows with no match")
        if changes:
            if include:
                include.overridden = ", ".join(changes)
            notes.append(f"Session override on “{rel['label']}”: {', '.join(changes)}. This applies to your session "
                         f"only and is not saved; report an issue if the model should change.")
    return notes


def ask(question: str, model: Model, domain_id: str | None = None, prefer_llm: bool = False,
        overrides: list[dict] | None = None, parameters: dict | None = None, dimension: str | None = None, *,
        verified_query: str | None = None, route: str = "auto", drafts: bool = False,
        history: conversation.Thread | None = None) -> dict:
    """Answer a question. An exact approved wording, or a `verified_query` the person confirmed, runs that
    verified query; close ones come back as suggestions. `route="catalog"` skips verified queries (the
    person declined the suggestions) and plans from the datasets. `drafts` lets developers and reviewers
    run draft verified queries in a change set, marked unapproved.

    `history` is the conversation the question may continue. Approved wordings are still matched on the
    question alone; the planner is shown the earlier turns. The answer's `conversation` says how many it was
    shown and whether the plan depended on them, and `history.plan` is set to the plan as it was made, before
    this answer's overrides, for the next turn to continue from."""
    from .studio.consumption import answer
    if route not in ("auto", "catalog"):
        raise ValueError("route is auto or catalog")
    try:
        recipe = None
        if route == "auto" or verified_query:
            recipe = answer(question, model, domain_id, parameters or {}, overrides, dimension, chosen=verified_query,
                            drafts=drafts)
        if recipe is not None:
            if history is not None and isinstance(recipe.get("plan"), dict) and recipe["plan"].get("query"):
                history.plan = {"type": "verified", "query": recipe["plan"]["query"]}
            return recipe
        if parameters or dimension:
            return {"question": question, "error": "No approved recipe accepts these parameters for this question."}
        planned = plan_question(question, model, domain_id, prefer_llm, history=history)
        if history is not None:
            history.plan = conversation.compact_plan(planned["query"])
        override_notes = apply_overrides(planned["query"], model, overrides or [])
        result = execute_query(planned["query"], model)
        if planned["planner"] == "llm" and _nothing(result["rows"]):
            # A model chose these values; when nothing matched, say which of them it had no list to choose from.
            override_notes = override_notes + written_as_given(planned["query"], model)
    except Unanswerable as e:
        return {"question": question, "error": str(e), "element": None, "unanswerable": True, "examples": e.examples,
                **({"conversation": e.conversation} if e.conversation else {})}
    except (PlanError, ValueError) as e:
        return {"question": question, "error": str(e), "element": getattr(e, "element", None)}
    return {
        "question": question,
        "query": planned["query"].model_dump(),
        "notes": planned["notes"] + override_notes,
        "overrides": [o for o in overrides or []] if override_notes else [],
        "planner": planned["planner"],
        "routing": planned["routing"],
        "model_version": model.version,
        **({"conversation": planned["conversation"]} if planned.get("conversation") else {}),
        **result,
    }


def ask_query(query: dict, model: Model, question: str = "", overrides: list[dict] | None = None, *,
              drafts: bool = False) -> dict:
    """Run a typed semantic query as given (no planner). The compiler still checks every name, and a
    verified query call passes the same approval gate as a question that selects it."""
    from pydantic import ValidationError
    from .studio.consumption import UNAPPROVED, gate
    try:
        typed = normalize_fields(parse_query(query), model)
        override_notes = apply_overrides(typed, model, overrides or [])
        notes = hold_values(typed, model) + list(override_notes)
        extra = {}
        if isinstance(typed, VerifiedCall) and (vq := model.get("verified_query", typed.query)):
            release, reason = gate(vq, model, drafts=drafts and model.version is None)
            if reason:
                return {"question": question, "error": reason, "element": f"verified_query:{vq['name']}"}
            extra = {"approved": release is not None}
            if release is None:
                notes.append(UNAPPROVED)
        result = execute_query(typed, model)
    except ValidationError as e:
        return {"question": question, "error": f"Invalid semantic query: {rejection_reason(e)}", "element": None}
    except (PlanError, ValueError) as e:
        return {"question": question, "error": str(e), "element": getattr(e, "element", None)}
    return {"question": question, "query": typed.model_dump(), "notes": notes, "planner": "typed",
            "overrides": list(overrides or []) if override_notes else [], "model_version": model.version,
            **extra, **result}


def expected_operations(query) -> list[dict]:
    def filter_spec(f):
        return {"field": f.field, "op": f.op, "values": [str(v) for v in f.values]}

    ops = [{"filter": filter_spec(f)} for f in query.filters]
    for r in getattr(query, "related", []):
        ops.append({"related": {"relationship": r.relationship, "exists": r.exists,
                                "where": [filter_spec(f) for f in r.where]}})
    for i in getattr(query, "include", []):
        ops.append({"include": {"relationship": i.relationship, "where": [filter_spec(f) for f in i.where]}})
    return ops


def _matches_filter(f, spec):
    if f.field != spec["field"] or ("op" in spec and f.op != spec["op"]):
        return False
    return {str(v) for v in f.values} == {str(v) for v in spec.get("values", [])}


def example_from_answer(question: str, model: Model, origin: str, note: str = "", domain_id: str | None = None,
                        key_set: list[str] | None = None, with_row_count: bool = True) -> dict:
    """A test whose expectations are what the model answers now (or an explicit key set)."""
    res = ask(question, model, domain_id)
    if res.get("error"):
        raise ValueError(res["error"])
    if res["planner"] == "published_recipe":
        raise ValueError("Review the reference execution and expected results in Knowledge Studio")
    query = parse_query(res["query"])
    if not isinstance(query, RowsQuery):
        raise ValueError("Tests check row answers; save a verified query for this question instead")
    ops = expected_operations(query)
    ds = model.dataset(query.dataset)
    counts = identity_counts(ds, res) if not query.count else None
    keys = sorted(counts) if counts is not None else None
    expects = {"dataset": query.dataset, "operations": ops, "row_count": res["row_count"], "key_set": keys}
    if counts and any(n > 1 for n in counts.values()):
        expects["key_counts"] = counts
    if key_set is not None:
        expects = {"dataset": query.dataset, "operations": [], "key_set": sorted(key_set),
                   "row_count": len(key_set) if with_row_count else None}
    name = "ex_" + re.sub(r"[^a-z0-9]+", "_", question.lower()).strip("_")[:48]
    return {"name": name, "domain": ds["domain"], "question": question, "expects": expects,
            "origin": origin, "note": note}


def identity_counts(ds: dict, result: dict) -> dict[str, int] | None:
    keys = [c["key"] for c in result["columns"]]
    if not ds["primary_key"] or not all(i in keys for i in ds["primary_key"]):
        return None
    idx = [keys.index(i) for i in ds["primary_key"]]
    return dict(Counter("|".join(str(row[i]) for i in idx) for row in result["rows"]))


def run_example(example: dict, model: Model) -> dict:
    exp = example["expects"]
    out = {"id": example["name"], "question": example["question"], "failures": []}
    try:
        planned = plan_question(example["question"], model, example["domain"], dense=False)
        query = planned["query"]
        result = execute_query(query, model)
    except (PlanError, QueryRejected) as e:
        out.update(passed=False, failures=[f"Could not answer: {e}"], row_count=None, query=None)
        return out
    f = out["failures"]
    if not isinstance(query, RowsQuery):
        out.update(passed=False, failures=["The planner answered with a metric query; tests check row answers"],
                   row_count=result["row_count"], query=query.model_dump())
        return out
    if query.dataset != exp["dataset"]:
        f.append(f"Expected dataset {exp['dataset']}, planner chose {query.dataset}")
    for op in exp.get("operations", []):
        (kind, spec), = op.items()
        if kind == "filter":
            if not any(_matches_filter(x, spec) for x in query.filters):
                f.append(f"Missing filter {spec}")
            continue
        steps = query.related if kind == "related" else query.include
        if not any(s.relationship == spec["relationship"]
                   and (kind != "related" or s.exists == spec.get("exists", True))
                   and all(any(_matches_filter(x, expected) for x in s.where) for expected in spec.get("where", []))
                   for s in steps):
            used = [f"{s.relationship}:{'exists' if s.exists else 'not exists'}" for s in query.related] + [
                f"{s.relationship}:include" for s in query.include] or ["none"]
            want = ("exists" if spec.get("exists", True) else "not exists") if kind == "related" else "include"
            f.append(f"Expected {want} via {spec['relationship']}, query used {', '.join(used)}")
    counts = identity_counts(model.dataset(query.dataset), result)
    keys = sorted(counts or {})
    if exp.get("row_count") is not None and result["row_count"] != exp["row_count"]:
        f.append(f"Expected {exp['row_count']} rows, got {result['row_count']}")
    if exp.get("key_set") is not None and keys != sorted(exp["key_set"]):
        f.append(f"Expected keys {sorted(exp['key_set'])}, got {keys}")
    if exp.get("key_counts") is not None and counts != exp["key_counts"]:
        f.append(f"Expected rows per key {exp['key_counts']}, got {counts}")
    out.update(passed=not f, row_count=result["row_count"], keys=keys, query=query.model_dump(),
               steps=[s["text"] for s in result["steps"]])
    return out


def run_examples(model: Model, domain_id: str | None = None) -> list[dict]:
    return [run_example(e, model) for e in model.all("test") if not domain_id or e["domain"] == domain_id]


def impact(published: Model, draft: Model) -> list[dict]:
    """Run every test present in either model on both, and report what changed."""
    ids = {e["name"] for e in published.all("test")} | {e["name"] for e in draft.all("test")}
    out = []
    for eid in sorted(ids):
        ex_d = draft.get("test", eid)
        ex_p = published.get("test", eid) or ex_d
        before = run_example(ex_p, published) if ex_p else None
        after = run_example(ex_d, draft) if ex_d else None
        out.append({"id": eid, "question": (ex_d or ex_p)["question"], "before": before, "after": after,
                    "changed": changed(before, after), "new": eid not in {e["name"] for e in published.all("test")}})
    return out


def changed(before: dict | None, after: dict | None) -> bool:
    """Whether a test's result differs between two runs: its rows, keys, verdict or query."""
    return (before is None or after is None
            or any(before.get(k) != after.get(k) for k in ("row_count", "keys", "passed", "query")))
