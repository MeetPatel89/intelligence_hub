"""Catalog search documents, visibility scope and API presentation.

Every search document is an object's card (`cards.py`). Which documents a search may see (domain, kinds,
draft or published) is decided here, on the document list. The vector index behind it is content-addressed
(`ihub_retrieval`): one collection per embedding endpoint and model serves every domain, draft and published
version, and a card's vector is found by the SHA-256 of its text.
"""

from collections import OrderedDict
import hashlib
import json
from threading import Lock

from sqlalchemy.exc import SQLAlchemyError

from ihub_retrieval import PENDING_WARNING, Document, search as search_documents, terms
from . import accounting, ai, cards, refs, tracing
from .db import source_schema
from .sources import SourceNotReady, SourceTimeout
from .model import Model

# A search embeds at most this many missing cards itself while an indexer runs (`indexing.Indexer`).
INLINE_LIMIT = 16

# Built document lists of recent models, keyed by a digest of their content. Models are mutated in place and a
# draft can carry the published version number, so neither identity nor version is a safe key.
_DOCUMENTS_KEPT = 4
_documents: OrderedDict[str, list[dict]] = OrderedDict()
_documents_lock = Lock()


def _digest(model: Model, tables: list[dict]) -> str:
    content = json.dumps([model.elements, tables], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(content.encode()).hexdigest()


def documents(model: Model, tables: list[dict] | None = None) -> list[dict]:
    """One search document per object, field and source table. Text is the object's agent card.

    The list is shared between callers with the same model content and tables: treat it as read-only."""
    tables = source_schema() if tables is None else tables
    key = _digest(model, tables)
    with _documents_lock:
        if key in _documents:
            _documents.move_to_end(key)
            return _documents[key]
    built = _build(model, tables)
    with _documents_lock:
        _documents[key] = built
        while len(_documents) > _DOCUMENTS_KEPT:
            _documents.popitem(last=False)
    return built


def _build(model: Model, tables: list[dict]) -> list[dict]:
    docs = []

    def add(ref, kind, text, domains, label):
        docs.append({"ref": ref, "kind": kind, "label": label, "domains": sorted(domains), "text": text})

    for kind, items in model.elements.items():
        for eid, body in sorted(items.items()):
            domains = {body["domain"]} if body.get("domain") else {eid} if kind == "domain" else set()
            label = body.get("label") or body.get("question") or eid
            add(refs.make(kind, eid), kind, cards.card(model, kind, body), domains, label)
            if kind == "dataset":
                for f in body["fields"]:
                    add(refs.make(kind, eid, "fields", f["name"]), "field", cards.field_card(model, body, f),
                        domains, f"{body['label']} › {f['label']}")
    for table in tables:
        domains = {ds["domain"] for ds in model.datasets() if ds["source"].split(".")[-1] == table["name"]}
        add(f"technical:{table['name']}", "technical", cards.table_card(table), domains, table["name"])
    return docs


def search(model: Model, query: str, *, domain: str | None = None, kinds: list[str] | None = None,
           limit: int = 8, cap: int = 30, tables: list[dict] | None = None, dense: bool = True,
           anchor: str | None = None) -> dict:
    """Rank catalog documents for a query. `cap` bounds `limit`; `dense=False` searches by words only.

    `anchor` is the ref of a document the person is working on: documents like it rank higher too, and it is
    not returned itself. The domain's documents, records with no domain, and the anchor are visible."""
    if not terms(query):
        return {"hits": [], "mode": "lexical", "warnings": []}
    warnings = []
    services = ai.current()
    index = services.index
    try:
        if tables is None:
            tables = index.tables() if index is not None else source_schema()
    except SourceNotReady:
        tables = []
        warnings.append("The source schema is still being read. Search covers local catalog definitions until it is.")
    except (ValueError, SQLAlchemyError, SourceTimeout):
        tables = []
        warnings.append("Source discovery is unavailable. Search covers local catalog definitions.")
    visible = {d["ref"]: d for d in documents(model, tables)
               if (not domain or not d["domains"] or domain in d["domains"]) and (not kinds or d["kind"] in kinds)}
    if anchor and anchor not in visible:
        anchor = None
    # With an indexer running, a search embeds only a small gap itself (a just-edited draft) and leaves bulk
    # indexing to the indexer, so no request waits for it.
    inline = INLINE_LIMIT if index is not None else None
    with accounting.run("retrieval", domain=domain), tracing.span("Search", kind="retrieval", documents=len(visible)) as step:
        result = search_documents([Document(ref, d["label"], d["text"]) for ref, d in visible.items()],
                                  query, namespace=services.embedding_namespace, limit=max(1, min(limit, cap)) + bool(anchor),
                                  embedder=services.embedder if dense else None, store=services.store, anchor=anchor,
                                  inline=inline)
        step.update(mode=result.mode, hits=len(result.hits))
        tracing.attach(query=query, warnings=warnings + list(result.warnings), hits=[
            {"ref": hit.id, "label": visible[hit.id]["label"], "score": round(hit.score, 6),
             "lexical": round(hit.lexical_score, 4), "vector": round(hit.vector_score, 4)}
            for hit in result.hits if hit.id != anchor])
    if index is not None and PENDING_WARNING in result.warnings:
        index.nudge()
    hits = []
    for hit in result.hits:
        if hit.id == anchor:
            continue
        doc = visible[hit.id]
        hits.append({k: doc[k] for k in ("ref", "kind", "label", "domains")} | {
            "summary": doc["text"][:1200], "score": round(hit.score, 6),
            "lexical_score": round(hit.lexical_score, 4), "vector_score": round(hit.vector_score, 4)})
    return {"hits": hits[:max(1, min(limit, cap))], "mode": result.mode, "warnings": warnings + list(result.warnings)}
