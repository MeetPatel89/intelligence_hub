"""Repeatable answering evaluation: questions that name things only by what authors wrote about them.

Each case asks for a value, a field, a metric or a dataset by a synonym or a concept, never by its label. The
plan is scored on what it reads, not on its rows: the dataset, the stored codes each filter holds, the grouping
or the metric, and that no filter on a field with listed values holds a code the catalog does not list.

Run: python -m ihub_semantic.evaluate_answers [--llm] [--output report.json]
Offline, the rule planner answers the cases it can and the others are skipped. With --llm the configured chat
model plans every case, which calls the provider. Always in a disposable subprocess and database: the cases
are synthetic contract checks, not evidence of quality on production questions.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

CASES = Path(__file__).with_name("assets") / "answering_cases.json"
DOMAIN = "producer_licensing"


def run_evaluation(use_llm: bool = False, module: str = "ihub_semantic.evaluate_answers") -> dict:
    """The report of an evaluation, whose `module` answers `--worker` (`command`), from a process of its own."""
    env = dict(os.environ)
    # The worker reseeds its catalog: it gets SQLite files of its own, never the deployment's store.
    env.update(CATALOG_PROFILE="licensing", CATALOG_SOURCE="sqlite", CATALOG_STORE="sqlite")
    if not use_llm:
        env.update(IHUB_CHAT_MODEL="", IHUB_EMBEDDING_MODEL="", LLM_MODEL="", EMBEDDING_MODEL="")
    worker = [sys.executable, "-m", module, "--worker"] + (["--llm"] if use_llm else [])
    result = subprocess.run(worker, env=env, capture_output=True, text=True, timeout=900 if use_llm else 120)
    if result.returncode:
        raise RuntimeError("Evaluation subprocess failed: " + result.stderr[-2000:])
    return json.loads(result.stdout)


@contextmanager
def disposable(use_llm: bool) -> Iterator[None]:
    """A seeded catalog that is thrown away, with the configured chat model in use when `use_llm` asks for it. The live
    catalog is never opened: whatever reads a store is imported only inside."""
    with ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="catalog-evaluation-"))
        os.environ["CATALOG_DATA_DIR"] = directory
        from . import scratch
        scratch.mark(directory)  # `seed.reset` empties only a store made to be thrown away
        from . import seed
        if use_llm:
            from ihub_core import load_plugin
            if not stack.enter_context(load_plugin("ihub.semantic_wiring", "catalog")()).chat:
                raise ValueError("--llm requires a configured chat model")
        seed.reset()
        yield


def authored(model, spec: dict):
    """The seed catalog with the words the cases use: synonyms far from their labels, and a concept."""
    from .models import normalize
    model = model.copy()
    for item in spec.get("value_synonyms", []):
        value = next(v for v in model.value_mapping(item["mapping"])["values"] if str(v["value"]) == item["value"])
        value["synonyms"] = list(value.get("synonyms") or []) + item["synonyms"]
    for item in spec.get("field_synonyms", []):
        field = model.field(item["dataset"], item["field"])
        field["ai_context"] = {"instructions": "", "examples": [], **(field.get("ai_context") or {}), "synonyms": item["synonyms"]}
    for item in spec.get("metric_synonyms", []):
        metric = model.get("metric", item["metric"])
        ai_context = metric.get("ai_context") or {"instructions": "", "examples": [], "synonyms": []}
        metric["ai_context"] = {**ai_context, "synonyms": list(ai_context.get("synonyms") or []) + item["synonyms"]}
    for item in spec.get("concepts", []):
        model.put("concept", item["name"], normalize("concept", {"domain": DOMAIN, **item}))
    return model


def _filters(query: dict) -> list[tuple[str | None, str, bool, set[str]]]:
    """Every listed-value filter of a plan: the relationship it is across, its field, whether it excludes, its values."""
    scopes = [(None, False, query.get("filters") or [])]
    scopes += [(r["relationship"], not r.get("exists", True), r.get("where") or []) for r in query.get("related") or []]
    scopes += [(i["relationship"], False, i.get("where") or []) for i in query.get("include") or []]
    return [(scope, f["field"], (f["op"] in ("not_in", "ne")) != excluded, {str(v) for v in f.get("values") or []})
            for scope, excluded, filters in scopes for f in filters if f.get("op") in ("in", "not_in", "eq", "ne")]


def score(expects: dict, query: dict, model) -> dict[str, bool]:
    """What one acceptable reading of the question asks of a plan."""
    from .compiler import metric_home
    metrics = [m["metric"] for m in query.get("metrics") or []]
    home = query.get("dataset") or next((metric_home(model, model.get("metric", m)) for m in metrics
                                         if model.get("metric", m)), None)
    found = _filters(query)
    checks = {}
    if "dataset" in expects:
        checks["dataset"] = home == expects["dataset"]
    if "metric" in expects:
        checks["metric"] = expects["metric"] in metrics
    for wanted in expects.get("filters", []):
        checks[f"codes_of_{wanted['field']}"] = any(
            (scope, field, excluded, given) == (wanted.get("across"), wanted["field"], bool(wanted.get("exclude")),
                                                set(wanted["values"]))
            for scope, field, excluded, given in found)
    if "group_by" in expects:
        grouped = list((query.get("count") or {}).get("group_by") or []) + [d["field"] for d in query.get("dimensions") or []]
        checks["group_by"] = grouped == expects["group_by"]
    return checks


def invents_no_code(query: dict, model) -> bool:
    """No filter on a field with listed values holds a value its mapping does not list."""
    from .compiler import metric_home
    metrics = [model.get("metric", m["metric"]) for m in query.get("metrics") or []]
    home = model.dataset(query.get("dataset") or next((metric_home(model, m) for m in metrics if m), "") or "")
    for scope, name, _, given in _filters(query):
        dataset = home
        if scope and home:
            rel = model.relationship(scope)
            dataset = model.dataset(rel["to"] if rel["from"] == home["name"] else rel["from"]) if rel else None
        field = next((f for f in (dataset or {}).get("fields", []) if f["name"] == name), None)
        mapping = model.value_mapping((field or {}).get("value_mapping"))
        if mapping and not given <= {str(v["value"]) for v in mapping["values"]}:
            return False
    return True


def _worker(use_llm: bool):
    with disposable(use_llm):
        from . import ai, refs, store
        from .runtime import ask

        if use_llm and not ai.current().chat.capabilities.json_output:
            raise ValueError("--llm requires a chat model with JSON output")
        spec = json.loads(CASES.read_text())
        model = authored(store.published_model(), spec["authored"])
        results = []
        for case in spec["cases"]:
            if not use_llm and not case["rules"]:
                results.append({"id": case["id"], "names": case["names"], "skipped": "needs a chat model", "passed": True})
                continue
            start = time.monotonic()
            try:
                answer = ask(case["question"], model, DOMAIN, prefer_llm=use_llm, route="catalog")
                result = {"id": case["id"], "names": case["names"], "question": case["question"],
                          "planner": answer.get("planner"), "notes": answer.get("notes") or [], "query": answer.get("query")}
                if answer.get("error"):
                    declined = bool(answer.get("unanswerable")) and bool(case.get("may_decline"))
                    result.update(passed=declined, error=answer["error"], checks={"answered_or_declined": declined})
                else:
                    readings = case["expects"] if isinstance(case["expects"], list) else [case["expects"]]
                    checks = max((score(reading, answer["query"], model) for reading in readings),
                                 key=lambda found: sum(found.values()) / max(len(found), 1))
                    checks["invents_no_code"] = invents_no_code(answer["query"], model)
                    result.update(passed=all(checks.values()), checks=checks, row_count=answer.get("row_count"))
                result["elapsed_s"] = round(time.monotonic() - start, 3)
                results.append(result)
            except Exception as error:
                results.append({"id": case["id"], "names": case["names"], "passed": False,
                                "error": f"{type(error).__name__}: {error}"})
        print(json.dumps({"passed": all(r["passed"] for r in results), "cases": results,
                          "model": (ai.current().info()["model"] if use_llm else None) or "rules",
                          "dataset_digest": refs.digest(spec),
                          "source": "synthetic licensing fixtures; expected plans require review for production use"}))


def command(module: str, description: str, worker: Callable[[bool], None]) -> int:
    """The command line of an evaluation: run its worker in a process of its own and print how each case ended."""
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--llm", action="store_true", help="Ask the configured chat model, which calls its provider")
    parser.add_argument("--output", type=Path, help="Write the full JSON report here")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(args.llm)
        return 0
    try:
        report = run_evaluation(args.llm, module)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    for result in report["cases"]:
        failures = [name for name, passed in result.get("checks", {}).items() if not passed]
        state = "SKIP" if result.get("skipped") else "PASS" if result["passed"] else "FAIL"
        reason = result.get("skipped") or (result.get("error") or ", ".join(failures) if not result["passed"] else "")
        print(f"{state} {result['id']} ({result['names']})" + (f": {reason}" if reason else ""))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(command("ihub_semantic.evaluate_answers", __doc__, _worker))
