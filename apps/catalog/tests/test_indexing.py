"""The vector index is built ahead of searches and follows catalog changes; no request waits for it."""
import dataclasses
import time

import pytest

from ihub_core import UnavailableError
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import collection_name
from ihub_semantic import ai, db, indexing, retrieval, seed, store
from ihub_vectorstore import InMemoryVectorStore

TABLES = [{"name": "AGENCY_CONTRACTS", "columns": [{"name": "CONTRACT_ID", "type": "INTEGER", "pk": True}],
           "foreign_keys": []}]


def services(encode=lambda text: (1, 0) if "status" in text.lower() else (0, 1)):
    return ai.Services(embedder=FakeEmbedder(encode), store=InMemoryVectorStore())


def stored(s):
    return set(s.store.ids(collection_name(s.embedding_namespace, s.embedder.model_id)))


def documents_embedded(s):
    return sum(len(texts) for texts, purpose in s.embedder.client.calls if purpose == "document")


def wait(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("Timed out")
        time.sleep(0.02)


def draft_status_description(text="Draft wording for license status"):
    cs = store.create_change_set("Reword status", "j.doe")["id"]
    body = store.published_model().value_mapping("license_status")
    store.add_proposal(cs, "value_mapping", "license_status", after={**body, "description": text}, author="j.doe")
    return cs


def test_changes_are_reported_after_they_commit():
    events = []
    remove = db.on_change(events.append)
    try:
        cs = draft_status_description()
        assert {"change_set": cs} in events
        events.clear()
        with pytest.raises(RuntimeError), db.catalog_transaction():
            store.create_change_set("Rolled back", "j.doe")
            db.changed(change_set="never")
            raise RuntimeError
        assert events == []
        for p in store.list_proposals(cs):
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
        version = store.publish_change_set(cs, "r.kim")
        assert events[-1] == {"published": version}
        seed.reset()
        assert {"reset": True} in events
    finally:
        remove()


def test_sync_indexes_published_drafts_and_tables_once_then_prunes_after_publish():
    s = services()
    cs = draft_status_description()
    with ai.use(s):
        first = indexing.sync(TABLES)
        assert first["embedded"] == first["documents"] == first["indexed"] and first["pruned"] == 0
        published = {d["text"] for d in retrieval.documents(store.published_model(), TABLES)}
        draft = {d["text"] for d in retrieval.documents(store.draft_model(cs)[0], [])}
        assert first["documents"] == len(published | draft)
        assert indexing.sync(TABLES)["embedded"] == 0
        status = indexing.status(TABLES)
        assert status["indexed"] == status["documents"] and status["unused"] == 0
        for p in store.list_proposals(cs):
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
        store.publish_change_set(cs, "r.kim")
        after = indexing.sync(TABLES)
        assert after["embedded"] == 0  # The published text was embedded while it was a draft.
        now = {d["text"] for d in retrieval.documents(store.published_model(), TABLES)}
        assert after["pruned"] == len(published - now) > 0  # The old published wording.


def test_the_indexer_builds_at_start_and_follows_edits_and_publishes():
    s = services()
    indexer = indexing.Indexer(s, debounce_s=0.01, tables=lambda: TABLES)
    s = dataclasses.replace(s, index=indexer)
    indexer.start()
    try:
        wait(lambda: indexer.status()["state"] == "ready")
        ready = indexer.status()
        assert ready["documents"] == ready["indexed"] > 0 and ready["pending"] == 0 and ready["last_synced"]
        cs = draft_status_description()
        draft = {d["text"] for d in retrieval.documents(store.draft_model(cs)[0], [])}
        from ihub_retrieval import fingerprint
        wait(lambda: {fingerprint(t) for t in draft} <= stored(s))
        before = documents_embedded(s)
        with ai.use(s):
            result = retrieval.search(store.draft_model(cs)[0], "status", domain="producer_licensing")
        assert result["mode"] == "hybrid" and not result["warnings"]
        assert documents_embedded(s) == before  # The search found every card indexed.
        with ai.use(s):
            hits = retrieval.search(store.published_model(), "agency contracts", kinds=["technical"])["hits"]
        assert [h["ref"] for h in hits] == ["technical:AGENCY_CONTRACTS"]
        for p in store.list_proposals(cs):
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
        store.publish_change_set(cs, "r.kim")
        wait(lambda: len(stored(s)) == indexer.status()["documents"])  # The old wording was pruned.
        assert documents_embedded(s) == before
    finally:
        indexer.stop()
    assert not indexer._thread.is_alive()


def test_the_indexer_rebuilds_vectors_removed_by_another_process():
    s = services()
    indexer = indexing.Indexer(s, debounce_s=0.01, tables=lambda: [])
    s = dataclasses.replace(s, index=indexer)
    indexer.start()
    try:
        wait(lambda: indexer.status()["state"] == "ready")
        count = len(stored(s))
        name = collection_name(s.embedding_namespace, s.embedder.model_id)
        s.store.delete(name, sorted(stored(s)))  # As `catalog index reset` does to the files.
        with ai.use(s):
            result = retrieval.search(store.published_model(), "license status", domain="producer_licensing")
        assert result["warnings"] == [retrieval.PENDING_WARNING]  # Words only, and the indexer is nudged.
        wait(lambda: len(stored(s)) == count)
    finally:
        indexer.stop()


def test_with_an_indexer_a_search_never_embeds_the_corpus_itself():
    class Idle:
        nudged = 0

        def tables(self):
            return TABLES

        def nudge(self, **_):
            Idle.nudged += 1

    s = dataclasses.replace(services(), index=Idle())
    with ai.use(s):
        result = retrieval.search(store.published_model(), "license status", domain="producer_licensing")
    assert result["hits"] and result["warnings"] == [retrieval.PENDING_WARNING]
    assert documents_embedded(s) == 0 and Idle.nudged == 1
    with ai.use(s):  # The source tables come from the indexer's snapshot, not from a new discovery.
        hits = retrieval.search(store.published_model(), "agency contracts", kinds=["technical"])["hits"]
    assert [h["ref"] for h in hits] == ["technical:AGENCY_CONTRACTS"]


def test_a_failing_provider_is_reported_and_retried_without_reaching_requests():
    healthy = {"up": False}

    def encode(text):
        if not healthy["up"]:
            raise UnavailableError("private provider detail")
        return (1, 0)

    s = services(encode)
    indexer = indexing.Indexer(s, debounce_s=0.01, retry_s=0.05, tables=lambda: [])
    indexer.start()
    try:
        wait(lambda: indexer.status()["state"] == "error")
        assert "private provider detail" not in indexer.status()["error"]
        assert "UnavailableError" in indexer.status()["error"]
        healthy["up"] = True
        wait(lambda: indexer.status()["state"] == "ready")
        assert indexer.status()["error"] is None and indexer.status()["pending"] == 0
    finally:
        indexer.stop()


def test_index_commands_need_an_embedding_model():
    with pytest.raises(ValueError, match="IHUB_EMBEDDING_MODEL"):
        indexing.sync([])
