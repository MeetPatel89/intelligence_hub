"""`retrieval.search(..., explain=True)`: each stage told with the catalog's refs, and what became of each card."""
import dataclasses
import math

import pytest

from ihub_core import Collection, VectorHit
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import FUSION_K, Fts5Index

from ihub_semantic import ai, evaluate_search, indexing, retrieval, store


class Store:
    """A vector store in a dict: this package's tests run without ihub-vectorstore installed."""

    def __init__(self):
        self.collections = {}

    def ensure_collection(self, name, dimensions, metric, embedding_model):
        return self.collections.setdefault(name, (Collection(name, dimensions, metric, embedding_model), {}))[0]

    def upsert(self, name, records):
        self.collections[name][1].update({r.id: r for r in records})

    def get(self, name, ids=None):
        records = self.collections[name][1]
        return [records[k] for k in (sorted(records) if ids is None else ids) if k in records]

    def has(self, name, ids):
        return {key for key in ids if key in self.collections[name][1]}

    def count(self, name):
        return len(self.collections[name][1])

    def query(self, name, vector, k, where=None, ids=None):
        def cosine(left, right):
            return sum(x * y for x, y in zip(left, right)) / (math.hypot(*left) * math.hypot(*right) or 1)
        hits = [VectorHit(r.id, cosine(vector, r.vector), {}) for r in self.collections[name][1].values()
                if ids is None or r.id in ids]
        return sorted(hits, key=lambda h: (-h.score, h.id))[:k]


def encode(text: str):
    lowered = text.lower()
    return (1.0 + lowered.count("license"), 1.0 + lowered.count("producer"), 1.0 + lowered.count("state"))


@pytest.fixture
def licensing():
    model, tables = evaluate_search.catalogs()["licensing"]
    words = Fts5Index()
    indexing.write_words([doc for corpus in retrieval.corpora(model, tables) for doc in corpus.documents()], words)
    with ai.use(dataclasses.replace(ai.current(), words=words, embedder=None, store=None, index=None)):
        yield model


def test_stages_are_told_by_ref_and_end_in_the_hits(licensing):
    question = "which states license a producer"
    plain = retrieval.search(licensing, question, tables=[], dense=False, limit=5)
    told = retrieval.search(licensing, question, tables=[], dense=False, limit=5, explain=True)
    assert "stages" not in plain and told["hits"] == plain["hits"]
    stages = told["stages"]
    assert [t["written"] for t in stages["terms"]] == ["states", "license", "producer"]
    assert stages["wanted"] == 5 and stages["rankings"] == ["words", "vectors"] and stages["fusion_k"] == FUSION_K
    hits = [f for f in stages["fused"] if f["outcome"] == "hit"]
    assert [f["ref"] for f in hits] == [h["ref"] for h in told["hits"]]
    assert [round(f["score"], 6) for f in hits] == [h["score"] for h in told["hits"]]
    by_ref = {m["ref"]: m for m in stages["words"]}
    for hit in told["hits"]:
        assert retrieval._rounded(by_ref[hit["ref"]]["score"]) == hit["lexical_score"]
    first = stages["words"][0]
    assert first["rank"] == 1 and first["part"] == 1 and first["kind"] and first["label"]
    assert set(first["counts"]) <= {t["term"] for t in stages["terms"]} and len(first["lengths"]) == 3
    assert all(f["ranks"]["vectors"] is None for f in stages["fused"])
    assert {f["outcome"] for f in stages["fused"]} <= {"hit", "below"}


def test_parts_of_a_wide_table_are_answered_once(licensing):
    wide = {"name": "policy_ledger", "foreign_keys": [],
            "columns": [{"name": f"policy_amount_{n:03}", "type": "DECIMAL(18,2)", "nullable": True, "pk": False}
                        for n in range(900)]}
    stages = retrieval.search(licensing, "policy amount", tables=[wide], dense=False, limit=3,
                              explain=True)["stages"]
    parts = [f for f in stages["fused"] if f["ref"] == "technical:policy_ledger"]
    assert len(parts) > 1 and [f["outcome"] for f in parts][:1] == ["hit"]
    assert {f["outcome"] for f in parts[1:]} <= {"part", "below"} and "part" in {f["outcome"] for f in parts}
    assert sorted(f["part"] for f in parts) == list(range(1, len(parts) + 1))


def test_vectors_and_an_anchor_are_told(licensing):
    store.init()  # the usage of the embedding calls is recorded in this test's catalog
    with ai.use(dataclasses.replace(ai.current(), embedder=FakeEmbedder(encode), store=Store())):
        told = retrieval.search(licensing, "license status codes", tables=[], limit=4, anchor="dataset:licenses",
                                explain=True)
    stages = told["stages"]
    assert told["mode"] == "hybrid" and stages["rankings"] == ["words", "vectors", "anchor"]
    assert stages["anchor"] == "dataset:licenses" and stages["anchor_by"] == "vectors"
    assert stages["collection"] and len(stages["probe"]) == 3 and stages["embedded"] > 0
    assert all(v["kept"] == (v["cosine"] > stages["vector_floor"]) for v in stages["vectors"])
    assert "dataset:licenses" not in {h["ref"] for h in told["hits"]}
    outcomes = {f["ref"]: f["outcome"] for f in stages["fused"] if f["part"] == 1}
    assert outcomes.get("dataset:licenses") in ("anchor", "below", None)
    for fused in stages["fused"]:
        assert fused["score"] == pytest.approx(sum(fused["shares"].values()))
        for name, rank in fused["ranks"].items():
            weight = stages["weights"][stages["rankings"].index(name)]
            assert fused["shares"][name] == (0.0 if rank is None else weight / (FUSION_K + rank))


def test_a_question_of_stop_words_has_no_stages(licensing):
    assert retrieval.search(licensing, "which of the", tables=[], dense=False, explain=True) == {
        "hits": [], "mode": "lexical", "warnings": [], "stages": None}
