"""The word index and the vector index are built ahead of searches and follow catalog changes; no request
waits for them."""
import contextlib
import dataclasses
import threading
import time

import pytest

from ihub_core import UnavailableError
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import collection_name
from ihub_semantic import ai, db, indexing, retrieval, seed, store
from ihub_semantic.storage import fulltext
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


def test_an_unreachable_source_is_not_retried_by_every_search(monkeypatch):
    from sqlalchemy.exc import OperationalError
    attempts = []

    def unreachable():
        attempts.append(1)
        raise OperationalError("SELECT 1", {}, Exception("Login timeout expired"))

    s = services()
    indexer = indexing.Indexer(s, tables=unreachable)  # Not started: only the search path is exercised.
    s = dataclasses.replace(s, index=indexer)
    with ai.use(s):
        for _ in range(3):
            result = retrieval.search(store.published_model(), "license status", domain="producer_licensing")
            assert "Source discovery is unavailable. Search covers local catalog definitions." in result["warnings"]
    assert len(attempts) == 1
    monkeypatch.setattr(indexing, "DISCOVERY_RETRY_S", 0)
    indexer._discover = lambda: TABLES
    assert indexer.tables() == TABLES


def test_the_indexer_reads_the_saved_schema_each_time_and_keeps_no_copy():
    schema = [TABLES]
    indexer = indexing.Indexer(services(), tables=lambda: schema[0])  # Not started.
    assert indexer.tables() == TABLES
    schema[0] = []
    assert indexer.tables() == []


def test_a_schema_still_being_read_is_not_remembered_as_a_failure():
    from ihub_semantic.sources import SourceNotReady
    answers = [SourceNotReady({"state": "reading", "done": 0, "total": 10}), TABLES]

    def reading_then_ready():
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found
    indexer = indexing.Indexer(services(), tables=reading_then_ready)
    with pytest.raises(SourceNotReady):
        indexer.tables()
    assert indexer.tables() == TABLES


def test_the_source_tables_are_indexed_soon_after_their_first_read():
    from ihub_semantic.sources import SourceNotReady
    ready = threading.Event()

    def tables():
        if not ready.is_set():
            raise SourceNotReady({"state": "reading", "done": 0, "total": 1})
        return TABLES
    s = services()
    with ai.use(s):
        expected = indexing.status(TABLES)["documents"]
    indexer = indexing.Indexer(s, debounce_s=0.01, retry_s=0.05, tables=tables)
    indexer.start()
    try:
        wait(lambda: indexer.status()["state"] == "ready")
        assert indexer.status()["documents"] == expected - 1  # catalog definitions only
        ready.set()
        wait(lambda: indexer.status()["documents"] == expected)  # long before refresh_s (600 s)
    finally:
        indexer.stop()


def test_search_covers_the_catalog_while_the_source_schema_is_read(monkeypatch):
    from ihub_semantic import db
    from ihub_semantic.sources import SourceNotReady

    def reading(wait_s=2.0):
        raise SourceNotReady({"state": "reading", "done": 50, "total": 10_000})
    monkeypatch.setattr(retrieval, "source_schema", reading)
    monkeypatch.setattr(db, "source_schema", reading)
    with ai.use(dataclasses.replace(services(), index=None)):
        result = retrieval.search(store.published_model(), "license status", domain="producer_licensing")
    assert result["hits"]
    assert "The source schema is still being read. Search covers local catalog definitions until it is." in \
        result["warnings"]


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


def word_keys(model, tables):
    return {key for corpus in retrieval.corpora(model, tables) for key in corpus.word_keys}


def test_without_an_embedding_model_the_words_are_indexed():
    index = fulltext.current()
    assert index.count() == 0
    first = indexing.sync(TABLES)
    keys = word_keys(store.published_model(), TABLES)
    assert first == {"words": {"documents": len(keys), "written": len(keys), "pruned": 0}, "stopped": False}
    assert set(index.ids()) == keys
    assert indexing.sync(TABLES)["words"]["written"] == 0
    assert indexing.status(TABLES) == {"words": {"documents": len(keys), "indexed": len(keys), "stored": len(keys),
                                                 "unused": 0}}
    # Fewer source tables: the words of the table that went are pruned.
    after = indexing.sync([])
    assert after["words"]["pruned"] == len(keys - word_keys(store.published_model(), [])) > 0
    assert set(index.ids()) == word_keys(store.published_model(), [])


