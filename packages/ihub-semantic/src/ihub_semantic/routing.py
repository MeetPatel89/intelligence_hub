"""Which dataset answers a question when no verified query does.

Retrieval decides. One search ranks the dataset cards and field cards in scope and returns the best
`ROUTING_HITS` of them. A dataset's score is the best word (lexical) and meaning (vector) match among those
of its own card and its fields' cards, each taken relative to the strongest match of that kind; in hybrid
mode the two are averaged. A dataset none of whose cards is among the best scores nothing. Datasets within
`DATASET_TIE_MARGIN` of the top score are tied, and a tie goes to the dataset the question names
earliest. A name alone never outranks a clearly better match. When nothing matches at all, the named
dataset, then the domain's identifier-default dataset, then the first dataset is used, with a note
saying so. The answer and the trace carry the best `CANDIDATES` datasets, with the chosen one among them, and
`total`, the number in scope.
"""
from __future__ import annotations

import re

from . import refs, tracing
from .model import Model
from .retrieval import search

DATASET_TIE_MARGIN = 0.10
# Cards one question ranks. The strongest word match and the strongest meaning match are always among them, and
# so are the cards of any dataset close enough to the top to tie.
ROUTING_HITS = 200
# Datasets kept in the answer and the trace, best first.
CANDIDATES = 50


def name_terms(ds: dict) -> list[str]:
    """Phrases that name a dataset in a question: its label, its name in words, and a singular label."""
    label = ds["label"].lower()
    terms = {label, ds["name"].replace("_", " ")}
    if label.endswith("s"):
        terms.add(label[:-1])
    return sorted(terms, key=len, reverse=True)


def named_at(question: str, ds: dict) -> int | None:
    """Where the question first names the dataset, if it does."""
    ql = question.lower()
    found = [m.start() for t in name_terms(ds) if t in ql and (m := re.search(rf"\b{re.escape(t)}\b", ql))]
    return min(found) if found else None


def rank_datasets(question: str, model: Model, domain: str | None = None, *, dense: bool = True) -> dict:
    """Rank the datasets in scope for a question and choose one.

    Returns {dataset, reason, fallback, named, mode, warnings, candidates, total}; `fallback` says no catalog
    text matched the question and `named` that the question names the chosen dataset. `candidates` are the best
    `CANDIDATES` datasets of the `total` in scope, the chosen one among them. Each has its ref, label, relative
    score, raw lexical and vector scores, the card that matched best, and tied/chosen flags."""
    datasets = model.datasets(domain)
    if not datasets:
        return {"dataset": None, "reason": "No datasets are published in this domain yet.", "fallback": True,
                "named": False, "mode": "lexical", "warnings": [], "candidates": [], "total": 0}
    names = {ds["name"]: ds for ds in datasets}
    size = min(ROUTING_HITS, len(datasets) + sum(len(ds["fields"]) for ds in datasets))
    result = search(model, question, domain=domain, kinds=["dataset", "field"], limit=size, cap=size, tables=[],
                    dense=dense)
    lexical: dict[str, float] = {}
    vector: dict[str, float] = {}
    via: dict[str, tuple[float, str]] = {}
    for hit in result["hits"]:
        name = refs.parse(hit["ref"])[1]
        if name not in names:
            continue
        lexical[name] = max(lexical.get(name, 0.0), hit["lexical_score"])
        vector[name] = max(vector.get(name, 0.0), hit["vector_score"])
        strength = hit["lexical_score"] + hit["vector_score"]
        if strength > via.get(name, (-1.0, ""))[0]:
            via[name] = (strength, hit["label"])
    top_lexical, top_vector = max(lexical.values(), default=0.0), max(vector.values(), default=0.0)

    def score(name: str) -> float:
        parts = ([lexical.get(name, 0.0) / top_lexical] if top_lexical else []) + (
            [vector.get(name, 0.0) / top_vector] if top_vector else [])
        return sum(parts) / len(parts) if parts else 0.0

    scores = {name: score(name) for name in names}
    top = max(scores.values())
    positions = {name: named_at(question, ds) for name, ds in names.items()}
    order = list(names)
    place = {name: i for i, name in enumerate(order)}

    def earliest_named(candidates):
        named = [n for n in candidates if positions[n] is not None]
        return min(named, key=lambda n: (positions[n], place[n])) if named else None

    fallback = top <= 0
    tied: list[str] = []
    if not fallback:
        tied = [n for n in order if scores[n] >= top * (1 - DATASET_TIE_MARGIN)]
        best = max(tied, key=lambda n: (scores[n], -place[n]))
        named = earliest_named(tied) if len(tied) > 1 else None
        if named:
            chosen = named
            reason = (f"{names[named]['label']} is within {DATASET_TIE_MARGIN:.0%} of the best catalog match "
                      f"and the question names it.")
        else:
            chosen = best
            reason = f"{names[best]['label']} is the best catalog match" + (
                f" (via {via[best][1]})." if best in via else ".")
    else:
        named = earliest_named(order)
        identifier = ((model.get("domain", domain) or {}).get("identifier_default") or {}) if domain else {}
        default = identifier.get("field", "").partition(".")[0]
        if named:
            chosen, reason = named, f"No catalog text matched the question; it names {names[named]['label']}."
        elif default in names:
            chosen, reason = default, (f"No catalog text matched the question; used {names[default]['label']}, "
                                       "the domain's dataset for identifiers.")
        else:
            chosen, reason = order[0], (f"No catalog text matched the question; used {names[order[0]]['label']}, "
                                        "the first dataset in the domain.")
    ranked = sorted(order, key=lambda n: (-scores[n], place[n]))
    if chosen not in ranked[:CANDIDATES]:  # a fallback, or a named dataset far down a long tie
        ranked = ranked[:CANDIDATES - 1] + [chosen]
    tied_names = set(tied)
    candidates = [{"ref": model.ref(n), "label": names[n]["label"], "score": round(scores[n], 4),
                   "lexical": round(lexical.get(n, 0.0), 4), "vector": round(vector.get(n, 0.0), 4),
                   "via": via[n][1] if n in via else None, "named": positions[n] is not None,
                   "tied": n in tied_names and len(tied) > 1, "chosen": n == chosen} for n in ranked[:CANDIDATES]]
    tracing.add_retrieval("datasets", result, candidates, reason=reason, tie_margin=DATASET_TIE_MARGIN,
                          considered=len(datasets))
    return {"dataset": names[chosen], "reason": reason, "fallback": fallback, "named": positions[chosen] is not None,
            "mode": result["mode"],
            "warnings": result["warnings"], "candidates": candidates, "total": len(datasets)}
