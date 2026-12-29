"""Subclass VectorStoreConformance and provide a fresh pytest fixture named store."""

import pytest

from ihub_core import And, Eq, In, Not, Or, VectorRecord


class VectorStoreConformance:
    @pytest.mark.parametrize("metric, expected", [("cosine", 1), ("dot", 4), ("euclidean", 0)])
    def test_scoring_and_filters(self, store, metric, expected):
        store.ensure_collection("docs", 2, metric, "demo:v1")
        store.upsert("docs", [VectorRecord("b", (2, 0), {"scope": "yes"}), VectorRecord("c", (0, 1)),
                              VectorRecord("a", (2, 0), {"scope": "yes"})])
        where = And((In("scope", ("yes",)), Not(Or((Eq("hidden", True),)))))
        hits = store.query("docs", (2, 0), 10, where)
        assert [h.id for h in hits] == ["a", "b"]
        assert hits[0].score == pytest.approx(expected)
        assert store.query("docs", (2, 0), 1)[0].id == "a"
        assert store.query("docs", (2, 0), 0) == []

    def test_pinning_and_atomic_batch(self, store):
        store.ensure_collection("a", 1, "cosine", "demo:v1")
        store.ensure_collection("a", 1, "cosine", "demo:v1")
        for dims, metric, model in [(2, "cosine", "demo:v1"), (1, "dot", "demo:v1"), (1, "cosine", "demo:v2")]:
            with pytest.raises(ValueError):
                store.ensure_collection("a", dims, metric, model)
        for bad in [(1, 2), (0,), (float("nan"),)]:
            with pytest.raises(ValueError):
                store.upsert("a", [VectorRecord("ok", (1,)), VectorRecord("bad", bad)])
            assert store.count("a") == 0

    def test_get_replace_delete_and_isolation(self, store):
        for name in ("a", "b"):
            store.ensure_collection(name, 1, "dot", "demo:v1")
        meta = {"scope": "old"}
        store.upsert("a", [VectorRecord("x", (1,), meta), VectorRecord("y", (2,))])
        meta["scope"] = "changed"
        assert store.get("a", ["x"])[0].metadata == {"scope": "old"}
        store.upsert("a", [VectorRecord("x", (3,), {"scope": "new"})])
        assert [r.id for r in store.get("a", ["y", "missing", "x"])] == ["y", "x"]
        assert store.query("a", (1,), 1)[0].metadata == {"scope": "new"}
        assert store.count("b") == 0
        store.delete("a", ["x", "missing"])
        assert [r.id for r in store.get("a")] == ["y"]

    def test_ids_list_the_collection_without_vectors(self, store):
        store.ensure_collection("a", 1, "dot", "demo:v1")
        assert store.ids("a") == []
        store.upsert("a", [VectorRecord("y", (2,)), VectorRecord("x", (1,))])
        assert store.ids("a") == ["x", "y"]
        store.delete("a", ["x"])
        assert store.ids("a") == ["y"]
        with pytest.raises(KeyError):
            store.ids("missing")

    def test_has_and_a_query_among_named_records(self, store):
        store.ensure_collection("a", 1, "dot", "demo:v1")
        store.upsert("a", [VectorRecord(key, (value,), {"odd": value % 2 == 1}) for key, value in
                           (("p", 1), ("q", 2), ("r", 3), ("s", 4))])
        assert store.has("a", ["q", "missing", "s"]) == {"q", "s"} and store.has("a", []) == set()
        assert [h.id for h in store.query("a", (1,), 2, ids=["p", "r", "q", "missing"])] == ["r", "q"]
        assert [h.id for h in store.query("a", (1,), 9, Eq("odd", True), ids={"p", "q", "s"})] == ["p"]
        assert store.query("a", (1,), 9, ids=[]) == []
        store.delete("a", ["r"])
        assert [h.id for h in store.query("a", (1,), 9, ids=["r", "p"])] == ["p"]
        with pytest.raises(KeyError):
            store.has("missing", ["p"])
