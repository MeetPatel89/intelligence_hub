"""`search(..., explain=True)`: what each stage produced, read from the same search that ranks the hits."""
from collections import Counter
import importlib.util
import math

import pytest

from ihub_core import Collection, TextStatistics, VectorHit
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import (CORRECTED, FUSION_K, VECTOR_FLOOR, Corpus, Document, Fts5Index, Scope, collection_name,
                            lexical_scores, ranking, record, search)

DOCS = [
    Document("licenses", "Licenses", "Licenses a producer holds, by state and status.",
             ("Licenses licenses", "Licenses a producer holds, by state and status.", "Which licenses are active?")),
    Document("producers", "Producers", "Producers who hold licenses.",
             ("Producers producers", "Producers who hold licenses.", "")),
    Document("states", "US states", "Two-letter codes of the US states.",
             ("US states us_states", "Two-letter codes of the US states.", "")),
    Document("status", "License status", "What each license status code means.",
             ("License status license_status", "What each license status code means.", "")),
    Document("contracts", "Contracts", "Contracts between carriers and producers.",
             ("Contracts contracts", "Contracts between carriers and producers.", "")),
]
VECTORS = {"licenses": (1.0, 0.2, 0.0), "producers": (0.3, 1.0, 0.0), "states": (0.0, 0.1, 1.0),
           "status": (0.9, 0.0, 0.3), "contracts": (-0.2, 0.4, 0.1)}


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
            return sum(x * y for x, y in zip(left, right)) / (math.hypot(*left) * math.hypot(*right))
        hits = [VectorHit(r.id, cosine(vector, r.vector), {}) for r in self.collections[name][1].values()
                if ids is None or r.id in ids]
        return sorted(hits, key=lambda h: (-h.score, h.id))[:k]


def encode(text: str):
    for doc in DOCS:
        if text == doc.text:
            return VECTORS[doc.id]
    return (1.0, 0.1, 0.1)  # every question: near the licenses


def indexes():
    found = [None, Fts5Index()]
    if importlib.util.find_spec("numpy"):
        from ihub_retrieval import MemoryIndex
        found.append(MemoryIndex())
    return found


@pytest.fixture(params=indexes(), ids=lambda index: type(index).__name__)
def words(request):
    return request.param


def test_stages_say_how_every_hit_was_ranked(words):
    corpus = Corpus(DOCS)
    store, embedder = Store(), FakeEmbedder(encode)
    result = search(corpus, "active licenses by state", embedder=embedder, store=store, limit=3, words=words,
                    explain=True)
    plain = search(corpus, "active licenses by state", embedder=embedder, store=store, limit=3, words=words)
    assert plain.stages is None and result.hits == plain.hits
    stages = result.stages
    assert stages.query == "active licenses by state" and stages.scope == 5 and stages.limit == 3
    assert [(t.written, t.term, t.corrected, t.weight) for t in stages.terms] == [
        ("active", "activ", False, 1.0), ("licenses", "licens", False, 1.0), ("state", "state", False, 1.0)]
    for term in stages.terms:
        assert term.rarity == pytest.approx(ranking.rarity(term.holders, stages.documents))

    # The word ranking is the one the fusion read, best first, with each score's own counts.
    assert {m.id: m.score for m in stages.words} == pytest.approx(lexical_scores(corpus, stages.query, words))
    assert [m.score for m in stages.words] == sorted((m.score for m in stages.words), reverse=True)
    known = TextStatistics(stages.documents, stages.lengths, {t.term: t.holders for t in stages.terms})
    asked = {t.term: t.weight for t in stages.terms}
    for match in stages.words:
        again = ranking.score_counts(asked, {match.id: (match.lengths, match.counts)}, known)
        assert again[match.id] == pytest.approx(match.score)
    for match in stages.words:
        fields = [Counter(text.split()) for text in record(next(d for d in DOCS if d.id == match.id)).__dict__.values()][1:]
        assert match.lengths == tuple(sum(field.values()) for field in fields)
        assert match.counts == {term: counts for term in asked if any(counts := tuple(f[term] for f in fields))}
    licenses = next(m for m in stages.words if m.id == "licenses")
    assert licenses.counts == {"activ": (0, 0, 1), "licens": (2, 1, 1), "state": (0, 1, 0)}

    # The vector ranking holds every neighbour, those at or under the floor marked as left out.
    assert stages.collection == collection_name("default", embedder.model_id) and len(stages.probe) == 3
    assert stages.vectors[0].id == "licenses" and stages.embedded == 5 and stages.unembedded == 0
    assert all(near.kept == (near.score > VECTOR_FLOOR) for near in stages.vectors)
    assert not next(near for near in stages.vectors if near.id == "contracts").kept

    # The fusion: each share is weight / (FUSION_K + rank), the sum is the hit's score, and the hits lead.
    assert stages.rankings == ("words", "vectors") and stages.weights == (1, 1)
    places = [{m.id: n for n, m in enumerate(stages.words, 1)},
              {near.id: n for n, near in enumerate([v for v in stages.vectors if v.kept], 1)}]
    for fused in stages.fused:
        assert fused.ranks == tuple(place.get(fused.id) for place in places)
        assert fused.shares == tuple(0.0 if rank is None else 1 / (FUSION_K + rank) for rank in fused.ranks)
        assert fused.score == pytest.approx(sum(fused.shares))
    assert [(f.id, f.score) for f in stages.fused[:3]] == [(h.id, h.score) for h in result.hits]


