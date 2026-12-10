"""Catalog search documents, visibility scope and API presentation.

Every search document is an object's card (`cards.py`). Which documents a search may see (domain, kinds,
draft or published) is decided here, on the document list. The vector index behind it is content-addressed
(`ihub_retrieval`): one collection per embedding endpoint and model serves every domain, draft and published
version, and a card's vector is found by the SHA-256 of its text.
"""

from collections import OrderedDict
import hashlib
import json
import marshal
from threading import Lock

from sqlalchemy.exc import SQLAlchemyError

from ihub_retrieval import PENDING_WARNING, Document, search as search_documents, terms
from . import accounting, ai, cards, refs, tracing
from .db import source_schema
from .sources import SourceNotReady, SourceTimeout
from .model import Model

# A search embeds at most this many missing cards itself while an indexer runs (`indexing.Indexer`).
INLINE_LIMIT = 16



class _Kept:
    """A few recently built values by key, most recently used last."""

    def __init__(self, size: int):
        self.size, self.items, self.lock = size, OrderedDict(), Lock()

    def get(self, key, build):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        built = build()
        with self.lock:
            self.items[key] = built
            self.items.move_to_end(key)
            while len(self.items) > self.size:
                self.items.popitem(last=False)
        return built


# What a search reads is built once and kept in three parts, each under a key that is cheap to compute:
# the cards of a model's own elements, the cards of the source tables, and the two as one list for a model.
# The table cards are the larger part and belong to no model, so every draft shares them.
_model_documents = _Kept(4)
_table_documents = _Kept(2)
_documents = _Kept(4)


def _hashed(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


def model_key(model: Model) -> str:
    """Names the model's content. Models are mutated in place and a draft can carry the published version number,
    so neither identity nor version is a safe key; the content is serialized in its binary form, the cheapest
    reading of it, on every search."""
    try:
        return _hashed(marshal.dumps(model.elements, 2))  # version 2 writes no object references: equal content, equal bytes
    except ValueError:  # a value JSON would not have produced
        return _hashed(json.dumps(model.elements, sort_keys=True, ensure_ascii=False, default=str).encode())


def tables_key(tables: list[dict]) -> str:
    """Names the source tables. The saved snapshot names its own revision (`schema_store.Tables.tag`), so nothing
    is read from the tables themselves; a list from elsewhere (a test, a command) is named by its content."""
    tag = getattr(tables, "tag", None)
    if tag is not None:
        return f"snapshot:{tag}"
    if not tables:
        return "none"
    return _hashed(json.dumps(tables, sort_keys=True, ensure_ascii=False, default=str).encode())


def documents(model: Model, tables: list[dict] | None = None) -> list[dict]:
    """One search document per object, field and source table. Text is the object's agent card.

    The list is shared between callers with the same model content and tables: treat it as read-only."""
    tables = source_schema() if tables is None else tables
    key, schema = model_key(model), tables_key(tables)

    def build():
        own = _model_documents.get(key, lambda: _model_cards(model))
        technical = _table_documents.get(schema, lambda: _table_cards(tables))
        if not technical:
            return own
        # A table belongs to the domains of the datasets that read it, which is the model's to say.
        bound: dict[str, set[str]] = {}
        for ds in model.datasets():
            bound.setdefault(ds["source"].split(".")[-1], set()).add(ds["domain"])
        return own + [{**doc, "domains": sorted(bound[doc["label"]])} if doc["label"] in bound else doc
                      for doc in technical]

    return _documents.get((key, schema), build)


def _document(ref, kind, text, domains, label) -> dict:
    return {"ref": ref, "kind": kind, "label": label, "domains": sorted(domains), "text": text}


def _model_cards(model: Model) -> list[dict]:
    docs = []
    for kind, items in model.elements.items():
        for eid, body in sorted(items.items()):
            domains = {body["domain"]} if body.get("domain") else {eid} if kind == "domain" else set()
            label = body.get("label") or body.get("question") or eid
            docs.append(_document(refs.make(kind, eid), kind, cards.card(model, kind, body), domains, label))
            if kind == "dataset":
                for f in body["fields"]:
                    docs.append(_document(refs.make(kind, eid, "fields", f["name"]), "field",
                                          cards.field_card(model, body, f), domains, f"{body['label']} › {f['label']}"))
    return docs


def _table_cards(tables: list[dict]) -> list[dict]:
    return [_document(f"technical:{table['name']}", "technical", cards.table_card(table), (), table["name"])
            for table in tables]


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
