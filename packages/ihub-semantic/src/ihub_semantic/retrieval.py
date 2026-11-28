"""Catalog search documents, visibility scope and API presentation."""

import json

from sqlalchemy.exc import SQLAlchemyError

from ihub_retrieval import Document, search as search_documents, terms
from . import accounting, ai, refs
from .db import source_schema
from .model import Model


def documents(model: Model, tables: list[dict] | None = None) -> list[dict]:
    docs = []
    vocab_domains: dict[str, set[str]] = {}
    for ds in model.datasets():
        for f in ds["fields"]:
            if f.get("values"):
                vocab_domains.setdefault(f["values"], set()).add(ds["domain"])

    def add(ref, kind, body, domains, label=None):
        text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        docs.append({"ref": ref, "kind": kind, "label": label or body.get("label") or body.get("question")
                     or body.get("id", ref), "domains": sorted(domains), "text": text})

    for kind, items in model.elements.items():
        for eid, body in sorted(items.items()):
            domains = {body["domain"]} if body.get("domain") else {eid} if kind == "domain" else set()
            if kind == "vocabulary":
                domains = vocab_domains.get(eid, set())
            indexed = body
            if kind == "reference_query" and (definition := body.get("definition")):
                indexed = {k: body[k] for k in ("id", "question", "domain")}
                indexed.update({k: definition.get(k) for k in ("questions", "scope", "dependencies", "mode", "tags")})
            add(refs.make(kind, eid), kind, indexed, domains)
            if kind == "dataset":
                for sub, name in (("fields", "field"), ("relationships", "relationship")):
                    for child in body[sub]:
                        add(refs.make(kind, eid, sub, child["id"]), name,
                            {"dataset": body["label"], **child}, domains, f"{body['label']} › {child['label']}")
    for table in source_schema() if tables is None else tables:
        domains = {ds["domain"] for ds in model.datasets() if ds["source"].get("table") == table["name"]}
        add(f"technical:{table['name']}", "technical", table, domains, table["name"])
    return docs


def search(model: Model, query: str, *, domain: str | None = None, kinds: list[str] | None = None,
           limit: int = 8, tables: list[dict] | None = None, published_recipes: bool = False) -> dict:
    if not terms(query):
        return {"hits": [], "mode": "lexical", "warnings": []}
    warnings = []
    try:
        tables = source_schema() if tables is None else tables
    except (ValueError, SQLAlchemyError):
        tables = []
        warnings.append("Source discovery is unavailable. Search covers local catalog definitions.")
    visible = {d["ref"]: d for d in documents(model, tables)
               if (not domain or not d["domains"] or domain in d["domains"]) and (not kinds or d["kind"] in kinds)}
    services = ai.current()
    scope = json.dumps([services.embedding_namespace, domain, sorted(set(kinds or []))])
    if published_recipes:
        # A prepared collection belongs to this immutable set of query documents.
        # A concurrent draft or another publication can build its own collection.
        scope += ":recipes:" + refs.digest([(ref, d["text"]) for ref, d in sorted(visible.items())])
    with accounting.run("retrieval", domain=domain):
        result = search_documents([Document(ref, d["label"], d["text"]) for ref, d in visible.items()],
                                  query, namespace=scope, limit=max(1, min(limit, 30)),
                                  embedder=services.embedder, store=services.store)
    hits = []
    for hit in result.hits:
        doc = visible[hit.id]
        hits.append({k: doc[k] for k in ("ref", "kind", "label", "domains")} | {
            "summary": doc["text"][:1200], "score": round(hit.score, 6),
            "lexical_score": round(hit.lexical_score, 4), "vector_score": round(hit.vector_score, 4)})
    return {"hits": hits, "mode": result.mode, "warnings": warnings + list(result.warnings)}
