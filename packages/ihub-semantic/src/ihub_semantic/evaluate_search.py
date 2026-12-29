"""Measure search by words on labelled questions: `python -m ihub_semantic.evaluate_search`.

`assets/search_cases.json` holds questions over the licensing and ClinVar samples, each with the cards that
answer it. From those, and from a generated catalog of 59 tables, this derives a family of questions for each
way language trips a word search: a typo, a plural, British spelling, filler around the question, another
word order, capitals, and the forms an identifier is written in. A case passes when a card it expects is
among the first five hits of a search without vectors.

The numbers are the bar a change to word search has to meet (`tests/test_search_relevance.py`). No store is
opened: the models are built in memory.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
import re
import sys

from .model import Model
from .models import normalize

CASES = Path(__file__).with_name("assets") / "search_cases.json"
TOP = 5
BRITISH = {"license": "licence", "licenses": "licences", "organization": "organisation", "color": "colour",
           "center": "centre", "analyze": "analyse", "program": "programme", "catalog": "catalogue"}


@dataclass(frozen=True)
class Case:
    catalog: str
    family: str
    question: str
    expect: tuple[str, ...]


def _model(elements) -> Model:
    model = Model()
    for kind, body in elements:
        body = normalize(kind, body)
        model.put(kind, body["name"], body)
    return model


@cache
def catalogs() -> dict[str, tuple[Model, list[dict]]]:
    """Each catalog's model and source tables. Shared: read-only."""
    from . import clinvar_model, scale_fixture as sf, seed

    plan = sf.layout(*sf.PROFILES["tiny"])
    tables = [{"name": t["name"], "foreign_keys": [],
               "columns": [{"name": c, "type": kind, "nullable": c not in t["pk"], "pk": c in t["pk"]}
                           for c, kind in t["columns"]]} for t in plan["tables"]]
    keys = [{"name": "", "table": t["name"], "columns": local, "ref_table": ref, "ref_columns": remote,
             "unique": False} for t in plan["tables"] for local, ref, remote in t["fks"]]
    return {"licensing": (_model(seed.seed_elements()), []),
            "clinvar": (_model(clinvar_model.seed_elements()), []),
            "scale": (_model(sf.catalog_elements(tables, keys)), tables)}


# ------------------------------------------------------------ families


def _longest(words: list[str], least: int) -> int | None:
    """The place of the longest word that is letters only, the first of equals."""
    places = [i for i, word in enumerate(words) if word.isalpha() and len(word) >= least]
    return max(places, key=lambda i: (len(words[i]), -i)) if places else None


