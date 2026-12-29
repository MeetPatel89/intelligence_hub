"""Catalog search documents, visibility scope and API presentation.

Every search document is an object's card (`cards.py`). A source table too wide for one card has several, each
a document of its own, and a search answers with the table once, by its best part. A value mapping too long for
one card is told the same way. Which documents a search may see (domain, kinds,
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

from ihub_retrieval import (FUSION_K, PENDING_WARNING, VECTOR_FLOOR, Corpus, Document, Scope, SearchResult,
                            search as search_documents, terms)
from . import accounting, ai, cards, refs, tracing
from .db import source_schema
from .storage import fulltext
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


# Views kept with a model's cards: one per schema, domain and kinds searched.
_VIEWS_KEPT = 16


class _Cards:
    """The documents of one part, indexed for search when first searched. A model's cards also keep the views
    searched of them, so those go when the model's cards do."""

    def __init__(self, docs: list[dict]):
        self.docs = docs
        self.parts = sum(1 for d in docs if "id" in d)  # cards after the first of an object told in parts
        self._corpus: Corpus | None = None
        self._views: OrderedDict[tuple, _View] = OrderedDict()
        self._lock = Lock()

    def view(self, key: tuple, build) -> "_View":
        with self._lock:
            if key in self._views:
                self._views.move_to_end(key)
                return self._views[key]
        built = build()
        with self._lock:
            # Views of an earlier snapshot revision would keep its table cards alive.
            for other in [k for k in self._views if k[0] not in (key[0], "none")]:
                del self._views[other]
            self._views[key] = built
            while len(self._views) > _VIEWS_KEPT:
                self._views.popitem(last=False)
        return built

    @property
    def corpus(self) -> Corpus:
        with self._lock:
            if self._corpus is None:
                self._corpus = Corpus(Document(d.get("id", d["ref"]), d["label"], d["text"],
                                               cards.search_parts(d["text"], d["names"])) for d in self.docs)
            return self._corpus


class _View:
    """What a search of one model, domain and kinds may see, and what it answers about a hit."""

    def __init__(self, model: Model, own: _Cards, technical: _Cards, domain: str | None, kinds: list[str] | None):
        self.own, self.technical = own, technical
        # A table belongs to the domains of the datasets that read it, which is the model's to say.
        self.bound: dict[str, set[str]] = {}
        if technical.docs:
            for ds in model.datasets():
                self.bound.setdefault(ds["source"].split(".")[-1], set()).add(ds["domain"])
        parts, self.parts = [], 0
        if own.docs:
            marks = None
            if domain or kinds:
                marks = bytes((not domain or not d["domains"] or domain in d["domains"])
                              and (not kinds or d["kind"] in kinds) for d in own.docs)
            parts.append((own.corpus, marks))
            self.parts = own.parts if not kinds or "value_mapping" in kinds else 0
        if technical.docs and (not kinds or "technical" in kinds):
            marks = None
            hidden = {name for name, domains in self.bound.items() if domain not in domains} if domain else set()
            if hidden:  # every table but those bound only in other domains
                marks = bytes(doc["label"] not in hidden for doc in technical.docs)
            parts.append((technical.corpus, marks))
            self.parts += technical.parts
        self.scope = Scope(*parts)

    def document(self, ref: str) -> dict:
        """The document of a hit by its ID, a table's with the domains this model binds it in."""
        number = self.own.corpus.number(ref) if self.own.docs else None
        if number is not None:
            return self.own.docs[number]
        doc = self.technical.docs[self.technical.corpus.number(ref)]
        return {**doc, "domains": sorted(self.bound[doc["label"]])} if doc["label"] in self.bound else doc


# What a search reads is built once and kept in parts, each under a key that is cheap to compute: the cards of a
# model's own elements (with what each domain and kinds may see of them), the cards of the source tables, and
# the two as one list for a model. The table cards are the larger part and belong to no model, so every draft
# shares them.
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
        view = _view(model, tables, key, schema, None, None)
        if not view.technical.docs:
            return view.own.docs
        return view.own.docs + [view.document(doc.get("id", doc["ref"])) for doc in view.technical.docs]

    return _documents.get((key, schema), build)


def corpora(model: Model, tables: list[dict]) -> list[Corpus]:
    """The indexed documents of a model and of the source tables: what `documents` lists, with each text's
    fingerprint already computed. Shared: read-only."""
    view = _view(model, tables, model_key(model), tables_key(tables), None, None)
    return [cards.corpus for cards in (view.own, view.technical) if cards.docs]


