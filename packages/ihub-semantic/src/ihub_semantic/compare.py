"""Compare several reference queries that claim to answer the same question (design 5.6).

Two kinds of rows: structure (which tables, match conditions, join types, classification rules) and
behaviour (what each variant actually returns). Behaviour is compared for every value of the question's
inputs found in the data, not only the literals in the SQL, which is how the cases where the variants
disagree (a producer with no key, with both keys) are found. Those cases become counterexample tests.
"""

from __future__ import annotations

import re

from sqlglot import exp

from .db import QueryRejected, run_source_query
from .compiler import q
from .describe import JOIN_PLAIN
from .extract import Extractor, _conjuncts
from .model import Model, field_column, value_groups
from .runtime import ask, identity_counts

RULE = "‹classification rule›"


def _norm(node: exp.Expression, names: dict[str, str], keep_case: bool = False) -> str:
    node = node.copy()
    if not keep_case:
        for case in list(node.find_all(exp.Case)):
            if case is not node:
                case.replace(exp.column("__rule__"))
    for c in node.find_all(exp.Column):
        if c.table in names:
            c.set("table", exp.to_identifier(names[c.table]))
    if isinstance(node, exp.EQ) and isinstance(node.left, exp.Column) and isinstance(node.right, exp.Column):
        text = " = ".join(sorted([node.left.sql(dialect="sqlite"), node.right.sql(dialect="sqlite")]))
    else:
        text = node.sql(dialect="sqlite")
    return re.sub(r"\s+", " ", text).replace('"', "").replace("__rule__", RULE)


def _structure(ex: Extractor) -> dict[str, str]:
    tree = ex.tree
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    names = {t.alias_or_name: t.name for t in tree.find_all(exp.Table)}
    out: dict[str, str] = {}
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is not None and isinstance(from_.this, exp.Table):
        out["Starts from"] = from_.this.name
    for j in select.args.get("joins") or []:
        if not isinstance(j.this, exp.Table):
            continue
        table, alias = j.this.name, j.this.alias_or_name
        kind = "LEFT JOIN" if (j.side or "").upper() == "LEFT" else "INNER JOIN"
        if alias in ex.null_rejected:
            kind += ", but WHERE drops unmatched rows (acts as INNER)"
        out[f"Join type · {table}"] = kind
        out[f"Match · {table}"] = "; ".join(sorted(_norm(c, names) for c in _conjuncts(j.args.get("on")))) or "(none)"
    cases = [c for c in select.find_all(exp.Case) if c.find_ancestor(exp.Case) is None]
    if cases:
        out["Classification rule"] = " | ".join(_norm(c, names, keep_case=True) for c in cases)
    where = select.args.get("where")
    if where:
        out["Filters"] = "; ".join(sorted(_norm(c, names) for c in _conjuncts(where.this)))
    return out


def _published_cell(element: str, model: Model, base_ds: dict | None, ex: Extractor) -> str:
    kind, _, table = element.partition(" · ")
    if kind in ("Join type", "Match"):
        ds = model.dataset_for_table(table, ex.domain)
        if ds and base_ds:
            for rel in model.relationships_between(base_ds["name"], ds["name"]):
                if kind == "Match":
                    return f"“{rel['label']}”: " + " and ".join(
                        f"{a} = {b}" for a, b in model.join_pairs(rel, base_ds["name"]))
                return f"“{rel['label']}”: {rel['cardinality'].replace('_', ' ')}; {JOIN_PLAIN[rel['join_type']]}"
        inside = [d["label"] for d in model.all("base_query")
                  if re.search(rf"\b{re.escape(table)}\b", d["source"], re.I)]
        if inside:
            return f"Inside base query “{inside[0]}” (reviewed SQL)"
        return "Not modeled" if not ds else f"Dataset “{ds['label']}”, no relationship from {base_ds['label'] if base_ds else 'the base'}"
    if kind == "Classification rule":
        select = ex.tree if isinstance(ex.tree, exp.Select) else ex.tree.find(exp.Select)
        tables = {t.name.lower() for c in select.find_all(exp.Case) for t in c.find_all(exp.Table)}
        hits = []
        for d in model.datasets():
            for f in d["fields"]:
                if field_column(f) is not None:
                    continue
                expression = f["expression"]
                calc = " ".join([expression.get("sql") or ""] + [v["expression"] for v in expression.get("dialects", [])])
                if tables and any(re.search(rf"\b{re.escape(t)}\b", calc, re.I) for t in tables):
                    hits.append(f"Field “{f['label']}”: {f['description'] or 'calculated (reviewed SQL)'}")
        return " | ".join(hits) or "No published rule over the same tables"
    if kind == "Starts from":
        return f"Dataset “{base_ds['label']}”" if base_ds else "Not published"
    return "Question inputs (not part of the model)"


