"""Answer approved questions from published verified queries, bound to their release receipts."""
from __future__ import annotations

from dataclasses import dataclass, field

from ihub_retrieval import spelled, terms

from .. import config, tracing
from ..compiler import PlanError, bind_parameters, compile_metric, literal_sql
from ..retrieval import search
from ..semantic_query import MetricQuery
from ..sources import active_source
from .analysis import inspect_query, parsed, physical_tables
from .provenance import receipt, schema_signature

# A verified query is suggested when its wording shares at least MIN_SHARED content terms with the question
# and covers most of its own terms (MIN_COVERAGE) or most of both (MIN_OVERLAP), or when it is close in
# meaning (MIN_VECTOR, cosine similarity of the embeddings). At most MAX_SUGGESTIONS are offered.
MIN_SHARED = 2
MIN_COVERAGE = 0.6
MIN_OVERLAP = 0.75
MIN_VECTOR = 0.5
MAX_SUGGESTIONS = 3


def normalized(question):
    return " ".join(question.casefold().strip().rstrip("?").split())


def content_terms(text):
    """The words of a text that say what it is about: stems as the search index reads them, without the stop
    words a search leaves out (`ihub_retrieval.analysis`)."""
    return terms(text)


@dataclass
class Selection:
    query: dict | None = None
    clarification: str | None = None
    dimension: str | None = None
    dimensions: dict[str, str] = field(default_factory=dict)
    suggestions: list[dict] = field(default_factory=list)
    confirmed: bool = False


def wordings(q):
    return [q["question"], *q["questions"]]


def closeness(question: str, q: dict, vector: float) -> dict | None:
    """Why a verified query is close to a question, or None when it is not."""
    words = content_terms(question)
    asked = spelled(question)  # a shared term is shown as the question wrote it, not as its stem
    best = None
    for v in wordings(q):
        known = content_terms(v)
        shared = known & words
        if not known:
            continue
        coverage, overlap = len(shared) / len(known), len(shared) / len(known | words)
        if len(shared) >= MIN_SHARED and (coverage >= MIN_COVERAGE or overlap >= MIN_OVERLAP):
            candidate = {"wording": v, "shared": sorted(asked[term] for term in shared), "coverage": round(coverage, 3),
                         "overlap": round(overlap, 3),
                         "why": f"Shares {len(shared)} of its {len(known)} key terms"}
            if not best or (coverage, overlap) > (best["coverage"], best["overlap"]):
                best = candidate
    if best:
        return {**best, "vector": round(vector, 3)}
    if vector >= MIN_VECTOR:
        return {"wording": q["question"], "shared": [], "coverage": 0.0, "overlap": 0.0, "vector": round(vector, 3),
                "why": "Close in meaning"}
    return None


