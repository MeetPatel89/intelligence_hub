"""Checks of a model against its source data: key uniqueness, mapped values and declared cardinality.

Each check reads at most `config.CHECK_MAX_ROWS` rows of a dataset (its first rows, after its filter and
de-duplication) and says how many it read, so a check costs the same on a table of a thousand rows and on one of a
hundred million. A violation among the rows read is reported as usual, saying which rows it was found in. A check
that stops at the limit never passes silently: the dataset gets an `info` issue saying how many rows were checked,
since the rows after them may still break a rule. See docs/scale.md (B-3).

Pages never run the whole model's checks (B-1, B-2, B-4). `plan` lists every data check and test with a content key:
a digest of the definitions it reads and of the saved fingerprints of the tables behind them, so a key changes
exactly when a change could change the result. Results are kept under their key in the source's saved snapshot
(`SqlSource.saved`). `cached` splits a plan into the results kept for it and the checks still pending, without
touching the source; `run` runs checks within a time budget, reporting each as a progress step. A kept result
describes the data when it was checked: running the checks again on request refreshes it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time

from . import config, deps, progress, refs
from .compiler import PlanError, dataset_select, q
from .db import QueryRejected, run_source_query
from .model import Model, value_groups
from .schema_store import key_of
from .sources import active_source
from .technical import dataset_match_stats


def issue(level: str, element: str, message: str, check: str, **found) -> dict:
    """One thing a check found. `found` has the parts of the message another reader needs by themselves."""
    return {"level": level, "element": element, "message": message, "check": check, **found}


def first_rows(ds: dict, rows: int, model: Model | None = None, reads: set[str] | None = None) -> str:
    """The dataset's first `rows` rows as a derived table: all that a check reads. A dataset with lookup fields is
    read with its `model`, joining only the lookups among the fields in `reads` (all of them when None)."""
    return f"(SELECT * FROM ({dataset_select(ds, model=model, reads=reads)}) AS p LIMIT {int(rows)})"


def rows_read(ds: dict, rows: int, model: Model | None = None) -> int:
    """How many of the dataset's first `rows` rows exist: `rows` when the dataset has at least that many."""
    return int(run_source_query(f"SELECT COUNT(*) FROM {first_rows(ds, rows, model, set())} AS d")["rows"][0][0] or 0)


def duplicate_keys(ds: dict, fields: list[str], rows: int, model: Model | None = None) -> dict:
    """Values of `fields` held by more than one of the dataset's first `rows` rows, NULLs comparing equal, and
    how many rows were read. One statement."""
    cols = ", ".join(q(f) for f in fields)
    read, duplicates = run_source_query(
        f"SELECT COALESCE(SUM(n), 0), SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END) FROM "
        f"(SELECT COUNT(*) AS n FROM {first_rows(ds, rows, model, set(fields))} AS d GROUP BY {cols}) AS g")["rows"][0]
    return {"rows_read": int(read or 0), "duplicates": int(duplicates or 0)}


def unmapped_values(ds: dict, field: str, known: set[str], rows: int, top: int = 50,
                    model: Model | None = None) -> list[tuple]:
    """The most frequent non-NULL values of `field` in the dataset's first `rows` rows that `known` lacks, with
    their row counts. One statement."""
    col = q(field)
    found = run_source_query(
        f"SELECT {col}, COUNT(*) AS frequency FROM {first_rows(ds, rows, model, {field})} AS d WHERE {col} IS NOT NULL "
        f"GROUP BY {col} ORDER BY frequency DESC LIMIT {int(top)}")["rows"]
    return [(v, n) for v, n in found if str(v) not in known]