def _substitute(question: str, model: Model, changes: list[tuple[str, str, str]]) -> str | None:
    """Rewrite the question for other input values: [(dataset.field, old literal, new literal)]."""
    out = question
    for ref, old, new in changes:
        if old == new:
            continue
        field = model.field(*ref.split(".", 1))
        mapping = model.value_mapping(field.get("value_mapping")) if field else None
        groups = value_groups(mapping)

        def entry(literal):
            for label, codes in groups.items():
                if literal in {str(c) for c in codes}:
                    synonyms = sorted({s for v in mapping["values"] if v["label"] == label for s in v.get("synonyms", [])})
                    return {"label": label, "codes": codes, "synonyms": synonyms}
            return None

        previous, following = entry(old), entry(new)
        names = ([previous["label"], *previous["synonyms"]] if previous else []) + [old]
        # Comparison cells represent individual codes even when several codes share a label.
        replacement = following["label"] if following and len(following["codes"]) == 1 else new
        for phrase in sorted(names, key=len, reverse=True):
            m = re.search(rf"(?<![\w&]){re.escape(phrase)}(?![\w&])", out, re.I)
            if m:
                out = out[: m.start()] + replacement + out[m.end():]
                break
        else:
            return None
    return out


def _published_answer(question: str | None, model: Model, domain: str | None, literals: list[str]) -> dict | None:
    if not question:
        return None
    res = ask(question, model, domain)
    if res.get("error"):
        return None
    plan = res["query"]
    used = {str(v) for f in plan["filters"] for v in f["values"]} | \
           {str(v) for r in plan["related"] + plan["include"] for f in r["where"] for v in f["values"]}
    if not all(lit in used for lit in literals):
        return None  # the rewritten question was not understood the same way
    ds = model.dataset(plan["dataset"])
    counts = identity_counts(ds, res)
    return {"keys": counts, "rows": res["row_count"]} if counts is not None else None


