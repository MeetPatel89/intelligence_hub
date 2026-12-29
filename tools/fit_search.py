"""Fit word search's BM25F weights on the labelled questions, and say whether to change the ones in use.

    uv run tools/fit_search.py            # one weight changed at a time, as a table
    uv run tools/fit_search.py --grid     # every combination of the grid (ten minutes)
    uv run tools/fit_search.py --json     # either as JSON, to keep with a change

Every setting tried ranks every labelled question (`ihub_semantic.evaluate_search`). A setting is judged on
questions it was not chosen by: the best one is picked on all catalogs but one and scored on that one, for each
catalog in turn (scikit-learn's `LeaveOneGroupOut`, the catalog being the group). The weights in
`ihub_retrieval.ranking` are worth changing only when the settings chosen that way score better on the held-out
questions taken together, and no worse on any one catalog. The tool then names the setting to take: the best
on every question among those that lower no family of questions, and of equals the one that changes the fewest
weights.

Three catalogs cannot support choosing six weights at once, so the settings tried by default are the weights in
use with one of them changed. `--grid` tries every combination, to show what that would choose and how it
holds on a catalog it did not see. The tool changes nothing itself, and reads no store and no `.env`: the
catalogs are the samples and the scale fixture, indexed in memory.
"""
from __future__ import annotations

import json
import os
import sys

os.environ["CATALOG_TESTING"] = "1"  # no .env, and a temporary data directory: this is a measurement

import numpy as np  # noqa: E402
from sklearn.model_selection import LeaveOneGroupOut, ParameterGrid  # noqa: E402

from ihub_retrieval import ranking  # noqa: E402
from ihub_semantic import evaluate_search  # noqa: E402

GRID = {
    "names": [2.0, 3.0, 4.0, 6.0], "examples": [1.0, 2.0, 3.0], "b_names": [0.0, 0.3, 0.5, 0.75],
    "b_body": [0.5, 0.75], "b_examples": [0.0, 0.5], "k1": [0.9, 1.2, 1.6],
}
# The values each weight is given when it alone changes.
STEPS = {
    "names": [1.5, 2.0, 4.0, 6.0], "examples": [1.0, 1.5, 3.0], "b_names": [0.15, 0.3, 0.5, 0.75],
    "b_body": [0.5, 0.6, 0.9], "b_examples": [0.0, 0.25, 0.75], "k1": [0.9, 1.6, 2.0],
}
# What counts as better or worse: this much mean reciprocal rank.
MARGIN = 0.005


def weights(setting: dict) -> ranking.Weights:
    return ranking.Weights((setting["names"], 1.0, setting["examples"]),
                           (setting["b_names"], setting["b_body"], setting["b_examples"]), setting["k1"])


def setting_of(value: ranking.Weights) -> dict:
    return {"names": value.weight[0], "examples": value.weight[2], "b_names": value.b[0], "b_body": value.b[1],
            "b_examples": value.b[2], "k1": value.k1}


def measure(cases, setting: dict) -> np.ndarray:
    """(reciprocal rank, found in the first five) of each case with these weights."""
    kept = ranking.WEIGHTS
    ranking.WEIGHTS = weights(setting)
    try:
        ranked = evaluate_search.run()["ranked"]
    finally:
        ranking.WEIGHTS = kept
    rows = []
    for case in cases:
        hits = ranked[case.catalog, case.question]
        place = next((n for n, ref in enumerate(hits, 1) if ref in case.expect), None)
        rows.append((1 / place if place else 0.0, 1.0 if place else 0.0))
    return np.array(rows)


