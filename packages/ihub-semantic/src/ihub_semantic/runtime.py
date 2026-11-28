"""Answer questions against a model (published or draft) and run verified examples as regression checks."""

from __future__ import annotations

from collections import Counter
import re

from .compiler import Plan, PlanError, compile_plan
from .db import QueryRejected, run_source_query
from .describe import USE_SHORT
from .model import Model
from .planner import plan_question


def execute_plan(plan: Plan, model: Model) -> dict:
    compiled = compile_plan(plan, model)
    res = run_source_query(compiled["sql"], compiled["params"], max_rows=plan.limit, trace=True)
    return {**compiled, "sql": res["sql"], "params": res["params"], "rows": res["rows"], "truncated": res["truncated"], "row_count": len(res["rows"])}


def apply_overrides(plan: Plan, model: Model, overrides: list[dict]) -> list[str]:
    """Session overrides change how one answer uses a relationship, within what the relationship allows.
    They are never saved; the notes say so. Each override: {element, use?, keep_unmatched?}."""
    notes = []
    for o in overrides or []:
        ds_id, _, rel_id = o.get("element", "").removeprefix("dataset:").partition("/relationships/")
        rel = model.relationship(ds_id, rel_id)
        step = next((r for r in plan.relations if r.relationship == rel_id), None) if ds_id == plan.dataset else None
        if not rel or not step:
            continue
        changes = []
        use = o.get("use")
        if use and use != step.use:
            if use not in rel["uses"]:
                notes.append(f"Session override ignored: “{rel['label']}” does not allow {USE_SHORT.get(use, use)}. "
                             f"Report an issue to change the model.")
            else:
                changes.append(f"{USE_SHORT[step.use]} → {USE_SHORT[use]}")
                step.use = use
        keep = o.get("keep_unmatched")
        if keep is not None and keep != rel["keep_unmatched"] and step.use in ("expand", "enrich"):
            step.keep_unmatched = keep
            changes.append("keep rows with no match" if keep else "drop rows with no match")
        if changes:
            step.overridden = ", ".join(changes)
            notes.append(f"Session override on “{rel['label']}”: {step.overridden}. This applies to your session "
                         f"only and is not saved; report an issue if the model should change.")
    return notes


def ask(question: str, model: Model, domain_id: str | None = None, prefer_llm: bool = False,
        overrides: list[dict] | None = None, parameters: dict | None = None, dimension: str | None = None) -> dict:
    from .studio.consumption import answer
    try:
        recipe = answer(question, model, domain_id, parameters or {}, overrides, dimension)
        if recipe is not None:
            return recipe
        if parameters or dimension:
            return {"question": question, "error": "No approved recipe accepts these parameters for this question."}
        planned = plan_question(question, model, domain_id, prefer_llm)
        override_notes = apply_overrides(planned["plan"], model, overrides or [])
        result = execute_plan(planned["plan"], model)
    except (PlanError, ValueError) as e:
        return {"question": question, "error": str(e), "element": getattr(e, "element", None)}
    return {
        "question": question,
        "plan": planned["plan"].model_dump(),
        "notes": planned["notes"] + override_notes,
        "overrides": [o for o in overrides or []] if override_notes else [],
        "planner": planned["planner"],
        "model_version": model.version,
        **result,
    }


def expected_operations(plan: Plan) -> list[dict]:
    def filter_spec(f):
        return {"field": f.field, "op": f.op, "values": list(f.values)}

    ops = [{"filter": filter_spec(f)} for f in plan.filters]
    for r in plan.relations:
        spec = {"relationship": r.relationship}
        if r.filters:
            spec["filters"] = [filter_spec(f) for f in r.filters]
        ops.append({r.use: spec})
    return ops


def _matches_filter(f, spec):
    if f.field != spec["field"] or ("op" in spec and f.op != spec["op"]):
        return False
    if "values" in spec:
        return set(f.values) == set(spec["values"])
    return str(spec.get("value")) in f.values