def dataset_issues(model: Model, ds: dict, rows: int) -> list[dict]:
    """Key uniqueness and unmapped values of one dataset, over its first `rows` rows."""
    ref, out = model.ref(ds["name"]), []
    mapped = [(f, m) for f in ds["fields"] if (m := model.value_mapping(f.get("value_mapping")))]
    if not ds["primary_key"] and not mapped:
        return out
    read = None
    if ds["primary_key"]:
        found = duplicate_keys(ds, ds["primary_key"], rows, model)
        read = found["rows_read"]
        if found["duplicates"]:
            out.append(issue("error", ref, f"Primary key ({', '.join(ds['primary_key'])}) is not unique: "
                                           f"{found['duplicates']} duplicated key(s){_within(read, rows)}", "identity"))
    if mapped and read is None:
        read = rows_read(ds, rows, model)
    for f, mapping in mapped:
        known = {str(c) for codes in value_groups(mapping).values() for c in codes}
        unknown = unmapped_values(ds, f["name"], known, rows, model=model)
        if unknown:
            desc = ", ".join(f"{v} ({n} rows)" for v, n in unknown[:5])
            out.append(issue("warning", f"{ref}/fields/{f['name']}",
                             f"Values in data with no mapping in “{mapping['label']}”{_within(read, rows)}: {desc}",
                             "values", codes=[str(v) for v, _ in unknown]))
    if read >= rows:
        out.append(issue("info", ref, f"Data checks read the first {rows:,} rows of {ds['label']}; the rows after "
                                      "them were not checked", "data"))
    return out


def relationship_issues(model: Model, rel: dict, rows: int) -> list[dict]:
    """Whether the data bears out a relationship's declared cardinality, over each side's first `rows` rows.
    Only a declared many-to-one or one-to-one says something the data can contradict."""
    declared, ref = rel["cardinality"], f"relationship:{rel['name']}"
    if declared not in ("many_to_one", "one_to_one"):
        return []
    stats = dataset_match_stats(model, rel["from"], rel["to"], list(zip(rel["from_columns"], rel["to_columns"])),
                                max_rows=rows)
    target = model.dataset(rel["to"])["label"]
    if not stats["right_key_unique"]:
        within = f" in its first {rows:,} rows" if stats["right_truncated"] else ""
        return [issue("error", ref, f"Declared {declared.replace('_', ' ')} but {target} has several rows per key"
                                    f"{within} (max {stats['matches_per_left']['max']})", "cardinality")]
    if stats["right_truncated"]:
        return [issue("info", ref, f"Declared {declared.replace('_', ' ')}: no key repeats in the first {rows:,} rows "
                                   f"of {target}; the rows after them were not checked", "cardinality")]
    return []


def data_issues(model: Model, only: set[str] | None = None, rows: int | None = None) -> list[dict]:
    """Data checks of the model's datasets and relationships, or of those that involve a dataset in `only`, each
    reading at most `rows` (default `config.CHECK_MAX_ROWS`) rows of a dataset."""
    rows = int(rows or config.CHECK_MAX_ROWS)
    out = []
    for ds in model.datasets():
        if only is not None and ds["name"] not in only:
            continue
        try:
            out += dataset_issues(model, ds, rows)
        except (QueryRejected, PlanError) as e:
            out.append(issue("error", model.ref(ds["name"]), f"Data check failed: {e}", "data"))
    for rel in model.all("relationship"):
        if only is not None and not ({rel["from"], rel["to"]} & only):
            continue
        if not model.dataset(rel["from"]) or not model.dataset(rel["to"]):
            continue
        try:
            out += relationship_issues(model, rel, rows)
        except (QueryRejected, PlanError) as e:
            out.append(issue("error", f"relationship:{rel['name']}", f"Data check failed: {e}", "data"))
    return out


def _within(read: int, rows: int) -> str:
    return f" in the first {rows:,} rows" if read >= rows else ""


# ---------------------------------------------------------------- plans, kept results and runs

DATA_KINDS = ("dataset", "relationship")


@dataclass
class Check:
    """One check of one element: a dataset's own data checks, a relationship's cardinality, or a test."""
    ref: str
    kind: str  # "dataset", "relationship" or "test"
    key: str
    statements: int  # source statements it is expected to send
    run: Callable[[], dict]  # {"issues": [...]} for data checks, {"result": runtime.run_example(...)} for tests


