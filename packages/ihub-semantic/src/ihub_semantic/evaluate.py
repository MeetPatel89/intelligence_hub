"""Repeatable modeling-assistant evaluation, always in a disposable subprocess/database.

Run: python -m ihub_semantic.evaluate [--llm] [--output report.json]
Cases are synthetic contract checks, not evidence of quality on production onboarding tasks.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

CASES = Path(__file__).with_name("assets") / "modeling_tasks.json"


def run_evaluation(use_llm: bool = False) -> dict:
    env = dict(os.environ)
    # The worker reseeds its catalog: it gets SQLite files of its own, never the deployment's store.
    env.update(CATALOG_PROFILE="licensing", CATALOG_SOURCE="sqlite", CATALOG_STORE="sqlite")
    worker = [sys.executable, "-m", "ihub_semantic.evaluate", "--worker"]
    if use_llm:
        worker.append("--llm")
    result = subprocess.run(worker,
                            env=env, capture_output=True, text=True, timeout=900 if use_llm else 120)
    if result.returncode:
        raise RuntimeError("Evaluation subprocess failed: " + result.stderr[-2000:])
    return json.loads(result.stdout)


def _worker(use_llm: bool):
    with ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="catalog-evaluation-"))
        os.environ["CATALOG_DATA_DIR"] = directory
        from . import scratch
        scratch.mark(directory)  # `seed.reset` empties only a store made to be thrown away
        # Import the rest only after selecting the disposable database. The live catalog is never opened.
        from . import ai, assistant, refs, seed, store
        from .extract import extract
        from .runtime import ask, run_examples

        if use_llm:
            from ihub_core import load_plugin
            services = stack.enter_context(load_plugin("ihub.semantic_wiring", "catalog")())
            if not services.chat or not services.chat.capabilities.tools:
                raise ValueError("--llm requires a configured tool-capable chat model")
        user = {"name": "benchmark.developer", "role": "developer"}
        cases = json.loads(CASES.read_text())
        results = []
        for case in cases:
            seed.reset()
            inputs, expected = case["input"], case["expected_output"]
            selection, cs_id = inputs.get("selection"), None
            setup = inputs.get("setup")
            if setup == "appointments":
                extracted = extract('SELECT * FROM "PRODUCER_APPOINTMENTS"', store.published_model())
                proposal = next(f for f in extracted["findings"] if f["options"])["options"][0]["proposals"][0]
                cs_id = store.create_change_set("Evaluation onboarding", user["name"])["id"]
                store.add_proposal(cs_id, "dataset", proposal["element_id"], after=proposal["after"])
                selection = {"kind": "dataset", "id": proposal["element_id"]}
            elif setup == "missing_description":
                cs_id = store.create_change_set("Evaluation description", user["name"])["id"]
                draft = store.published_model()
                draft.field("licenses", "status")["description"] = ""
                store.add_proposal(cs_id, "dataset", "licenses", after=draft.dataset("licenses"))
            elif setup == "reported_wrong_rows":
                question = "Get licenses for producer A9906586 in Ohio with accident and health"
                # A session override shows the related rows, which is the reported mistake.
                answer = ask(question, store.published_model(),
                             overrides=[{"element": "relationship:covers_product_line", "use": "expand"}])
                index = next(i for i, s in enumerate(answer["steps"]) if s["kind"] == "relationship")
                correction = store.create_correction("benchmark.viewer", question, answer, index,
                    answer["steps"][index]["element"], "wrong_rows_included", "Licenses without AH appear",
                    "Only licenses that cover accident and health")
                selection = {"kind": "correction", "id": correction["id"]}
            elif setup == "recorded_rejection":
                store.add_decision("relationship:covers_product_line", "rejected",
                                   "Keep unmatched licenses for the coverage report.", author="benchmark.owner")
            before = store.published_model().to_json()
            start = time.monotonic()
            try:
                messages = [{"role": "user", "content": inputs["message"]}] if inputs["message"] else []
                response = assistant.chat(messages, selection, cs_id, user, inputs["mode"])
                proposals, questions = response["proposals"], response["questions"]
                checks = {
                    "published_model_unchanged": store.published_model().to_json() == before,
                    "proposals_pending_review": all(p["status"] == "pending" for p in proposals),
                    "proposals_cite_evidence": all(bool(p["evidence"]) for p in proposals),
                    "confirmations_required": all(p["needs_confirmation_by"] in store.ROLES for p in proposals),
                    "tool_calls_succeeded": not any(t["result"].get("error") for t in response["tool_log"]),
                }
                if expected.get("no_writes"):
                    checks["read_only"] = not proposals and not questions
                for key, actual in (("minimum_proposals", len(proposals)), ("minimum_questions", len(questions))):
                    if key in expected:
                        checks[key] = actual >= expected[key]
                for text in expected.get("reply_contains", []):
                    checks[f"explains_{text}"] = text.lower() in response["reply"].lower()
                if expected.get("question_role"):
                    checks["routes_to_owner"] = any(q["ask_role"] == expected["question_role"] for q in questions)
                if expected.get("proposal_role"):
                    checks["meaning_requires_owner"] = all(p["needs_confirmation_by"] == expected["proposal_role"] for p in proposals)
                draft = store.get_model(response["change_set_id"])
                if expected.get("changed_field"):
                    checks["description_drafted"] = bool(draft.field("licenses", expected["changed_field"])["description"])
                if expected.get("instruction"):
                    checks["instruction_added"] = "keep the rows that have a match" in (
                        draft.get("domain", "producer_licensing").get("ai_context") or {}).get("instructions", "")
                if "regression_rows" in expected:
                    new_tests = [p["after"] for p in proposals if p["kind"] == "test"]
                    checks["regression_expected_rows"] = any(e["expects"]["row_count"] == expected["regression_rows"] for e in new_tests)
                    checks["regression_passes"] = all(r["passed"] for r in run_examples(draft))
                results.append({"id": case["id"], "passed": all(checks.values()), "checks": checks,
                                "elapsed_s": round(time.monotonic() - start, 3), "reply": response["reply"],
                                "proposals": [p["summary"] for p in proposals], "metadata": case["metadata"]})
            except Exception as error:
                results.append({"id": case["id"], "passed": False, "error": f"{type(error).__name__}: {error}"})
        print(json.dumps({"passed": all(r["passed"] for r in results), "cases": results,
                          "model": ai.current().info()["model"] or "offline", "prompt_digest": refs.digest(assistant.SYSTEM_PROMPT),
                          "tools_digest": refs.digest([asdict(t) for t in assistant.TOOL_SPECS]), "dataset_digest": refs.digest(cases),
                          "source": "synthetic licensing fixtures; expected contracts require review for production use"}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm", action="store_true", help="Use the configured LLM instead of the offline assistant")
    parser.add_argument("--output", type=Path, help="Write the full JSON report here")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        _worker(args.llm)
        return 0
    try:
        report = run_evaluation(args.llm)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    for result in report["cases"]:
        failures = [name for name, passed in result.get("checks", {}).items() if not passed]
        print(f"{'PASS' if result['passed'] else 'FAIL'} {result['id']}" +
              (f": {result.get('error') or ', '.join(failures)}" if not result["passed"] else ""))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
