"""The catalog's checks as the app serves them: what pages show, what "Run checks" runs, what publishing requires.

Pages show structural validation and the results kept for each data check and test (`ihub_semantic.checks`), and
say which checks have no result yet; they never run a whole model's checks against the source (docs/scale.md, B-1,
B-2 and B-4). A page about one element may run that element's own data checks when they are cheap
(`CATALOG_IMPLICIT_CHECKS`). Checks run in full only when someone asks, within `CATALOG_CHECK_BUDGET_S`. Publishing
runs the checks a change set affects, those whose definitions or tables differ from the published model's.
"""

from __future__ import annotations

import threading
import weakref

from ihub_semantic import checks, config, refs
from ihub_semantic.model import Model
from ihub_semantic.runtime import changed
from ihub_semantic.sources import active_source
from ihub_semantic.validation import validate_structure as _validate_structure

LEVELS = ("error", "warning", "info")
ISSUES_PAGE, ISSUES_MAX = 100, 500

# Structural validation walks the whole model, and health and validation both ask for it on most page loads. Its
# answer depends only on the model's content and the saved schema, so it is kept under a digest of the one and
# the generation of the other.
_STRUCTURES = 8
_structures: dict[tuple, tuple] = {}
_structures_lock = threading.Lock()


def validate_structure(model: Model) -> list[dict]:
    snapshot = active_source().saved()
    key = (refs.digest(model.elements), snapshot.generation)
    with _structures_lock:
        kept = _structures.pop(key, None)
        if kept is not None and kept[0]() is snapshot:  # the same saved schema, not one that replaced it
            _structures[key] = kept  # most recently used last
        else:
            kept = None
    if kept is None:
        kept = (weakref.ref(snapshot), _validate_structure(model))
        if snapshot.generation == key[1]:  # validating may itself read a table the snapshot did not have yet
            with _structures_lock:
                _structures[key] = kept
                while len(_structures) > _STRUCTURES:
                    _structures.pop(next(iter(_structures)))
    return [dict(i) for i in kept[1]]


def issue_page(issues: list[dict], offset: int = 0, limit: int = ISSUES_PAGE, level: str | None = None) -> dict:
    """One page of `issues`, errors first, then warnings, then notes, each in the order found: {issues,
    issue_counts, offset, limit}. `issue_counts` has how many there are at each level, `total` of all of them and
    `matching` of those `level` keeps, so a page says what it leaves out."""
    counts = {name: 0 for name in LEVELS}
    for i in issues:
        counts[i["level"]] = counts.get(i["level"], 0) + 1
    rank = {name: n for n, name in enumerate(LEVELS)}
    ordered = sorted((i for i in issues if not level or i["level"] == level),
                     key=lambda i: rank.get(i["level"], len(rank)))
    offset, limit = max(0, offset), max(1, min(limit, ISSUES_MAX))
    return {"issues": ordered[offset:offset + limit],
            "issue_counts": {**counts, "total": len(issues), "matching": len(ordered)},
            "offset": offset, "limit": limit}


def health(model: Model) -> dict:
    """What is failing, per element reference: structural errors, and the errors and failing tests among the kept
    results (a test marks itself, its dataset and the relationships it uses). `checks` counts the checks with no
    result yet."""
    plan = checks.plan(model)
    kept, _ = checks.cached(plan)
    failing: dict[str, list[str]] = {}
    for i in validate_structure(model) + checks.issues_of(kept):
        if i["level"] == "error":
            failing.setdefault(i["element"], []).append(i["message"])
    for result in _test_results(kept):
        if result["passed"] or not (test := model.get("test", result["id"])):
            continue
        targets = {f"test:{result['id']}", model.ref(test["expects"]["dataset"])}
        rels = [spec["relationship"] for op in test["expects"].get("operations", [])
                for kind, spec in op.items() if kind != "filter"]
        query = result.get("query") or {}
        rels += [x["relationship"] for x in query.get("related", []) + query.get("include", [])]
        targets |= {f"relationship:{x}" for x in rels}
        for t in targets:
            failing.setdefault(t, []).append(f"Test “{result['question']}” fails: {result['failures'][0]}")
    return {"failing": failing, "checks": checks.summary(plan, kept)}


def validation(model: Model, ref: str | None = None, offset: int = 0, limit: int = ISSUES_PAGE,
               level: str | None = None) -> dict:
    """A page of the structural issues and the issues kept data checks found, for the model or about one element
    (`issue_page`), with the state of its checks. For one element, data checks without a result run now while
    they fit in `CATALOG_IMPLICIT_CHECKS` statements, the element's own first and then those of its
    relationships; the rest are left pending."""
    base = ref.split("/")[0] if ref else None
    issues = validate_structure(model)
    if base:
        issues = [i for i in issues if i["element"] == base or i["element"].startswith(base + "/")]
    plan = checks.plan(model, {base} if base else None, checks.DATA_KINDS)
    kept, pending = checks.cached(plan)
    if base and pending:
        room, chosen = config.IMPLICIT_CHECKS, []
        for check in sorted(pending, key=lambda c: c.ref != base):
            if check.statements <= room:
                chosen.append(check)
                room -= check.statements
        if chosen:
            kept.update(checks.run(chosen)["results"])
    return {**issue_page(issues + checks.issues_of(kept), offset, limit, level), "checks": checks.summary(plan, kept)}