def _view(model: Model, tables: list[dict], key: str, schema: str, domain: str | None,
          kinds: list[str] | None) -> _View:
    own = _model_documents.get(key, lambda: _Cards(_model_cards(model)))

    def build():
        technical = _table_documents.get(schema, lambda: _Cards(_table_cards(tables)))
        return _View(model, own, technical, domain, kinds)

    return own.view((schema, domain, tuple(sorted(set(kinds))) if kinds else None), build)


def _document(ref, kind, text, domains, label, names) -> dict:
    """`names` is what the object is called, for word search (`cards.search_parts`): its label and its name."""
    return {"ref": ref, "kind": kind, "label": label, "domains": sorted(domains), "text": text, "names": names}


def _model_cards(model: Model) -> list[dict]:
    """A document per element and per field. A value mapping too long for one card has several, as a wide table
    has: they share its ref, and those after the first carry an `id` of their own."""
    docs = []
    used_by: dict[str, list[tuple[str, str]]] = {}
    for ds in model.datasets():
        for f in ds["fields"]:
            if f.get("value_mapping"):
                used_by.setdefault(f["value_mapping"], []).append((ds["name"], f["name"]))
    for kind, items in model.elements.items():
        for eid, body in sorted(items.items()):
            domains = {body["domain"]} if body.get("domain") else {eid} if kind == "domain" else set()
            label = body.get("label") or body.get("question") or eid
            if kind == "value_mapping":
                for part, text in enumerate(cards.mapping_cards(model, body, used_by.get(eid, [])), 1):
                    doc = _document(refs.make(kind, eid), kind, text, domains, label, [label, eid])
                    if part > 1:
                        doc["id"] = f"{doc['ref']}\x00{part}"
                    docs.append(doc)
                continue
            docs.append(_document(refs.make(kind, eid), kind, cards.card(model, kind, body), domains, label,
                                  [label, eid, *body.get("questions", ())]))
            if kind == "dataset":
                for f in body["fields"]:
                    docs.append(_document(refs.make(kind, eid, "fields", f["name"]), "field",
                                          cards.field_card(model, body, f), domains, f"{body['label']} › {f['label']}",
                                          [f["label"], f["name"]]))
    return docs


def _table_cards(tables: list[dict]) -> list[dict]:
    """A document per card of each table. The parts of a wide table share its ref; those after the first carry
    an `id` of their own (a table name holds no NUL), since a corpus needs one per document."""
    docs = []
    for table in tables:
        for part, text in enumerate(cards.table_cards(table), 1):
            doc = _document(f"technical:{table['name']}", "technical", text, (), table["name"], [table["name"]])
            if part > 1:
                doc["id"] = f"{doc['ref']}\x00{part}"
            docs.append(doc)
    return docs


def _rounded(score: float) -> float:
    """A word score to four significant digits. A word most cards hold scores millionths, and is still a match."""
    return float(f"{score:.4g}")