def main() -> None:
    cases = evaluate_search.cases()
    in_use = setting_of(ranking.WEIGHTS)
    tried = (ParameterGrid(GRID) if "--grid" in sys.argv else
             [{**in_use, name: value} for name, values in STEPS.items() for value in values])
    settings = [in_use] + [s for s in tried if s != in_use]
    scores = np.stack([measure(cases, setting) for setting in settings])  # setting x case x (rank, found)
    catalogs = np.array([case.catalog for case in cases])
    families = sorted({case.family for case in cases})
    changed = np.array([sum(setting[name] != in_use[name] for name in in_use) for setting in settings])

    def best(mask: np.ndarray, among: np.ndarray | None = None) -> int:
        """The setting with the best reciprocal rank, then recall, on these cases; of equals, the one that
        changes the fewest weights."""
        means = scores[:, mask, :].mean(axis=1)
        order = np.lexsort((changed, -means[:, 1].round(6), -means[:, 0].round(6)))
        return int(next(place for place in order if among is None or among[place]))

    folds = []
    held_out = np.zeros((len(cases), 2))
    for train, held in LeaveOneGroupOut().split(np.zeros(len(cases)), groups=catalogs):
        chosen = best(np.isin(np.arange(len(cases)), train))
        held_out[held] = scores[chosen, held]
        folds.append({"held_out": str(catalogs[held[0]]), "cases": len(held), "chosen": settings[chosen],
                      "chosen_mrr": round(float(scores[chosen, held, 0].mean()), 4),
                      "in_use_mrr": round(float(scores[0, held, 0].mean()), 4),
                      "chosen_recall": round(float(scores[chosen, held, 1].mean()), 4),
                      "in_use_recall": round(float(scores[0, held, 1].mean()), 4)})
    together = {"chosen_mrr": round(float(held_out[:, 0].mean()), 4), "in_use_mrr": round(float(scores[0, :, 0].mean()), 4),
                "chosen_recall": round(float(held_out[:, 1].mean()), 4),
                "in_use_recall": round(float(scores[0, :, 1].mean()), 4)}

    def by_family(place: int) -> dict:
        found = {}
        for family in families + ["all"]:
            mask = np.array([family in ("all", case.family) for case in cases])
            found[family] = [round(float(scores[place, mask, 1].mean()), 3), round(float(scores[place, mask, 0].mean()), 3)]
        return found

    ours = by_family(0)
    lowers_none = np.array([all(theirs[0] >= ours[family][0] and theirs[1] >= ours[family][1]
                                for family, theirs in by_family(place).items()) for place in range(len(settings))])
    take = best(np.ones(len(cases), dtype=bool), lowers_none)
    change = (together["chosen_mrr"] >= together["in_use_mrr"] + MARGIN
              and together["chosen_recall"] >= together["in_use_recall"]
              and all(fold["chosen_mrr"] >= fold["in_use_mrr"] - MARGIN for fold in folds) and take != 0)
    result = {"tried": "grid" if "--grid" in sys.argv else "one weight", "settings": len(settings), "cases": len(cases),
              "in_use": in_use, "folds": folds, "held_out": together,
              "take": settings[take], "in_use_by_family": ours, "take_by_family": by_family(take), "change": change}
    if "--json" in sys.argv:
        print(json.dumps(result, indent=2))
        return
    print(f"{len(settings)} settings on {len(cases)} labelled questions\n\nIn use: {in_use}")
    for fold in folds:
        print(f"\nHeld out: {fold['held_out']} ({fold['cases']} questions)\n  chosen on the others: {fold['chosen']}\n"
              f"  reciprocal rank {fold['chosen_mrr']} against {fold['in_use_mrr']} in use; "
              f"recall at 5 {fold['chosen_recall']} against {fold['in_use_recall']}")
    print(f"\nHeld-out questions together: reciprocal rank {together['chosen_mrr']} against {together['in_use_mrr']} "
          f"in use; recall at 5 {together['chosen_recall']} against {together['in_use_recall']}")
    print(f"\nBest on every question that lowers no family: {settings[take]}\n\n{'family':<12}{'in use':>16}{'that one':>16}")
    for family in families + ["all"]:
        mine, theirs = ours[family], result["take_by_family"][family]
        print(f"{family:<12}{mine[0]:>9.3f}/{mine[1]:.3f}{theirs[0]:>10.3f}/{theirs[1]:.3f}")
    print("\nChange the weights to that one: fitted settings do better on questions they were not chosen by."
          if change else "\nKeep the weights: fitted settings do no better on questions they were not chosen by.")


if __name__ == "__main__":
    main()
