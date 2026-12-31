"""Repeatable evaluation of investigations: questions about published definitions, asked with a team's agent and skill.

A scripted chat model shows that a run is bounded and that what it cites is checked, and nothing of whether its answers
are good. These cases are for the chat model a deployment uses. Each says what a right answer cites, what it has to say
and must not say, and what the app leaves open whatever the model writes.

Run: python -m ihub_semantic.evaluate_investigations [--llm] [--output report.json]
Offline, each case is planned: the definitions a right answer cites are given to the run or within its reach, and the
app finds what is open. With --llm the configured chat model answers every case, which calls its provider. Always in a
disposable subprocess and database, on the licensing sample, with agent files that are texts of the cases. An answer
that passes can still be wrong, so read those of a new model: the report has them whole.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import time

from .evaluate_answers import command, disposable

CASES = Path(__file__).with_name("assets") / "investigation_cases.json"
REPOSITORY, PERSON = "evaluation/agent-files", {"name": "evaluation", "role": "viewer"}
STATEMENTS = 8  # as many as a run is asked for at most (`investigation.plan.RULES`)
# How an answer says that something is not written down, not held or not done: a negation and, at most three words on in
# the same sentence, a word for that. "Suspended licenses are not counted" says nothing of the kind.
_ON = r"[^\w.;:]+"
ADMITS = re.compile(
    rf"(?i)(?:\b(?:no|not|never|cannot|neither|nor|none|nothing)\b|n[’']t\b)(?!{_ON}(?:be{_ON})?(?:counted|included|active)\b)"
    rf"(?:{_ON}[\w’']+){{0,3}}?{_ON}(?:access|answer|attribut|available|cit|command|contain|count|data|decid|defin|describ|document|establish|"
    r"execut|exist|explain|figure|f[io]und?|giv|held|hold|identif|includ|indicat|known|link|list|mention|name|number|open|perform|polic|"
    r"provid|publish|read|record|refer|row|rule|run|sa(?:y|id)|see|show|specif|stat(?!us)|suppl|support|t(?:ell|old)|total|value|writ)"
    r"|\bun(?:able|available|documented|known|named|recorded|specified|stated|written)\b")


def planned(expects: dict, plan) -> dict[str, bool]:
    """What a plan answers for before any model is asked: what a right answer cites is given in full or can be read,
    and the app names what is open."""
    from .investigation.evidence import LINEAGE
    reads = {one.read for one in plan.allowed}
    near = {ref for item in plan.evidence for ref in item.covers}
    if "definition" in reads:
        near |= {link.id for link in plan.links}

    def reached(ref: str) -> bool:
        if ref.startswith(LINEAGE):
            return "lineage" in reads and reached(ref.removeprefix(LINEAGE))
        return ref in near or ref.partition("/")[0] in near and "definition" in reads
    checks = {"can run": all(stop.code == "no_model" for stop in plan.blocking)}
    checks |= {f"reaches {' or '.join(group)}": any(map(reached, group)) for group in expects.get("cites", [])}
    return checks | {f"finds open: {ref}": any(gap.about == ref for gap in plan.gaps) for ref in expects.get("open", [])}


def answered(expects: dict, outcome) -> dict[str, bool]:
    """What an answer has to do: cite a definition of each group in a statement that holds, say what `says` describes and
    never what `never` does, admit what the definitions do not hold, and name nothing the run did not have."""
    statements = outcome.statements
    said = "\n".join(one.text for one in statements)
    written = "\n".join([said, *(point.text for point in outcome.points if point.kind == "model")])
    cited = {ref for one in statements if one.verified for ref in one.cites}
    checks = {"answers": outcome.status == "ok" and 1 <= len(statements) <= STATEMENTS,
              "cites nothing it did not have": not any(one.missing for one in statements)}
    checks |= {f"cites {' or '.join(group)}": bool(cited & set(group)) for group in expects.get("cites", [])}
    checks |= {f"says {what}": re.search(pattern, written) is not None for what, pattern in expects.get("says", {}).items()}
    if expects.get("unknown"):
        checks["says that it is not known"] = ADMITS.search(written) is not None
    return checks | {f"does not state {what}": re.search(pattern, said) is None for what, pattern in expects.get("never", {}).items()}


def _worker(use_llm: bool) -> None:
    with disposable(use_llm):
        from ihub_assets import read
        from ihub_assets.testing import Repository
        from . import ai, asset_store, checks as data_checks, refs, store
        from .investigation import plan as planning, run as running

        spec, model = json.loads(CASES.read_text(encoding="utf-8")), store.published_model()
        # What the data holds is known from the checks somebody ran before.
        data_checks.run(data_checks.plan(model, {"dataset:licenses"}, data_checks.DATA_KINDS))
        team = Repository(spec["files"])
        files = planning.Files(asset_store.publish(REPOSITORY, asset_store.begin(REPOSITORY, PERSON["name"]), branch="main", by=PERSON["name"],
                                                   inventory=read(team, team.resolve("main"))), spec["tools"])
        results = []
        for case in spec["cases"]:
            result = {"id": case["id"], "names": case["names"], "question": case["question"]}
            started = time.monotonic()
            try:
                plan = planning.make(model, planning.Asked(case["ref"], REPOSITORY, spec["agent"], tuple(case["skills"])), files)
                checks = planned(case["expects"], plan)
                if use_llm and checks["can run"]:
                    outcome = running.run(plan, model, case["question"], lambda read: True, user=PERSON)
                    checks |= answered(case["expects"], outcome)
                    result |= {"status": outcome.status, "reason": outcome.reason, "usage": outcome.usage,
                               "statements": [{"text": one.text, "cites": one.cites, "missing": one.missing} for one in outcome.statements],
                               "open_points": [{"text": one.text, "about": one.about, "kind": one.kind} for one in outcome.points],
                               "reads": [{"id": one.id, "status": one.status, "reason": one.reason} for one in outcome.calls]}
                results.append(result | {"passed": all(checks.values()), "checks": checks, "elapsed_s": round(time.monotonic() - started, 3)})
            except Exception as error:
                results.append(result | {"passed": False, "error": f"{type(error).__name__}: {error}"})
        print(json.dumps({"passed": all(one["passed"] for one in results), "cases": results,
                          "model": (ai.current().info()["model"] if use_llm else None) or "none, planned only",
                          "dataset_digest": refs.digest(spec),
                          "source": "synthetic licensing fixtures; what passes here says nothing of another catalog or other files"}))


if __name__ == "__main__":
    raise SystemExit(command("ihub_semantic.evaluate_investigations", __doc__, _worker))