def plan(model: Model, about: set[str] | None = None, kinds=("dataset", "relationship", "test"),
         rows: int | None = None, *, as_saved: bool = False) -> list[Check]:
    """The model's checks of the given kinds, or only those about the refs in `about`: an element's own checks, a
    relationship's when it joins a dataset in `about`, and a test's when it reads one. Reads no data: table
    fingerprints come from the saved snapshot, brought up to date first as any request does (`SqlSource.snapshot`),
    so a key never stands for a table as it was before discovery read it. With `as_saved` the snapshot is taken as
    it stands and nothing at all is asked of the source, for a caller that only reads what is kept (`cached`)."""
    rows = int(rows or config.CHECK_MAX_ROWS)
    source = active_source()
    if not as_saved:
        source.snapshot()
    saved = source.saved()
    fingerprints: dict[str, str | None] = {}

    def fingerprint(ds: dict) -> str | None:
        table = key_of(ds["source"].split(".")[-1])
        if table not in fingerprints:
            fingerprints[table] = saved.fingerprint(table)
        return fingerprints[table]

    def mapped(ds: dict) -> list[dict]:
        return [m for f in ds["fields"] if (m := model.value_mapping(f.get("value_mapping")))]

    def beyond(*datasets: dict) -> list:
        """What the datasets' lookup fields read outside them, for a key: nothing for datasets without lookups, so
        their keys are what they were."""
        reached = _through(model, [d["name"] for d in datasets])
        if not reached:
            return []
        return [sorted((r, refs.body_of(model, r)) for r in reached),
                sorted(str(fingerprint(model.dataset(r[8:]))) for r in reached if r.startswith("dataset:"))]

    out = []
    if "dataset" in kinds:
        for ds in model.datasets():
            ref = model.ref(ds["name"])
            maps = mapped(ds)
            if (about is not None and ref not in about) or not (ds["primary_key"] or maps):
                continue
            statements = (1 if ds["primary_key"] else 1 if maps else 0) + len(maps)
            key = refs.digest(["dataset", ds, maps, fingerprint(ds), rows, *beyond(ds)])
            out.append(Check(ref, "dataset", key, statements, lambda ds=ds: {"issues": dataset_issues(model, ds, rows)}))
    if "relationship" in kinds:
        for rel in model.all("relationship"):
            ref = f"relationship:{rel['name']}"
            left, right = model.dataset(rel["from"]), model.dataset(rel["to"])
            if not left or not right or rel["cardinality"] not in ("many_to_one", "one_to_one"):
                continue
            if about is not None and not ({ref, model.ref(left["name"]), model.ref(right["name"])} & about):
                continue
            key = refs.digest(["relationship", rel, left, right, fingerprint(left), fingerprint(right), rows,
                               *beyond(left, right)])
            out.append(Check(ref, "relationship", key, 3,
                             lambda rel=rel: {"issues": _guarded(model, rel, rows)}))
    if "test" in kinds:
        for test in model.all("test"):
            ref = f"test:{test['name']}"
            reads = _test_reads(model, test)
            if about is not None and not ({ref} | reads) & about:
                continue
            bodies = sorted((r, refs.body_of(model, r)) for r in reads)
            tables = sorted(str(fingerprint(model.dataset(r[8:]))) for r in reads
                            if r.startswith("dataset:") and model.dataset(r[8:]))
            key = refs.digest(["test", test, bodies, tables])
            out.append(Check(ref, "test", key, 2, lambda test=test: {"result": _run_test(test, model)}))
    return out


def affected(published: Model, checks: list[Check]) -> list[Check]:
    """The checks of a draft whose result may differ from the published model's: new ones, and those whose
    definitions or tables changed (their key is not among the published model's)."""
    known = {c.key for c in plan(published)}
    return [c for c in checks if c.key not in known]


def cached(checks: list[Check]) -> tuple[dict[str, dict], list[Check]]:
    """The kept results of `checks` by ref, and the checks that have none."""
    found = active_source().saved().results([c.key for c in checks])
    kept = {c.ref: found[c.key] for c in checks if c.key in found}
    return kept, [c for c in checks if c.key not in found]