def test_the_indexer_keeps_the_word_index_without_an_embedding_model():
    s = ai.Services()
    indexer = indexing.Indexer(s, debounce_s=0.01, tables=lambda: TABLES)
    s = dataclasses.replace(s, index=indexer)
    index = fulltext.current()
    indexer.start()
    try:
        wait(lambda: indexer.status()["state"] == "ready")
        wait(lambda: indexer.status()["words"]["memory"]["served_from"] == "memory")
        ready = indexer.status()
        keys = word_keys(store.published_model(), TABLES)
        # The server answers word searches from its copy of the index, which holds what the store holds.
        memory = ready["words"].pop("memory")
        assert memory["state"] == "serving" and memory["texts"] == len(keys) and memory["megabytes"] <= memory["limit_mb"]
        assert ready["words"] == {"documents": len(keys), "indexed": len(keys)} and set(index.ids()) == keys
        assert ready["documents"] == ready["indexed"] == 0  # no vectors without an embedding model
        cs = draft_status_description("Dormant wording for license status")
        draft = word_keys(store.draft_model(cs)[0], [])
        wait(lambda: draft <= set(index.ids()))
        with ai.use(s):
            found = retrieval.search(store.draft_model(cs)[0], "dormant wording", domain="producer_licensing")
        assert found["hits"][0]["ref"] == "value_mapping:license_status" and not found["warnings"]
        for p in store.list_proposals(cs):
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
        store.publish_change_set(cs, "r.kim")
        now = word_keys(store.published_model(), TABLES)
        wait(lambda: set(index.ids()) == now)  # the old wording was pruned
        # Another process empties the index: a search still finds its cards, and the indexer writes them again.
        index.clear()
        with ai.use(s):
            again = retrieval.search(store.published_model(), "dormant wording", domain="producer_licensing")
        assert again["hits"][0]["ref"] == "value_mapping:license_status"
        wait(lambda: set(index.ids()) == now)
    finally:
        indexer.stop()


# ---------------------------------------------------------------- the server and the command line

def fake_services_for(monkeypatch, target, s):
    @contextlib.contextmanager
    def open_services(*_, **__):
        with ai.use(s):
            yield s

    monkeypatch.setattr(target, open_services)


def test_the_server_indexes_while_it_runs_and_reports_progress(monkeypatch):
    from fastapi.testclient import TestClient
    from catalog_api.app import app

    assert TestClient(app).get("/api/status").json()["index"] == {"state": "off"}
    s = services()
    fake_services_for(monkeypatch, "catalog_api.app.open_services", s)
    with TestClient(app) as client:
        wait(lambda: client.get("/api/status").json()["index"]["state"] == "ready")
        index = client.get("/api/status").json()["index"]
        assert index["documents"] == index["indexed"] > 0 and index["pending"] == 0 and index["error"] is None
        assert index["words"]["documents"] == index["words"]["indexed"] > 0
    # Shutting the server down stops the indexer.
    assert not any(t.name == "catalog-indexer" and t.is_alive() for t in threading.enumerate())


def test_index_commands_check_rebuild_and_reset(monkeypatch, capsys):
    import json
    from catalog_api import cli
    from ihub_semantic import config

    s = services()
    fake_services_for(monkeypatch, "catalog_api.wiring.open_services", s)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["catalog", "index", *args])
        cli.main()
        return capsys.readouterr().out

    before = json.loads(run("status"))
    assert before["indexed"] == 0 and before["words"]["indexed"] == 0
    built = json.loads(run("rebuild"))
    assert built["embedded"] == built["documents"] > 0
    assert built["words"]["written"] == built["words"]["documents"] > 0
    after = json.loads(run("status"))
    assert after["indexed"] == built["documents"] and after["words"]["indexed"] == built["words"]["documents"]
    (config.DATA_DIR / "vectors").mkdir(exist_ok=True)
    out = run("reset", "--no-rebuild")
    assert json.loads(out) == {"removed": str(config.DATA_DIR / "vectors"), "words": "cleared"}
    assert not (config.DATA_DIR / "vectors").exists() and fulltext.current().count() == 0
    # Without an embedding model the commands keep the word index, and say that is all they do.
    monkeypatch.setattr("catalog_api.wiring.open_services", lambda: contextlib.nullcontext(ai.Services()))
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["catalog", "index", "rebuild"])
    cli.main()
    said = capsys.readouterr()
    assert "IHUB_EMBEDDING_MODEL" in said.err
    assert json.loads(said.out)["words"]["written"] == built["words"]["documents"]
    assert set(json.loads(run("status"))) == {"words"}