def select_recipe(question, model, domain, dimension=None, *, chosen: str | None = None, dense: bool = True,
                  drafts: bool = False) -> Selection:
    """The verified query for a question: an exact approved wording, or the one the person confirmed.
    Otherwise up to three close verified queries are offered as suggestions. `drafts` includes draft
    verified queries, for developers and reviewers testing a change set."""
    # Otherwise a draft has not been reviewed yet, so the question is planned from the catalog as usual.
    queries = [q for q in model.all("verified_query") if (not domain or q["domain"] == domain)
               and (drafts or q["status"] != "draft")]
    if not queries:
        return Selection()
    text = normalized(question)
    if chosen:
        exact = [q for q in queries if q["name"] == chosen]
        if not exact:
            return Selection(clarification="The selected verified query is not available in this catalog.")
    else:
        exact = [q for q in queries if text in {normalized(v) for v in wordings(q)}]
    base, separator, grouping = text.rpartition(" by ")
    if not exact and separator:
        grouped = [q for q in queries if base.rstrip("?") in {normalized(v) for v in wordings(q)}]
        if len(grouped) == 1:
            exact = grouped
            dimension = grouping
    if not exact:
        result = search(model, question, domain=domain, kinds=["verified_query"], limit=10, tables=[], dense=dense)
        ranked = result["hits"]
        by_ref = {"verified_query:" + q["name"]: q for q in queries}
        suggestions, candidates = [], []
        for hit in ranked:
            q = by_ref.get(hit["ref"])
            runnable = q and (q["status"] == "verified" or (drafts and q["status"] == "draft"))
            close = closeness(question, q, hit["vector_score"]) if runnable else None
            candidates.append({"ref": hit["ref"], "label": hit["label"], "score": hit["score"],
                               "lexical": hit["lexical_score"], "vector": hit["vector_score"],
                               "close": bool(close), "why": close["why"] if close else None})
            if close and len(suggestions) < MAX_SUGGESTIONS:
                suggestions.append({"name": q["name"], "ref": hit["ref"], "question": q["question"],
                                    "label": q.get("label") or "", "inputs": [p["name"] for p in q["parameters"]],
                                    **close})
        tracing.add_retrieval("verified queries", result, candidates,
                              reason=f"{len(suggestions)} close enough to suggest" if suggestions else "None close enough")
        return Selection(suggestions=suggestions)
    if len(exact) != 1:
        return Selection(clarification="Several query definitions match. Select a domain or clarify the reporting question.")
    q = exact[0]
    if q["status"] == "retired":
        return Selection(q, "This query definition has been retired from use.")
    if q["status"] == "evidence":
        return Selection(q, "This query is available as evidence only.")
    rows = None
    metric = (q.get("semantic_query") or {}).get("metrics", [None])[0] if q.get("semantic_query") else None
    if metric:
        m = model.get("metric", metric["metric"] if isinstance(metric, dict) else metric)
        rows = model.dataset(m["dataset"]) if m and m.get("dataset") else None
    dimensions = {f["name"]: f["label"] for f in (rows or {}).get("fields", []) if f["name"] in q.get("dimensions", [])}
    if dimension:
        matches = [fid for fid, label in dimensions.items() if dimension.casefold() in (fid.casefold(), label.casefold())]
        if len(matches) != 1:
            return Selection(q, "This grouping is outside the approved reporting grain. Clarify the desired attribution.")
        dimension = matches[0]
    return Selection(q, dimension=dimension, dimensions=dimensions, confirmed=bool(chosen))


def grouped_query(q, dimension: str) -> MetricQuery:
    return MetricQuery.model_validate({**q["semantic_query"], "dimensions": [{"field": dimension}],
                                      "limit": config.ANSWER_MAX_ROWS})


SUGGEST = "Did you mean one of these approved questions? Choose one to run it, or answer from the catalog instead."


NOT_PUBLISHED = "This question requires an approved published implementation within its reviewed scope."
NOT_APPROVED = "This definition or its dependencies need validation and approval in Knowledge Studio."
UNAPPROVED = "Unapproved draft: this verified query has no release approval for its current definition."


def gate(q: dict, model, *, drafts: bool = False):
    """Whether a verified query may run: (release, None) with its receipt, (None, None) for an unapproved
    draft run, or (None, reason) when it may not run. Drafts run only for developers and reviewers testing
    a change set, and an unchanged query keeps the approval of the published version the draft builds on."""
    from ..store import published_version
    if q["status"] in ("evidence", "retired"):
        return None, f"This query is kept as {q['status']} and cannot be run."
    in_draft = model.version is None
    if in_draft and not drafts:
        return None, NOT_PUBLISHED
    release = receipt(model, q, published_version() if in_draft else None)
    if release:
        return release, None
    return (None, None) if in_draft else (None, NOT_APPROVED)


