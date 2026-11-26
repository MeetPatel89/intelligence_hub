"""Derived catalog retrieval: lexical ranking offline, optionally combined with embeddings.

The index is a cache in the catalog database. Contents are checked against the requested model
(including drafts) on every search, so published edits and deletions cannot leave stale hits.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter

import httpx

from . import llm, refs
from .db import catalog_conn, source_schema
from .model import Model

STOP = {"a", "an", "and", "the", "for", "of", "to", "in", "is", "with", "me", "this", "that"}


def _terms(text: str) -> list[str]:
    return [t.rstrip("s") if len(t) > 4 else t
            for t in re.findall(r"[^\W_]+", text.lower()) if t not in STOP]


def documents(model: Model) -> list[dict]:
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
            add(refs.make(kind, eid), kind, body, domains)
            if kind == "dataset":
                for sub, name in (("fields", "field"), ("relationships", "relationship")):
                    for child in body[sub]:
                        add(refs.make(kind, eid, sub, child["id"]), name,
                            {"dataset": body["label"], **child}, domains, f"{body['label']} › {child['label']}")
    for table in source_schema():
        domains = {ds["domain"] for ds in model.datasets() if ds["source"].get("table") == table["name"]}
        add(f"technical:{table['name']}", "technical", table, domains, table["name"])
    return docs


def _vector(value) -> list[float]:
    if not isinstance(value, list) or not value:
        raise ValueError("Embedding must be a nonempty vector")
    vector = [float(x) for x in value]
    if not all(math.isfinite(x) for x in vector) or not any(vector):
        raise ValueError("Embedding must contain finite, nonzero values")
    return vector


def _semantic_scores(docs: list[dict], query: str) -> dict[str, float]:
    namespace = llm.embedding_namespace()
    with catalog_conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS retrieval_embeddings (namespace TEXT, ref TEXT, digest TEXT, "
                  "vector TEXT, PRIMARY KEY(namespace, ref))")
        cache = {r["ref"]: r for r in c.execute("SELECT * FROM retrieval_embeddings WHERE namespace = ?",
                                               (namespace,))}
    vectors, missing = {}, []
    for doc in docs:
        cached = cache.get(doc["ref"])
        if cached and cached["digest"] == refs.digest(doc["text"]):
            vectors[doc["ref"]] = _vector(json.loads(cached["vector"]))
        else:
            missing.append(doc)
    for start in range(0, len(missing), 64):
        batch = missing[start:start + 64]
        embedded = llm.embed([d["text"] for d in batch])
        if len(embedded) != len(batch):
            raise ValueError("Embedding response does not match the requested documents")
        with catalog_conn() as c:
            for doc, raw in zip(batch, embedded):
                vector = _vector(raw)
                vectors[doc["ref"]] = vector
                c.execute("INSERT OR REPLACE INTO retrieval_embeddings VALUES (?,?,?,?)",
                          (namespace, doc["ref"], refs.digest(doc["text"]), json.dumps(vector)))
    query_vector = _vector(llm.embed([query])[0])
    norm = math.sqrt(sum(x * x for x in query_vector))
    scores = {}
    for ref, vector in vectors.items():
        if len(vector) != len(query_vector):
            with catalog_conn() as c:
                c.execute("DELETE FROM retrieval_embeddings WHERE namespace = ?", (namespace,))
            raise ValueError("Embedding dimensions changed; cache cleared for the next search")
        scores[ref] = sum(a * b for a, b in zip(vector, query_vector)) / (
            norm * math.sqrt(sum(x * x for x in vector)))
    return scores


def search(model: Model, query: str, *, domain: str | None = None, kinds: list[str] | None = None,
           limit: int = 8) -> dict:
    terms = set(_terms(query))
    if not terms:
        return {"hits": [], "mode": "lexical", "warnings": []}
    docs = [d for d in documents(model) if (not domain or not d["domains"] or domain in d["domains"])
            and (not kinds or d["kind"] in kinds)]
    if not docs:
        return {"hits": [], "mode": "lexical", "warnings": []}
    counts = {d["ref"]: Counter(_terms(d["text"])) for d in docs}
    lexical = {}
    for doc in docs:
        freq = counts[doc["ref"]]
        score = 0.0
        for term in terms:
            if term in freq:
                containing = sum(term in f for f in counts.values())
                score += (1 + math.log(freq[term])) * math.log(1 + len(docs) / containing)
                if term in _terms(doc["label"]):
                    score += 2
        if score:
            lexical[doc["ref"]] = score
    semantic, warnings = {}, []
    if llm.embeddings_configured():
        try:
            semantic = _semantic_scores(docs, query)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, OverflowError):
            warnings.append("Embedding retrieval unavailable; used lexical search.")
    ranks = {}
    for scores in (lexical, {k: v for k, v in semantic.items() if v > 0.15}):
        for rank, (ref, _) in enumerate(sorted(scores.items(), key=lambda x: (-x[1], x[0])), 1):
            ranks[ref] = ranks.get(ref, 0) + 1 / (60 + rank)
    by_ref = {d["ref"]: d for d in docs}
    hits = []
    for ref, score in sorted(ranks.items(), key=lambda x: (-x[1], x[0]))[:max(1, min(limit, 30))]:
        doc = by_ref[ref]
        hits.append({k: doc[k] for k in ("ref", "kind", "label", "domains")} | {
            "summary": doc["text"][:1200], "score": round(score, 6),
            "lexical_score": round(lexical.get(ref, 0), 4), "vector_score": round(semantic.get(ref, 0), 4)})
    return {"hits": hits, "mode": "hybrid" if semantic else "lexical", "warnings": warnings}