def compare(queries: list[dict], model: Model, domain: str | None = None) -> dict:
    variants, extractors = [], []
    for n, qy in enumerate(queries, start=1):
        name = qy.get("name") or f"Variant {n}"
        ex = Extractor(qy["sql"], qy.get("dialect", "sqlite"), model, qy.get("question", ""), domain)
        res = ex.run()
        variants.append({"name": name, "error": res["errors"][0] if res["errors"] else None})
        extractors.append(None if res["errors"] else ex)
    live = [(v, ex) for v, ex in zip(variants, extractors) if ex]
    question = next((qy.get("question") for qy in queries if qy.get("question")), "")
    out = {"variants": variants, "rows": [], "instances": [], "notes": [], "question": question, "base": None}
    if len(live) < 2:
        out["notes"].append("At least two queries that parse are needed to compare.")
        return out

    # ---- structure
    structures = [_structure(ex) if ex else {} for ex in extractors]
    first = live[0][1]
    base_ds = first.ds_for(first.base_alias)
    elements = list(dict.fromkeys(k for s in structures for k in s))
    for el in elements:
        cells = [s.get(el, "—") if ex else "(does not parse)" for s, ex in zip(structures, extractors)]
        out["rows"].append({"element": el, "group": "structure", "cells": cells,
                            "published": _published_cell(el, model, base_ds, first),
                            "differs": len({c for c, ex in zip(cells, extractors) if ex}) > 1})

    # ---- behaviour: run every variant with its question inputs turned into columns
    single = [{p["field"] for p in ex.param_filters if len(p["literals"]) == 1} for _, ex in live]
    common = sorted(set.intersection(*single)) if single else []
    promoted = []
    for _, ex in live:
        try:
            promoted.append(ex.build_promoted(set(common)))
        except Exception:  # noqa: BLE001 - a variant that cannot be rewritten is reported, not fatal
            promoted.append(None)
    same_base = len({ex.ds_for(ex.base_alias)["name"] if ex.ds_for(ex.base_alias) else None for _, ex in live}) == 1
    if not base_ds or not same_base or any(not p or not p["identity"] for p in promoted):
        out["notes"].append("Results are not compared: every variant must start from the same published dataset "
                            "with an identity, and be a plain SELECT (no GROUP BY / UNION).")
        return out
    out["base"] = {"dataset": base_ds["name"], "label": base_ds["label"],
                   "identity": [model.field(base_ds["name"], i)["label"] for i in base_ds["primary_key"]]}
    results: list[dict[tuple, dict[str, int]]] = []
    for (v, ex), p in zip(live, promoted):
        cols = [p["stripped"][f] for f in common] + [o for _, o in p["identity"]]
        sel = ", ".join(q(c) for c in cols)
        try:
            rows = run_source_query(f"SELECT {sel}, COUNT(*) FROM ({p['sql']}) AS compared GROUP BY {sel}", max_rows=50000)["rows"]
        except QueryRejected as e:
            v["error"] = f"Could not run: {e}"
            rows = []
        by_instance: dict[tuple, dict[str, int]] = {}
        for r in rows:
            inst = tuple(str(x) for x in r[: len(common)])
            key = "|".join(str(x) for x in r[len(common): -1])
            by_instance.setdefault(inst, {})[key] = r[-1]
        results.append(by_instance)

    original = tuple(next(p["literals"][0] for p in first.param_filters if p["field"] == f) for f in common)
    instances = sorted({i for r in results for i in r}, key=lambda i: (sum(len(r.get(i, {})) for r in results), i))
    chosen, seen = [original] if common else [()], {}
    for inst in instances:
        answers = [r.get(inst, {}) for r in results]
        if inst == original or all(a == answers[0] for a in answers):
            continue
        pattern = tuple(next(n for n, b in enumerate(answers) if b == a) for a in answers) + (
            any(not a for a in answers), any(n > 1 for a in answers for n in a.values()))
        if seen.get(pattern, 0) < 2 and len(chosen) < 9:
            seen[pattern] = seen.get(pattern, 0) + 1
            chosen.append(inst)

    def label(inst: tuple) -> str:
        parts = []
        for ref, lit in zip(common, inst):
            f = model.field(*ref.split(".", 1))
            groups = value_groups(model.value_mapping(f.get("value_mapping")))
            name = next((label for label, codes in groups.items() if lit in {str(c) for c in codes}), None)
            parts.append(f"{f['label']} = {name + ' (' + lit + ')' if name else lit}")
        return ", ".join(parts) or "As written"

    live_idx = [n for n, ex in enumerate(extractors) if ex]
    for inst in chosen:
        cells: list[dict | None] = [None] * len(variants)
        for n, r in zip(live_idx, results):
            keys = r.get(inst, {})
            cells[n] = {"keys": keys, "rows": sum(keys.values())}
        asked = _substitute(question, model, list(zip(common, original, inst))) if question else None
        published = _published_answer(asked, model, domain, list(inst))
        answers = [c["keys"] for c in cells if c]
        out["instances"].append({
            "id": "|".join(inst) or "as_written", "label": label(inst), "original": inst == original,
            "params": dict(zip(common, inst)), "question": asked, "cells": cells, "published": published,
            "differs": any(a != answers[0] for a in answers)
                       or bool(published and published["keys"] != answers[0]),
        })
    most = [max((n for inst in r.values() for n in inst.values()), default=0) for r in results]
    cells = ["(does not parse)"] * len(variants)
    for n, m in zip(live_idx, most):
        cells[n] = "one row per record" if m <= 1 else f"up to {m} rows per record (repeats)"
    out["rows"].append({"element": f"Rows per {base_ds['label'].lower()} record", "group": "behaviour",
                        "cells": cells, "published": "One row per record when used as Qualify",
                        "differs": len(set(cells)) > 1})
    differing = sum(1 for inst in instances if len({tuple(sorted(r.get(inst, {}).items())) for r in results}) > 1)
    out["notes"].append(f"Compared the variants for {len(instances)} combination(s) of "
                        f"{', '.join(model.field(*f.split('.', 1))['label'] for f in common) or 'inputs'} found in "
                        f"the data; they disagree on {differing}.")
    if not question:
        out["notes"].append("Add the business question to compare with the published model and to create tests.")
    return out