def answer(question, model, domain, parameters, overrides, dimension=None, *, chosen=None, dense=True, drafts=False):
    drafts = drafts and model.version is None
    with tracing.span("Match verified queries") as step:
        selection = select_recipe(question, model, domain, dimension, chosen=chosen, dense=dense, drafts=drafts)
        step.update(outcome="chosen" if chosen else "exact" if selection.query else
                    "suggestions" if selection.suggestions else "clarify" if selection.clarification else "none")
    if selection.clarification:
        return {"question": question, "error": selection.clarification}
    if selection.suggestions:
        # The error key keeps callers that only know answers and errors from treating this as an answer.
        return {"question": question, "error": SUGGEST, "suggestions": selection.suggestions,
                "routing": {"decision": "suggestions", "chosen": None,
                            "reason": f"{len(selection.suggestions)} approved question(s) are close to this one."}}
    if not selection.query:
        return None
    q = selection.query
    dimension = selection.dimension
    ref = "verified_query:" + q["name"]

    def blocked(reason, **detail):
        return {"question": question, "error": reason, "element": ref, **detail}
    if overrides:
        return blocked(NOT_PUBLISHED)
    release, reason = gate(q, model, drafts=drafts)
    if reason:
        return blocked(reason)
    declared = {p["name"]: p for p in q["parameters"]}
    if set(parameters) != set(declared):
        inputs = []
        for name, p in declared.items():
            ds, _, fname = (p.get("field") or "").partition(".")
            f = model.field(ds, fname) if p.get("field") else None
            inputs.append({"name": name, "label": f["label"] if f else name,
                           "type": "integer" if p["datatype"] in ("Integer", "Decimal", "Float") else "text"})
        return blocked("Supply the approved inputs for this question.", inputs=inputs)
    for name, value in parameters.items():
        expected = int if declared[name]["datatype"] == "Integer" else str
        if type(value) is not expected:
            return blocked(f"Parameter {name} has the wrong type")
    source = active_source()
    reviewed = literal_sql(q)
    meta = source.metadata({t.name for t in physical_tables(parsed(reviewed, q["dialect"]))})
    if release and schema_signature(meta) != release["schema_hash"]:
        return blocked("The source schema has changed. Revalidate this recipe in Knowledge Studio.")
    evidence = inspect_query(reviewed, q["dialect"], source, meta)
    if evidence.errors or evidence.restrictions:
        return blocked("Source authorization or query coverage changed. Revalidate this recipe.")
    if dimension:
        try:
            compiled = compile_metric(grouped_query(q, dimension), model)
        except PlanError as e:
            return blocked(str(e))
        with tracing.span("Run SQL", dialect=compiled["dialect"]) as step:
            result = source.query(compiled["sql"], compiled["params"], dialect=compiled["dialect"], trace=True)
            step.update(rows=len(result["rows"]))
    else:
        sql, args = bind_parameters(q["sql"], q["dialect"], parameters)
        with tracing.span("Run SQL", dialect=q["dialect"]) as step:
            result = source.query(sql, tuple(args), dialect=q["dialect"], trace=True, preserve_native=True)
            step.update(rows=len(result["rows"]))
    use = (f"Use the approved query from catalog v{release['version']}" if release else
           "Run the draft verified query as written; it has no release approval yet")
    steps = [{"kind": "recipe", "element": ref, "text": use}, *(compiled["steps"] if dimension else [])]
    grain = "Rows of the approved query"
    if (q.get("semantic_query") or {}).get("type") == "metric":
        grain = "One reporting count" if not dimension else f"One row per {selection.dimensions[dimension]}"
    routing = {"decision": "verified_query", "chosen": ref,
               "reason": "You chose this verified query." if selection.confirmed else
               "The question matches an approved wording of this verified query."}
    approved = release is not None
    return {**result, "question": question, "plan": {"query": q["name"]}, "routing": routing, "approved": approved,
            "planner": "published_recipe" if approved else "draft_recipe",
            "grain": grain, "row_count": len(result["rows"]), "overrides": [],
            "compatible_dimensions": selection.dimensions, "dimension": dimension, "model_version": model.version,
            "notes": [q["scope"], *([] if approved else [UNAPPROVED])],
            "columns": [{"key": col, "label": col} for col in result["columns"]], "steps": steps}