def run(checks: list[Check], budget_s: float | None = None) -> dict:
    """Run `checks` in order and keep each result, starting no new check once `budget_s` (default
    `config.CHECK_BUDGET_S`) has passed. Returns the results by ref, the refs left `pending` and the seconds
    taken. Each check is a progress step, and a stopped stream stops the run between checks."""
    budget_s = config.CHECK_BUDGET_S if budget_s is None else budget_s
    saved, began, results, pending = active_source().saved(), time.monotonic(), {}, []
    for i, check in enumerate(checks):
        if time.monotonic() - began > budget_s:
            pending = [c.ref for c in checks[i:]]
            break
        progress.check()
        with progress.step(f"Check {check.ref}") as step:
            try:
                body = check.run()
            except (QueryRejected, PlanError) as e:
                body = {"issues": [issue("error", check.ref, f"Data check failed: {e}", "data")]}
            if check.kind == "test" and not body["result"]["passed"]:
                step["error"] = body["result"]["failures"][0]
            elif any(i["level"] == "error" for i in body.get("issues", [])):
                step["error"] = next(i["message"] for i in body["issues"] if i["level"] == "error")
        results[check.ref] = saved.put_result(check.key, check.ref, body)
    return {"results": results, "pending": pending, "seconds": round(time.monotonic() - began, 2)}


def issues_of(results: dict[str, dict]) -> list[dict]:
    """The issues kept data checks found, in the order of their refs."""
    return [i for ref in sorted(results) for i in results[ref].get("issues", [])]


SUMMARY_REFS = 50  # pending refs a summary names; `pending` counts them all


def summary(checks: list[Check], results: dict[str, dict]) -> dict:
    """Counts for a checks badge: how many checks the plan holds, how many have no result (naming the first
    `SUMMARY_REFS`), and when the oldest and newest kept results were checked."""
    times = sorted(r["checked_at"] for r in results.values() if r.get("checked_at"))
    pending = sorted(c.ref for c in checks if c.ref not in results)
    return {"total": len(checks), "pending": len(pending), "pending_refs": pending[:SUMMARY_REFS],
            "oldest": times[0] if times else None, "newest": times[-1] if times else None}


def _guarded(model: Model, rel: dict, rows: int) -> list[dict]:
    try:
        return relationship_issues(model, rel, rows)
    except (QueryRejected, PlanError) as e:
        return [issue("error", f"relationship:{rel['name']}", f"Data check failed: {e}", "data")]


def _through(model: Model, datasets: list[str]) -> set[str]:
    """The relationships and datasets the lookup fields of `datasets` read through, and those that theirs read
    through in turn. The work is the number of lookup fields reached, not the size of the model."""
    found: set[str] = set()
    seen, todo = set(datasets), list(datasets)
    while todo:
        ds = model.dataset(todo.pop())
        for field in (ds or {}).get("fields", []):
            at = ds["name"]
            for name in (field.get("lookup") or {}).get("via", []):
                rel = model.relationship(name)
                if not rel or at not in (rel["from"], rel["to"]):
                    break
                at = rel["to"] if rel["from"] == at else rel["from"]
                found |= {f"relationship:{name}", model.ref(at)}
                if at not in seen:
                    seen.add(at)
                    todo.append(at)
    return found - {model.ref(name) for name in datasets}


def _run_test(test: dict, model: Model) -> dict:
    from .runtime import run_example  # runtime answers questions; this module is below it
    return run_example(test, model)


def _test_reads(model: Model, test: dict) -> set[str]:
    """The definitions a test's result depends on: what it references, the datasets of its relationships and
    fields, and their value mappings. How the planner routes its question also depends on the rest of its domain;
    a change there shows up when the checks are run again on request."""
    found: set[str] = set()
    for ref in deps.dependencies(model, "test", test):
        base = ref.split("/")[0]
        found.add(base)
        if base.startswith("relationship:") and (rel := model.relationship(base.split(":", 1)[1])):
            found |= {model.ref(rel["from"]), model.ref(rel["to"])}
    found |= _through(model, [r[8:] for r in found if r.startswith("dataset:")])
    for ref in [r for r in found if r.startswith("dataset:")]:
        ds = model.dataset(ref[8:])
        found |= {f"value_mapping:{f['value_mapping']}" for f in (ds or {}).get("fields", []) if f.get("value_mapping")}
    return found