def tests(model: Model, domain: str | None = None, dataset: str | None = None) -> list[dict]:
    """The kept result of each test, in a domain or reading a dataset when given; a test without one has
    `pending` set and no verdict."""
    about = {model.ref(dataset)} if dataset else None
    plan = [c for c in checks.plan(model, about, ("test",)) if _in_domain(model, c.ref, domain)]
    kept, _ = checks.cached(plan)
    out = []
    for c in plan:
        test = model.get("test", c.ref[5:])
        found = kept.get(c.ref)
        out.append({**found["result"], "checked_at": found["checked_at"]} if found else
                   {"id": test["name"], "question": test["question"], "passed": None, "pending": True, "failures": []})
    return out


def run(model: Model, ref: str | None = None, domain: str | None = None, kinds=None) -> dict:
    """Run the checks of the model, of one element or of one domain's tests again, whatever is kept, within
    `CATALOG_CHECK_BUDGET_S`: those with no result first, then the oldest results, so a model too large for one
    run is covered by running again. Returns what `checks.run` reports, with the issues and test results found."""
    base = ref.split("/")[0] if ref else None
    plan = [c for c in checks.plan(model, {base} if base else None, kinds or ("dataset", "relationship", "test"))
            if _in_domain(model, c.ref, domain)]
    return _run(plan)


def run_affected(published: Model, draft: Model) -> dict:
    """Run again the checks a change set affects (`review`'s `required`), and the published results of its tests
    for comparison."""
    required = checks.affected(published, checks.plan(draft))
    done = _run(required)
    tests = {c.ref for c in required if c.kind == "test"}
    _, before = checks.cached([c for c in checks.plan(published, kinds=("test",)) if c.ref in tests])
    if before and not done["pending"]:  # results of the same tests on the published model, kept apart by key
        done["pending"] += checks.run(before, max(0.0, config.CHECK_BUDGET_S - done["seconds"]))["pending"]
    return done


def _run(plan: list[checks.Check]) -> dict:
    kept, missing = checks.cached(plan)
    absent = {c.key for c in missing}
    stale = sorted((c for c in plan if c.key not in absent), key=lambda c: kept[c.ref]["checked_at"])
    done = checks.run(missing + stale)
    return {"ran": len(done["results"]), "pending": done["pending"], "seconds": done["seconds"],
            "issues": checks.issues_of(done["results"]), "tests": _test_results(done["results"]),
            "checks": checks.summary(plan, checks.cached(plan)[0])}


def review(published: Model, draft: Model) -> dict:
    """A change set's validation (its first page, with `validation_counts`; `validation` reads further) and
    impact on tests from kept results, and which affected checks are pending."""
    plan = checks.plan(draft)
    kept, _ = checks.cached(plan)
    before, _ = checks.cached(checks.plan(published, kinds=("test",)))
    required = checks.affected(published, plan)
    page = issue_page(validate_structure(draft) + checks.issues_of(kept))
    return {"validation": page["issues"], "validation_counts": page["issue_counts"],
            "impact": _impact(published, draft, before, kept),
            "checks": {**checks.summary(plan, kept), "required": [c.ref for c in required],
                       "required_pending": [c.ref for c in required if c.ref not in kept]}}


def gate(published: Model, draft: Model) -> dict:
    """What stops a change set from publishing. The checks it affects run first, within
    `CATALOG_CHECK_BUDGET_S`; those left unfinished are `pending_checks`."""
    plan = checks.plan(draft)
    _, missing = checks.cached(checks.affected(published, plan))
    pending = checks.run(missing)["pending"]
    kept, _ = checks.cached(plan)
    errors = issue_page(validate_structure(draft) + checks.issues_of(kept), level="error")
    failing = [{"id": r["id"], "question": r["question"], "after": r} for r in _test_results(kept) if not r["passed"]]
    return {"errors": errors["issues"], "error_count": errors["issue_counts"]["error"],
            "failing_examples": failing[:ISSUES_PAGE], "failing_example_count": len(failing),
            "pending_checks": pending}


def _impact(published: Model, draft: Model, before: dict, after: dict) -> list[dict]:
    """Each test in either model with its kept result on both. A result not kept yet leaves the test `pending`."""
    ids = sorted({t["name"] for t in published.all("test")} | {t["name"] for t in draft.all("test")})
    out = []
    for eid in ids:
        ref, old, new = f"test:{eid}", published.get("test", eid), draft.get("test", eid)
        b = before.get(ref, {}).get("result") if old else None
        a = after.get(ref, {}).get("result") if new else None
        pending = (old is not None and b is None) or (new is not None and a is None)
        out.append({"id": eid, "question": (new or old)["question"], "before": b, "after": a, "new": old is None,
                    "pending": pending, "changed": None if pending else changed(b, a)})
    return out


def _test_results(kept: dict[str, dict]) -> list[dict]:
    return [kept[ref]["result"] for ref in sorted(kept) if "result" in kept[ref]]


def _in_domain(model: Model, ref: str, domain: str | None) -> bool:
    if not domain or not ref.startswith("test:"):
        return True
    test = model.get("test", ref[5:])
    return bool(test) and test["domain"] == domain