def example_from_answer(question: str, model: Model, origin: str, note: str = "", domain_id: str | None = None,
                        key_set: list[str] | None = None, with_row_count: bool = True) -> dict:
    """A verified example whose expectations are what the model answers now (or an explicit key set)."""
    res = ask(question, model, domain_id)
    if res.get("error"):
        raise ValueError(res["error"])
    if res["planner"] == "published_recipe":
        raise ValueError("Review the reference execution and expected results in Knowledge Studio")
    plan = res["plan"]
    ops = expected_operations(Plan.model_validate(plan))
    ds = model.dataset(plan["dataset"])
    counts = identity_counts(ds, res) if not plan["aggregate"] else None
    keys = sorted(counts) if counts is not None else None
    expects = {"dataset": plan["dataset"], "operations": ops, "row_count": res["row_count"], "key_set": keys}
    if counts and any(n > 1 for n in counts.values()):
        expects["key_counts"] = counts
    if key_set is not None:
        expects = {"dataset": plan["dataset"], "operations": [], "key_set": sorted(key_set),
                   "row_count": len(key_set) if with_row_count else None}
    ex_id = "ex_" + re.sub(r"[^a-z0-9]+", "_", question.lower()).strip("_")[:48]
    return {"id": ex_id, "domain": ds["domain"], "question": question, "expects": expects,
            "origin": origin, "note": note}


def identity_counts(ds: dict, result: dict) -> dict[str, int] | None:
    keys = [c["key"] for c in result["columns"]]
    if not ds["identity"] or not all(i in keys for i in ds["identity"]):
        return None
    idx = [keys.index(i) for i in ds["identity"]]
    return dict(Counter("|".join(str(row[i]) for i in idx) for row in result["rows"]))


def run_example(example: dict, model: Model) -> dict:
    exp = example["expects"]
    out = {"id": example["id"], "question": example["question"], "failures": []}
    try:
        planned = plan_question(example["question"], model, example["domain"])
        plan = planned["plan"]
        result = execute_plan(plan, model)
    except (PlanError, QueryRejected) as e:
        out.update(passed=False, failures=[f"Could not answer: {e}"], row_count=None, plan=None)
        return out
    f = out["failures"]
    if plan.dataset != exp["dataset"]:
        f.append(f"Expected dataset {exp['dataset']}, planner chose {plan.dataset}")
    for op in exp.get("operations", []):
        (kind, spec), = op.items()
        if kind == "filter":
            if not any(_matches_filter(x, spec) for x in plan.filters):
                f.append(f"Missing filter {spec}")
        elif kind in ("qualify", "exclude", "expand", "enrich"):
            if not any(r.relationship == spec["relationship"] and r.use == kind
                       and all(any(_matches_filter(x, expected) for x in r.filters)
                               for expected in spec.get("filters", [])) for r in plan.relations):
                used = [f"{r.relationship}:{r.use}" for r in plan.relations] or ["none"]
                f.append(f"Expected {kind} via {spec['relationship']}, plan used {', '.join(used)}")
    counts = identity_counts(model.dataset(plan.dataset), result)
    keys = sorted(counts or {})
    if exp.get("row_count") is not None and result["row_count"] != exp["row_count"]:
        f.append(f"Expected {exp['row_count']} rows, got {result['row_count']}")
    if exp.get("key_set") is not None and keys != sorted(exp["key_set"]):
        f.append(f"Expected keys {sorted(exp['key_set'])}, got {keys}")
    if exp.get("key_counts") is not None and counts != exp["key_counts"]:
        f.append(f"Expected rows per key {exp['key_counts']}, got {counts}")
    out.update(passed=not f, row_count=result["row_count"], keys=keys, plan=plan.model_dump(),
               steps=[s["text"] for s in result["steps"]])
    return out


def run_examples(model: Model, domain_id: str | None = None) -> list[dict]:
    return [run_example(e, model) for e in model.all("verified_example") if not domain_id or e["domain"] == domain_id]


def impact(published: Model, draft: Model) -> list[dict]:
    """Run every verified example present in either model on both, and report what changed."""
    ids = {e["id"] for e in published.all("verified_example")} | {e["id"] for e in draft.all("verified_example")}
    out = []
    for eid in sorted(ids):
        ex_d = draft.get("verified_example", eid)
        ex_p = published.get("verified_example", eid) or ex_d
        before = run_example(ex_p, published) if ex_p else None
        after = run_example(ex_d, draft) if ex_d else None
        changed = (
            before is None or after is None
            or before.get("row_count") != after.get("row_count")
            or before.get("keys") != after.get("keys")
            or before.get("passed") != after.get("passed")
            or before.get("plan") != after.get("plan")
        )
        out.append({"id": eid, "question": (ex_d or ex_p)["question"], "before": before, "after": after,
                    "changed": changed, "new": eid not in {e["id"] for e in published.all("verified_example")}})
    return out
