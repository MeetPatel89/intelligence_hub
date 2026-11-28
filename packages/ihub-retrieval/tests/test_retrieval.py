from unittest.mock import Mock

import pytest

from ihub_core import UnavailableError, VectorHit, VectorRecord
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import Document, collection_name, reciprocal_rank_fusion, search, sync_index

DOCS = [Document("b", "Field", "policy records"), Document("a", "Policy", "policy policy")]


def test_lexical_weighting_and_fusion():
    result = search(DOCS, "policies policy")
    assert [h.id for h in result.hits] == ["a", "b"]
    assert result.mode == "lexical" and search(DOCS, "the").hits == ()
    scores = reciprocal_rank_fusion({"b": 1, "a": 1}, {"b": .9})
    assert scores["b"] > scores["a"]
    assert collection_name("scope", "v1") != collection_name("scope", "v2")


def test_sync_only_changed_and_deleted_documents():
    store = Mock()
    store.get.return_value = [VectorRecord("b", (1,), {"fingerprint": DOCS[0].fingerprint}), VectorRecord("old", (1,))]
    embedder = FakeEmbedder(lambda _: (1,))
    sync_index(DOCS, embedder=embedder, store=store, collection="c", dimensions=1)
    store.ensure_collection.assert_called_once_with("c", 1, "cosine", embedder.model_id)
    assert embedder.calls == [(("policy policy",), "document")]
    assert store.upsert.call_args.args[1][0].metadata["fingerprint"] == DOCS[1].fingerprint
    store.delete.assert_called_once_with("c", ["old"])


def test_hybrid_validates_current_snapshot_and_uses_query_purpose():
    store = Mock()
    store.get.return_value = []
    store.query.return_value = [VectorHit(d.id, 1, {"fingerprint": d.fingerprint}) for d in DOCS]
    embedder = FakeEmbedder(lambda _: (1,), max_batch_size=1)
    result = search(DOCS, "unrelated", embedder=embedder, store=store)
    assert result.mode == "hybrid" and [h.id for h in result.hits] == ["a", "b"]
    assert [purpose for _, purpose in embedder.calls] == ["query", "document", "document"]
    store.query.return_value = [VectorHit("b", 1, {"fingerprint": "another draft"})]
    assert search(DOCS, "policy", embedder=embedder, store=store).mode == "lexical"


def test_partial_failure_preserves_completed_batches_and_lexical_result():
    store = Mock()
    store.get.return_value = []

    def encode(text):
        if text == DOCS[1].text:
            raise UnavailableError("private detail")
        return (1,)

    result = search(DOCS, "policy", embedder=FakeEmbedder(encode, max_batch_size=1), store=store)
    assert store.upsert.call_count == 1
    assert result.mode == "lexical" and result.hits[0].id == "a" and result.warnings
    assert "private detail" not in repr(result)
    with pytest.raises(ValueError):
        search(DOCS * 2, "duplicate")
