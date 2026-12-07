import math

import pytest

from ihub_core import (Collection, InvalidRequestError, UnavailableError, VectorHit, VectorRecord)
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import (PENDING_WARNING, Document, collection_name, index_documents, missing, prune,
                            reciprocal_rank_fusion, search)

DOCS = [Document("b", "Field", "policy records"), Document("a", "Policy", "policy policy")]


class Store:
    """The smallest VectorStore: this package's tests run without ihub-vectorstore installed."""

    def __init__(self):
        self.collections, self.writes = {}, 0

    def ensure_collection(self, name, dimensions, metric, embedding_model):
        spec = Collection(name, dimensions, metric, embedding_model)
        assert self.collections.setdefault(name, (spec, {}))[0] == spec
        return spec

    def upsert(self, name, records):
        self.writes += 1
        self.collections[name][1].update({r.id: r for r in records})

    def delete(self, name, ids):
        for key in ids:
            self.collections[name][1].pop(key, None)

    def get(self, name, ids=None):
        records = self.collections[name][1]
        return [records[k] for k in (sorted(records) if ids is None else ids) if k in records]

    def ids(self, name):
        return sorted(self.collections[name][1])

    def count(self, name):
        return len(self.collections[name][1])

    def query(self, name, vector, k, where=None):
        def cosine(left, right):
            return sum(x * y for x, y in zip(left, right)) / (math.hypot(*left) * math.hypot(*right))
        hits = [VectorHit(r.id, cosine(vector, r.vector), {}) for r in self.collections[name][1].values()]
        return sorted(hits, key=lambda h: (-h.score, h.id))[:k]


def vectors(store, embedder, namespace="default"):
    return store.collections[collection_name(namespace, embedder.model_id)][1]


def test_lexical_weighting_and_fusion():
    result = search(DOCS, "policies policy")
    assert [h.id for h in result.hits] == ["a", "b"]
    assert result.mode == "lexical" and search(DOCS, "the").hits == ()
    scores = reciprocal_rank_fusion({"b": 1, "a": 1}, {"b": .9})
    assert scores["b"] > scores["a"]
    assert reciprocal_rank_fusion({"a": 1}, {"b": 1}, weights=[1, .5])["a"] > reciprocal_rank_fusion({"b": 1})["b"] / 2
    assert collection_name("scope", "v1") != collection_name("scope", "v2")


def test_vectors_are_keyed_by_text_so_equal_text_is_embedded_once():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    twins = [Document("published:x", "X", "same text"), Document("draft:x", "X", "same text")]
    result = index_documents(twins + DOCS, embedder=embedder, store=store, namespace="default")
    assert (result.documents, result.embedded, result.present) == (3, 3, 0)
    assert embedder.calls == [(("same text", "policy records", "policy policy"), "document")]
    assert set(vectors(store, embedder)) == {d.fingerprint for d in twins + DOCS}
    again = index_documents(DOCS, embedder=embedder, store=store, namespace="default")
    assert (again.embedded, again.present) == (0, 2) and len(embedder.calls) == 1


def test_a_changed_text_adds_a_vector_beside_the_old_one_until_pruned():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    published = Document("dataset:x", "X", "old description")
    draft = Document("dataset:x", "X", "new description")
    index_documents([published], embedder=embedder, store=store, namespace="default")
    index_documents([draft], embedder=embedder, store=store, namespace="default")
    assert set(vectors(store, embedder)) == {published.fingerprint, draft.fingerprint}
    assert prune({draft.fingerprint}, embedder=embedder, store=store, namespace="default") == 1
    assert set(vectors(store, embedder)) == {draft.fingerprint}
    assert prune(set(), embedder=FakeEmbedder(lambda _: (1,), model_id="unused"), store=store, namespace="default") == 0


def test_hybrid_scores_each_visible_document_by_its_text_and_reuses_the_query_vector():
    store = Store()
    embedder = FakeEmbedder(lambda text: (1, 0), max_batch_size=1)
    stranger = Document("other-draft:z", "Z", "policy text another draft wrote")
    index_documents([stranger], embedder=embedder, store=store, namespace="default")
    result = search(DOCS, "unrelated", embedder=embedder, store=store)
    assert result.mode == "hybrid" and [h.id for h in result.hits] == ["a", "b"]
    assert [purpose for _, purpose in embedder.calls] == ["document", "query", "document", "document"]
    assert all(h.vector_score == pytest.approx(1) for h in result.hits)  # Not the stranger's vector.
    calls = len(embedder.calls)
    assert search(DOCS, "unrelated", embedder=embedder, store=store).mode == "hybrid"
    assert len(embedder.calls) == calls  # The same question and texts: nothing to embed.


