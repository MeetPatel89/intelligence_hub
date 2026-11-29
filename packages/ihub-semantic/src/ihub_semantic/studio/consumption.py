"""Publish-time receipts bind exact approved questions to the executable dependency closure."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .. import refs
from .provenance import receipt, schema_signature
from ..retrieval import search
from ..sources import active_source
from .analysis import inspect_query, parsed, physical_tables
from .compiler import compile_query


def normalized(question):
    return " ".join(question.casefold().strip().rstrip("?").split())


@dataclass
class Selection:
    query: dict | None = None
    clarification: str | None = None
    dimension: str | None = None
    dimensions: dict[str, str] = field(default_factory=dict)


def select_recipe(question, model, domain, dimension=None) -> Selection:
    queries = [q for q in model.all("reference_query") if q.get("definition") and (not domain or q["domain"] == domain)]
    if not queries:
        return Selection()
    text = normalized(question)
    exact = [q for q in queries if text in {normalized(v) for v in q["definition"]["questions"]}]
    base, separator, grouping = text.rpartition(" by ")
    if not exact and separator:
        grouped = [q for q in queries if base.rstrip("?") in {normalized(v) for v in q["definition"]["questions"]}]
        if len(grouped) == 1:
            exact = grouped
            dimension = grouping
    ranked = search(model, question, domain=domain, kinds=["reference_query"], limit=10, tables=[], published_recipes=True)["hits"]
    if not exact:
        visible = {h["ref"] for h in ranked}
        words = set(re.findall(r"\w+", text)) - {"how", "many", "there", "are", "the", "a", "of", "what", "is", "show"}
        for q in queries:
            if "reference_query:" + q["id"] not in visible:
                continue
            for v in q["definition"]["questions"]:
                known = set(re.findall(r"\w+", normalized(v))) - {"how", "many", "there", "are", "the", "a", "of", "what", "is", "show"}
                if len(known) >= 2 and known <= words:
                    return Selection(clarification="This variation is outside the approved reporting question. Clarify the requested scope.")
        return Selection()
    if len(exact) != 1:
        return Selection(clarification="Several query definitions match. Select a domain or clarify the reporting question.")
    q = exact[0]
    definition = q["definition"]
    if q.get("status") == "retired":
        return Selection(q, "This query definition has been retired from use.")
    if definition["mode"] == "evidence_only":
        return Selection(q, "This query is available as evidence only.")
    impl = definition["implementation"] or {}
    metric = refs.body_of(model, impl["metric"])["contract"] if impl.get("kind") == "metric" else {}
    dimensions = {fid: model.field(metric["dataset"], fid)["label"] for fid in metric.get("compatible_dimensions", [])}
    if dimension:
        matches = [fid for fid, label in dimensions.items() if dimension.casefold() in (fid.casefold(), label.casefold())]
        if len(matches) != 1:
            return Selection(q, "This grouping is outside the approved reporting grain. Clarify the desired attribution.")
        dimension = matches[0]
    return Selection(q, dimension=dimension, dimensions=dimensions)


def answer(question, model, domain, parameters, overrides, dimension=None):
    selection = select_recipe(question, model, domain, dimension)
    if selection.clarification:
        return {"question": question, "error": selection.clarification}
    if not selection.query:
        return None
    q = selection.query
    dimension = selection.dimension
    definition = q["definition"]
    ref = "reference_query:" + q["id"]
    def blocked(reason, **detail):
        return {"question": question, "error": reason, "element": ref, **detail}
    if model.version is None or overrides or definition["mode"] == "evidence_only":
        return blocked("This question requires an approved published implementation within its reviewed scope.")
    release = receipt(model, q)
    if not release:
        return blocked("This definition or its dependencies need validation and approval in Knowledge Studio.")
    if set(parameters) != set(definition.get("inputs", {}).values()):
        inputs = []
        for r, name in definition["inputs"].items():
            pred = refs.body_of(model, r)["contract"]
            inputs.append({"name": name, "label": model.field(pred["field"]["dataset"], pred["field"]["field"])["label"], "type": "text" if pred["members"][0]["string"] else "integer"})
        return blocked("Supply the approved inputs for this question.", inputs=inputs)
    source = active_source()
    meta = source.metadata({t.name for t in physical_tables(parsed(q["sql"], q["dialect"]))})
    if schema_signature(meta) != release["schema_hash"]:
        return blocked("The source schema has changed. Revalidate this recipe in Knowledge Studio.")
    evidence = inspect_query(q["sql"], q["dialect"], source, meta)
    if evidence.errors or evidence.restrictions:
        return blocked("Source authorization or query coverage changed. Revalidate this recipe.")
    sql, args = compile_query(model, q, parameters, dimension=dimension)
    result = source.query(sql, args, dialect=q["dialect"], trace=True, preserve_native=True)
    impl = definition["implementation"] or {}
    grain = "Rows of the approved query"
    if impl.get("kind") == "metric":
        metric = refs.body_of(model, impl["metric"])["contract"]
        grain = "Rows with a non-null counted field" if metric["kind"] == "count_non_null" else "Metric-specific reporting tuple"
    return {**result, "question": question, "plan": {"query": q["id"]}, "planner": "published_recipe",
            "grain": grain, "row_count": len(result["rows"]), "overrides": [],
            "compatible_dimensions": selection.dimensions, "dimension": dimension, "model_version": model.version, "notes": [definition["scope"]],
            "columns": [{"key": col, "label": col} for col in result["columns"]],
            "steps": [{"kind": "recipe", "element": ref, "text": f"Use the approved query from catalog v{release['version']}"}]}
