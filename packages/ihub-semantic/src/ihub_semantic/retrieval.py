"""Catalog search documents, visibility scope and API presentation."""

import json

from sqlalchemy.exc import SQLAlchemyError

from ihub_retrieval import Document, search as search_documents, terms
from . import accounting, ai, cards, refs
from .db import source_schema
from .model import Model
from .models import TABULAR


def documents(model: Model, tables: list[dict] | None = None) -> list[dict]:
    """One search document per object, field and source table. Text is the object's agent card."""
    docs = []

    def add(ref, kind, text, domains, label):
        docs.append({"ref": ref, "kind": kind, "label": label, "domains": sorted(domains), "text": text})

    for kind, items in model.elements.items():
        for eid, body in sorted(items.items()):
            domains = {body["domain"]} if body.get("domain") else {eid} if kind == "domain" else set()
            label = body.get("label") or body.get("question") or eid
            add(refs.make(kind, eid), kind, cards.card(model, kind, body), domains, label)
            if kind in TABULAR:
                for f in body["fields"]:
                    add(refs.make(kind, eid, "fields", f["name"]), "field", cards.field_card(model, body, f),
                        domains, f"{body['label']} › {f['label']}")
    for table in source_schema() if tables is None else tables:
        domains = {ds["domain"] for ds in model.tables() if ds["source"].split(".")[-1] == table["name"]}
        text = json.dumps(table, ensure_ascii=False, sort_keys=True)
        add(f"technical:{table['name']}", "technical", text, domains, table["name"])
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