def test_a_bounded_search_leaves_bulk_indexing_to_the_indexer():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    index_documents(DOCS[:1], embedder=embedder, store=store, namespace="default")
    many = DOCS + [Document(f"d{i}", "Policy", f"policy {i}") for i in range(5)]
    result = search(many, "policy", embedder=embedder, store=store, inline=2)
    assert result.warnings == (PENDING_WARNING,) and result.mode == "hybrid"
    assert [len(texts) for texts, purpose in embedder.calls if purpose == "document"] == [1]
    assert {h.id for h in result.hits if h.vector_score} == {"b"}
    few = search(many[:3], "policy", embedder=embedder, store=store, inline=2)
    assert few.warnings == () and all(h.vector_score for h in few.hits)
    assert len(missing(many, embedder=embedder, store=store, namespace="default")) == 4


def test_an_anchor_ranks_documents_like_it():
    store = Store()
    encode = {"licenses card": (1, 0), "lines card": (.9, .1), "agency card": (0, 1), "people card": (.1, .9)}
    docs = [Document(text.split()[0], text.title(), text) for text in encode]
    embedder = FakeEmbedder(lambda text: encode.get(text, (.5, .5)))
    plain = {h.id: h.score for h in search(docs, "card", embedder=embedder, store=store, limit=4).hits}
    anchored = search(docs, "card", embedder=embedder, store=store, limit=4, anchor="licenses").hits
    assert anchored[0].id == "lines" and anchored[0].score > plain["lines"]
    assert next(h.score for h in anchored if h.id == "people") == pytest.approx(plain["people"])
    # Without vectors, words of the anchor's label stand in for its vector.
    labelled = [Document("licenses", "Licenses", "licenses card"), Document("agency", "Agency", "agency card"),
                Document("lines", "License lines", "license lines card")]
    assert search(labelled, "card", limit=3, anchor="licenses").hits[0].id == "lines"


def test_partial_failure_keeps_completed_batches_and_answers_with_words(caplog):
    store = Store()

    def encode(text):
        if text == DOCS[1].text:
            raise UnavailableError("private detail")
        return (1,)

    with caplog.at_level("WARNING", logger="ihub_retrieval"):
        result = search(DOCS, "policy", embedder=FakeEmbedder(encode, max_batch_size=1), store=store)
    assert store.writes == 1 and store.count(next(iter(store.collections))) == 1
    assert result.mode == "lexical" and result.hits[0].id == "a"
    # The caller learns the error type; the provider's message stays in the operational log.
    assert result.warnings == ("Embedding retrieval unavailable (UnavailableError); used lexical search.",)
    assert "private detail" not in repr(result)
    assert "Dense retrieval failed" in caplog.text
    with pytest.raises(ValueError):
        search(DOCS * 2, "duplicate")


def test_a_text_the_provider_refuses_is_skipped_without_blocking_the_rest():
    store = Store()
    docs = [Document(str(i), "D", f"text {i}") for i in range(6)]

    class Picky(FakeEmbedder):
        def embed(self, texts, *, purpose="document"):
            if "text 3" in texts:
                self.calls.append((tuple(texts), purpose))
                raise InvalidRequestError("too long")
            return super().embed(texts, purpose=purpose)

    embedder = Picky(lambda _: (1, 0))
    result = index_documents(docs, embedder=embedder, store=store, namespace="default")
    assert result.embedded == 5 and result.skipped == [docs[3].fingerprint]
    again = index_documents(docs, embedder=embedder, store=store, namespace="default", skip=set(result.skipped))
    assert again.embedded == 0 and again.skipped == []


def test_indexing_stops_between_batches_and_writes_what_it_has():
    store, embedder = Store(), FakeEmbedder(lambda _: (1,), max_batch_size=1)
    seen = []
    result = index_documents(DOCS + [Document("c", "C", "third")], embedder=embedder, store=store,
                             namespace="default", on_progress=seen.append, should_stop=lambda: len(seen) >= 2)
    assert result.embedded == 2 and store.writes == 1


def test_long_texts_are_cut_for_the_provider_but_keyed_by_their_full_text():
    store, embedder = Store(), FakeEmbedder(lambda _: (1,))
    long = Document("t", "T", "x" * 20000)
    index_documents([long], embedder=embedder, store=store, namespace="default")
    assert len(embedder.calls[0][0][0]) == 8000
    assert set(vectors(store, embedder)) == {long.fingerprint}
    assert isinstance(next(iter(vectors(store, embedder).values())), VectorRecord)


def test_batches_are_bounded_by_count_and_size():
    from ihub_retrieval import INDEX_BATCH_CHARS
    store, embedder = Store(), FakeEmbedder(lambda _: (1,), max_batch_size=4)
    docs = [Document(str(i), "D", f"text {i}") for i in range(10)]
    index_documents(docs, embedder=embedder, store=store, namespace="default")
    assert [len(texts) for texts, _ in embedder.calls] == [4, 4, 2]
    big = [Document(f"b{i}", "B", f"{i}" + "x" * 7999) for i in range(INDEX_BATCH_CHARS // 8000 + 1)]
    wide = FakeEmbedder(lambda _: (1,), model_id="wide", max_batch_size=2048)
    index_documents(big, embedder=wide, store=store, namespace="default")
    assert [len(texts) for texts, _ in wide.calls] == [INDEX_BATCH_CHARS // 8000, 1]