def _words(question: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+|[^A-Za-z0-9]+", question)


def typo(question: str) -> str | None:
    """Two neighbouring letters of the longest word change places."""
    words = _words(question)
    place = _longest(words, 6)
    if place is None:
        return None
    word = words[place]
    at = len(word) // 2
    while at < len(word) - 1 and word[at - 1] == word[at]:
        at += 1
    words[place] = word[:at - 1] + word[at] + word[at - 1] + word[at + 1:]
    return "".join(words)


def plural(question: str) -> str | None:
    """The longest word changes number."""
    words = _words(question)
    place = _longest(words, 4)
    if place is None:
        return None
    word = words[place]
    low = word.lower()
    if low.endswith(("ss", "us", "is")):
        return None
    if low.endswith("ies"):
        word = word[:-3] + "y"
    elif low.endswith("s"):
        word = word[:-1]
    elif low.endswith("y") and low[-2] not in "aeiou":
        word = word[:-1] + "ies"
    elif low.endswith(("x", "ch", "sh")):
        word += "es"
    else:
        word += "s"
    words[place] = word
    return "".join(words)


def british(question: str) -> str | None:
    words = _words(question)
    changed = [BRITISH.get(word.lower(), word) for word in words]
    return "".join(changed) if changed != words else None


def filler(question: str) -> str:
    return f"Could you please show me {question.rstrip('?')}? Thanks a lot"


def order(question: str) -> str | None:
    words = question.rstrip("?").split()
    return " ".join(reversed(words)) if len(words) > 1 else None


def capitals(question: str) -> str:
    return question.upper()


FAMILIES: dict[str, Callable[[str], str | None]] = {
    "typo": typo, "plural": plural, "british": british, "filler": filler, "order": order, "capitals": capitals}


def _camel(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() for part in rest)


def _identifier_cases(catalog: str, model: Model, expect: tuple[str, ...]) -> list[Case]:
    """A field asked for by its name as code writes it. Its bare name is every field of that name."""
    found = re.fullmatch(r"dataset:([^/]+)/fields/(.+)", expect[0])
    if not found or "_" not in found[2]:
        return []
    dataset, field = found.groups()
    same = tuple(f"dataset:{ds['name']}/fields/{field}" for ds in model.datasets()
                 if any(f["name"] == field for f in ds["fields"]))
    return [Case(catalog, "identifier", field, same), Case(catalog, "identifier", _camel(field), same),
            Case(catalog, "identifier", f"{dataset}.{field}", (expect[0],))]


def _scale_cases(model: Model) -> list[Case]:
    """Every sixth dataset of the generated catalog, by the forms its table's name is written in, and one of
    its columns."""
    found = []
    for ds in sorted(model.datasets(), key=lambda d: d["name"])[::6]:
        table = ds["source"]
        if len(table) > 40:
            continue
        refs = (f"dataset:{ds['name']}", f"technical:{table}")
        parts = re.split(r"[_ ]+", table)
        found.append(Case("scale", "identifier", " ".join(parts).lower(), refs))
        found.append(Case("scale", "identifier", "".join(part.capitalize() for part in parts), refs))
        found.append(Case("scale", "identifier", f"dbo.{table}", refs))
        field = ds["fields"][min(6, len(ds["fields"]) - 1)]
        found.append(Case("scale", "column", f"{field['name']} of {ds['label'].lower()}",
                          (f"dataset:{ds['name']}/fields/{field['name']}",)))
    return found


@cache
def cases() -> tuple[Case, ...]:
    spec = json.loads(CASES.read_text(encoding="utf-8"))
    found = []
    for catalog, (model, _) in catalogs().items():
        for item in spec.get(catalog, []):
            base = Case(catalog, "base", item["question"], tuple(item["expect"]))
            found.append(base)
            for family, change in FAMILIES.items():
                changed = change(base.question)
                if changed and changed != base.question:
                    found.append(Case(catalog, family, changed, base.expect))
            found += _identifier_cases(catalog, model, base.expect)
    found += _scale_cases(catalogs()["scale"][0])
    return tuple(dict.fromkeys(found))


# ------------------------------------------------------------ measuring


def searching(make: Callable[[], object] | None = None) -> Callable[[Model, list[dict], str], list[str]]:
    """A search by words alone that keeps each catalog's words in an index of its own from `make`: a
    deployment's index holds one catalog. Without `make` the indexes are SQLite in memory, so an evaluation
    writes to no store. A catalog's cards are indexed whole before its first question, as an indexer would
    have, and an index that is filled in the background is waited for."""
    import dataclasses

    from ihub_retrieval import Fts5Index

    from . import ai, indexing, retrieval
    indexes: dict[int, tuple[Model, object]] = {}

    def search(model: Model, tables: list[dict], question: str) -> list[str]:
        if id(model) not in indexes:
            index = (make or Fts5Index)()
            indexing.write_words([doc for corpus in retrieval.corpora(model, tables) for doc in corpus.documents()], index)
            settle = getattr(index, "settle", None)
            if settle is not None and not settle():
                raise RuntimeError("The word index did not finish indexing in time")
            indexes[id(model)] = (model, index)
        with ai.use(dataclasses.replace(ai.current(), words=indexes[id(model)][1])):
            return [hit["ref"] for hit in retrieval.search(model, question, tables=tables, dense=False, limit=TOP)["hits"]]

    return search


by_words = searching()


def run(search: Callable[[Model, list[dict], str], list[str]] = by_words) -> dict:
    """Recall at five and mean reciprocal rank for each family, with the cases that failed."""
    families: dict[str, list[float]] = {}
    failures = []
    ranked: dict[tuple[str, str], list[str]] = {}
    for case in cases():
        model, tables = catalogs()[case.catalog]
        hits = search(model, tables, case.question)[:TOP]
        ranked[case.catalog, case.question] = hits
        place = next((n for n, ref in enumerate(hits, 1) if ref in case.expect), None)
        families.setdefault(case.family, []).append(1 / place if place else 0.0)
        if place is None:
            failures.append({"family": case.family, "catalog": case.catalog, "question": case.question,
                             "expect": list(case.expect[:2]), "got": hits[:3]})
    summary = {family: {"cases": len(scores), "recall": round(sum(1 for s in scores if s) / len(scores), 3),
                        "mrr": round(sum(scores) / len(scores), 3)} for family, scores in families.items()}
    every = [s for scores in families.values() for s in scores]
    summary["all"] = {"cases": len(every), "recall": round(sum(1 for s in every if s) / len(every), 3),
                      "mrr": round(sum(every) / len(every), 3)}
    return {"families": summary, "failures": failures, "ranked": ranked}


def main():
    result = run()
    print(f"{'family':<12}{'cases':>6}{'recall@5':>10}{'MRR':>8}")
    for family, numbers in result["families"].items():
        print(f"{family:<12}{numbers['cases']:>6}{numbers['recall']:>10.3f}{numbers['mrr']:>8.3f}")
    if "--failures" in sys.argv:
        for failure in result["failures"]:
            print(json.dumps(failure))


if __name__ == "__main__":
    main()