def search(model: Model, query: str, *, domain: str | None = None, kinds: list[str] | None = None,
           limit: int = 8, cap: int = 30, tables: list[dict] | None = None, dense: bool = True,
           anchor: str | None = None, explain: bool = False) -> dict:
    """Rank catalog documents for a query. `cap` bounds `limit`; `dense=False` searches by words only.

    `anchor` is the ref of a document the person is working on: documents like it rank higher too, and it is
    not returned itself. The domain's documents, records with no domain, and the anchor are visible.

    `explain` adds `stages`: what each stage of this search produced (`explained`). It is not traced: a run
    records the hits."""
    if not terms(query):
        return {"hits": [], "mode": "lexical", "warnings": []} | ({"stages": None} if explain else {})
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
    view = _view(model, tables, model_key(model), tables_key(tables), domain, kinds)
    scope = view.scope
    if anchor and scope.find(anchor) is None:
        anchor = None
    # With an indexer running, a search embeds only a small gap itself (a just-edited draft) and leaves bulk
    # indexing to the indexer, so no request waits for it.
    inline = INLINE_LIMIT if index is not None else None
    wanted = max(1, min(limit, cap))
    with accounting.run("retrieval", domain=domain), tracing.span("Search", kind="retrieval", documents=scope.size) as step:
        # Parts of one table may each match: more is asked for, and a table is answered once, by its best part.
        result = search_documents(scope, query, namespace=services.embedding_namespace,
                                  limit=wanted + bool(anchor) + min(wanted, view.parts),
                                  embedder=services.embedder if dense else None, store=services.store, anchor=anchor,
                                  inline=inline, words=fulltext.current(), explain=explain)
        found, seen = [], {anchor}
        for hit in result.hits:
            doc = view.document(hit.id)
            if doc["ref"] not in seen:
                seen.add(doc["ref"])
                found.append((hit, doc))
        found = found[:wanted]
        step.update(mode=result.mode, hits=len(result.hits))
        if result.corrections:  # a misspelt word, and the word of the index that was searched in its place
            tracing.attach(corrections=[{"asked": asked, "searched": term} for asked, term in result.corrections])
        tracing.attach(query=query, warnings=warnings + list(result.warnings), hits=[
            {"ref": hit.id, "label": doc["label"], "score": round(hit.score, 6),
             "lexical": _rounded(hit.lexical_score), "vector": round(hit.vector_score, 4)} for hit, doc in found])
    if index is not None and (PENDING_WARNING in result.warnings or result.unindexed):
        index.nudge()  # texts without a vector, or that the word index lacked
    hits = [{k: doc[k] for k in ("ref", "kind", "label", "domains")} | {
        "summary": doc["text"][:1200], "score": round(hit.score, 6),
        "lexical_score": _rounded(hit.lexical_score), "vector_score": round(hit.vector_score, 4)}
        for hit, doc in found]
    answer = {"hits": hits, "mode": result.mode, "warnings": warnings + list(result.warnings)}
    if explain:
        answer["stages"] = explained(result, view, anchor, wanted)
    return answer


def explained(result: SearchResult, view: _View, anchor: str | None, wanted: int) -> dict:
    """A search's stages (`ihub_retrieval.Stages`) with each document told as the catalog knows it: its ref,
    kind, label and, for a table or value mapping told in several cards, which `part`. Scores are as computed.

    `fused` also says what became of each document: a `hit`; `part`, another card of an object already
    answered by a better one; `anchor`, the object being worked on, which is never returned; `cut`, past the
    hits asked for once parts were merged; `below`, past what was asked of the fusion."""
    stages = result.stages

    def card(doc_id: str, rank: int) -> dict:
        doc = view.document(doc_id)
        part = int(doc_id.rpartition("\x00")[2]) if "\x00" in doc_id else 1
        return {"rank": rank, "ref": doc["ref"], "kind": doc["kind"], "label": doc["label"], "part": part}

    outcome, seen, kept = {}, {anchor}, 0
    for hit in result.hits:  # as `search` reads the hits
        ref = view.document(hit.id)["ref"]
        if ref == anchor:
            outcome[hit.id] = "anchor"
        elif ref in seen:
            outcome[hit.id] = "part"
        else:
            seen.add(ref)
            kept += 1
            outcome[hit.id] = "hit" if kept <= wanted else "cut"
    names = stages.rankings
    return {
        "query": stages.query, "scope": stages.scope, "window": stages.window, "asked": stages.limit,
        "wanted": wanted, "terms": [vars(term) for term in stages.terms], "documents": stages.documents,
        "lengths": list(stages.lengths), "unindexed": stages.unindexed, "written": stages.written,
        "words": [card(m.id, n) | {"score": m.score, "lengths": list(m.lengths), "counts": dict(m.counts)}
                  for n, m in enumerate(stages.words, 1)],
        "vector_floor": VECTOR_FLOOR, "collection": stages.collection, "probe": stages.probe,
        "embedded": stages.embedded, "unembedded": stages.unembedded, "vector_error": stages.vector_error,
        "vectors": [card(v.id, n) | {"cosine": v.score, "kept": v.kept} for n, v in enumerate(stages.vectors, 1)],
        "anchor": stages.anchor, "anchor_by": stages.anchor_by,
        "like": [card(v.id, n) | {"score": v.score, "kept": v.kept} for n, v in enumerate(stages.like, 1)],
        "rankings": list(names), "weights": list(stages.weights), "fusion_k": FUSION_K,
        "fused": [card(f.id, n) | {"score": f.score, "ranks": dict(zip(names, f.ranks)),
                                   "shares": dict(zip(names, f.shares)), "outcome": outcome.get(f.id, "below")}
                  for n, f in enumerate(stages.fused, 1)],
    }