def test_a_misspelt_word_is_told_with_the_word_searched_in_its_place():
    words = Fts5Index()
    stages = search(DOCS, "licnses", words=words, explain=True).stages
    assert [(t.written, t.term, t.corrected, t.weight) for t in stages.terms] == [
        ("licnses", "licens", True, CORRECTED)]
    assert search(DOCS, "licnses", words=words).corrections == (("licnses", "licens"),)
    assert stages.terms[0].rarity == pytest.approx(CORRECTED * ranking.rarity(stages.terms[0].holders, 5))
    assert stages.words and all("licens" in m.counts for m in stages.words)


def test_without_vectors_the_vector_ranking_is_empty():
    stages = search(DOCS, "producers", explain=True).stages
    assert stages.rankings == ("words", "vectors") and stages.vectors == () and stages.collection is None
    assert stages.probe is None and stages.vector_error is None and stages.embedded == 0
    assert [f.id for f in stages.fused] == [m.id for m in stages.words]
    assert all(f.ranks[1] is None and f.shares[1] == 0 for f in stages.fused)


def test_an_anchor_adds_a_ranking_by_likeness():
    store, embedder = Store(), FakeEmbedder(encode)
    stages = search(DOCS, "status", embedder=embedder, store=store, anchor="licenses", explain=True).stages
    assert stages.rankings == ("words", "vectors", "anchor") and stages.weights == (1, 1, .5)
    assert stages.anchor == "licenses" and stages.anchor_by == "vectors"
    assert "licenses" not in {near.id for near in stages.like}
    assert stages.like[0].id == "status"  # the text nearest the anchor's vector
    cosine = sum(a * b for a, b in zip(VECTORS["licenses"], VECTORS["status"])) / (
        math.hypot(*VECTORS["licenses"]) * math.hypot(*VECTORS["status"]))
    assert stages.like[0].score == pytest.approx(cosine)
    # Without vectors, the words of the anchor's label stand in.
    worded = search(DOCS, "status", anchor="licenses", explain=True).stages
    assert worded.anchor_by == "words" and all(near.kept for near in worded.like)


def test_a_failed_embedding_is_told_and_the_words_still_rank():
    class Down(FakeEmbedder):
        def embed(self, texts, *, purpose="document"):
            raise OSError("unreachable")

    stages = search(DOCS, "producers", embedder=Down(encode), store=Store(), explain=True).stages
    assert "OSError" in stages.vector_error and stages.vectors == ()
    assert stages.words[0].id == "producers"


def test_each_ranking_is_bounded_by_the_window():
    docs = [Document(f"d{n:03}", f"Card {n}", f"policy card {n}") for n in range(300)]
    store, embedder = Store(), FakeEmbedder(lambda text: (1.0, (hash(text) % 97) / 97))
    stages = search(Scope(Corpus(docs)), "policy card", embedder=embedder, store=store, limit=5, window=40,
                    explain=True).stages
    assert stages.window == 40 and len(stages.words) == 40 and len(stages.vectors) == 40
    assert len(stages.fused) <= 80
