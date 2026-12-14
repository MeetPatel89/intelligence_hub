"""The notebooks' workbench (`docs/notebooks/lab.py`): what it reads of a configured catalog, and that it only reads.

A configured catalog is read by a process of its own (`lab.export`) that refuses every statement that could
change a database. Here the configured catalog is the suite's own store, on whichever database the run uses.
"""
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3

import pytest
import sqlalchemy as sa

from ihub_core import ChatResponse, Message, TextRecord, VectorRecord
from ihub_core.testing import FakeChatModel, FakeEmbedder
from ihub_semantic import ai, config, db, retrieval, storage, store
from ihub_semantic.storage import fulltext
from ihub_vectorstore import InMemoryVectorStore

ROOT = Path(__file__).resolve().parents[3]


def _load():
    spec = importlib.util.spec_from_file_location("lab", ROOT / "docs" / "notebooks" / "lab.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lab = _load()


def plain(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str, sort_keys=True))


@pytest.mark.parametrize("statement, kind", [
    ("SELECT a FROM t WHERE b = ?", "read"),
    ("  select count(*) from t", "read"),
    ("WITH x AS (SELECT 1) SELECT * FROM x", "read"),
    ("PRAGMA user_version", "read"),
    ("BEGIN", "read"), ("COMMIT", "read"),
    ("SET lock_timeout = 3000", "set"),
    ("SET TRANSACTION ISOLATION LEVEL SNAPSHOT", "set"),
    ("SELECT a INTO copy FROM t", None),
    ("WITH x AS (DELETE FROM t RETURNING a) SELECT * FROM x", None),
    ("PRAGMA user_version=3", None),
    ("INSERT INTO t VALUES (1)", None),
    ("UPDATE t SET a = 1", None),
    ("DELETE FROM t", None),
    ("MERGE t AS x USING s ON 1 = 1 WHEN MATCHED THEN DELETE;", None),
    ("CREATE TABLE t (a INT)", None),
    ("DROP TABLE t", None),
    ("SET NOCOUNT ON; DELETE FROM t", None),
])
def test_a_statement_counts_as_reading_only_when_it_cannot_change_anything(statement, kind):
    assert lab.statement_kind(statement) == kind


def test_making_what_is_missing_passes_only_where_it_is_there_already(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'kept.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE kept (a INTEGER)")
        conn.exec_driver_sql("CREATE INDEX kept_a ON kept (a)")
    counts = {}
    with lab.reading_only(counts), engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM kept").scalar() == 0
        conn.exec_driver_sql('CREATE TABLE IF NOT EXISTS "kept" (a INTEGER)')
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS kept_a ON kept (a)")
        for statement in ("CREATE TABLE IF NOT EXISTS other (a INTEGER)", "INSERT INTO kept VALUES (1)",
                          "PRAGMA user_version=4", "DROP TABLE kept"):
            with pytest.raises(lab.ReadOnly):
                conn.exec_driver_sql(statement)
    assert counts == {"read": 1, "ensure": 2}
    with engine.begin() as conn:  # the guard is gone with the block
        conn.exec_driver_sql("INSERT INTO kept VALUES (1)")
    assert sqlite3.connect(tmp_path / "kept.db").execute(
        "SELECT name FROM sqlite_master WHERE name = 'other'").fetchone() is None


def _state() -> dict:
    """What the catalog holds, compared before and after it is read."""
    found = {"version": store.published_version(), "published": plain(store.published_model().elements),
             "change_sets": plain([(cs["id"], cs["status"], cs["counts"]) for cs in store.list_change_sets()])}
    if store.catalog_database().path is not None:  # what each SQLite file holds (a reader may checkpoint its log)
        found["files"] = {}
        for path in sorted(config.DATA_DIR.glob("*.db")):
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                found["files"][path.name] = hashlib.sha256("\n".join(conn.iterdump()).encode()).hexdigest()
            finally:
                conn.close()
    return found


def _producers_draft() -> dict:
    db.source_schema()  # read once, so the schema is saved
    producers = json.loads(json.dumps(store.published_model().get("dataset", "producers")))
    producers["description"] = "People and agencies who sell insurance under a license."
    draft = store.create_change_set("Describe producers", "j.doe")
    store.add_proposal(draft["id"], "dataset", "producers", after=producers, channel="ui", author="j.doe")
    return draft


def test_the_configured_catalog_is_read_and_left_as_it_was():
    draft = _producers_draft()
    published = store.published_model()
    retrieval.search(published, "people who sell insurance", dense=False)  # the store's word index holds texts
    before = _state()

    found = lab.export(draft["id"], env=os.environ)

    assert _state() == before
    held = {record.id: record for record in fulltext.records()}
    assert held and {record[0]: TextRecord(*record) for record in found["words"]} == held
    assert found["words_note"] is None
    assert set(found["statements"]) <= {"read", "set", "ensure"} and found["statements"]["read"]
    assert found["version"] == store.published_version()
    assert found["published"] == plain(published.elements)
    assert found["draft"] == plain(store.draft_model(draft["id"])[0].elements)
    assert found["draft"]["dataset"]["producers"]["description"].startswith("People and agencies")
    assert [cs["id"] for cs in found["change_sets"]] == [cs["id"] for cs in store.list_change_sets()]
    saved = [table["name"] for table in db.source_schema()]
    assert [table["name"] for table in found["tables"]] == saved and saved and found["source_note"] is None
    assert Path(found["vectors"]) == config.DATA_DIR / "vectors"
    with pytest.raises(RuntimeError, match="no change set"):
        lab.export("CS-NOPE", env=os.environ)


def test_a_configured_catalog_is_searched_by_words_as_its_store_searches_it(monkeypatch):
    """The notebook's word index is a copy of the store's, so a card's word score is the one a server gives it."""
    pytest.importorskip("sklearn")
    draft = _producers_draft()["id"]
    question = "Licenses of people who sell insurance in Ohio"
    models = {None: store.published_model(), draft: store.draft_model(draft)[0]}
    for model in models.values():  # a server's index holds the published cards and each draft's
        retrieval.search(model, question, dense=False)
    expected = {cs: retrieval.search(model, question, dense=False, limit=10)["hits"] for cs, model in models.items()}
    monkeypatch.setattr(store, "clear", lambda: None)  # in a test the lab's store is the suite's, read above
    for cs, hits in expected.items():
        opened = lab.open("configured", change_set=cs)
        assert opened.search(question, dense=False, limit=10)["hits"] == hits
    assert expected[draft][0]["ref"] == "dataset:producers" != expected[None][0]["ref"]


def test_the_overlay_reads_both_stores_and_writes_only_its_own():
    base, own = InMemoryVectorStore(), InMemoryVectorStore()
    base.ensure_collection("c", 2, "cosine", "m")
    base.upsert("c", [VectorRecord("near", (1.0, 0.0)), VectorRecord("far", (0.0, 1.0))])
    overlay = lab.Overlay(base, own)
    overlay.ensure_collection("c", 2, "cosine", "m")
    overlay.upsert("c", [VectorRecord("new", (0.9, 0.1))])
    assert base.ids("c") == ["far", "near"] and own.ids("c") == ["new"]
    assert overlay.has("c", {"near", "new", "gone"}) == {"near", "new"} and overlay.count("c") == 3
    assert [hit.id for hit in overlay.query("c", (1.0, 0.0), 2)] == ["near", "new"]
    assert [record.id for record in overlay.get("c", ["new", "far"])] == ["new", "far"]
    overlay.delete("c", ["near", "new"])
    assert base.ids("c") == ["far", "near"] and own.ids("c") == []
    with pytest.raises(KeyError):
        overlay.count("missing")


@contextmanager
def _configured(embedder, chat=None):
    yield ai.Services(chat=chat, embedder=embedder, store=InMemoryVectorStore(), embedding_namespace="configured")


def test_the_configured_embedding_model_is_not_asked_past_the_limit(monkeypatch):
    pytest.importorskip("sklearn")
    embedder = FakeEmbedder(lambda text: (1.0, float(len(text) % 7)))
    monkeypatch.setattr("catalog_api.wiring.open_services", lambda settings: _configured(embedder))
    with pytest.raises(lab.TooMuchToEmbed, match="raise embed_limit"):
        lab.open("sample:clinvar", use_configured_models=True, embed_limit=3)
    assert embedder.calls == []
    opened = lab.open("sample:clinvar", use_configured_models=True, embed_limit=10_000)
    assert embedder.calls and opened.search("pathogenic variants")["mode"] == "hybrid"
    assert any("No chat model" in note for note in opened.notes)


def test_the_configured_chat_model_is_sent_the_prompt_the_notebook_shows(monkeypatch):
    pytest.importorskip("sklearn")
    plan = {"dataset": "licenses", "filters": [{"field": "status", "values": ["A"]}], "count": {}}
    chat = FakeChatModel(lambda request: ChatResponse(Message.from_text("assistant", json.dumps(plan))),
                         model_id="configured:chat")
    embedder = FakeEmbedder(lambda text: (1.0, float(len(text) % 7)))
    monkeypatch.setattr("catalog_api.wiring.open_services", lambda settings: _configured(embedder, chat))
    planned = lab.open("sample:licensing", use_configured_models=True).plan("How many active licenses are there?")
    assert planned["planner"] == "llm" and len(chat.requests) == 1
    assert planned["request"] == [{"role": m.role, "text": m.text} for m in chat.requests[0].messages]


def test_the_licensing_sample_is_searched_published_and_in_its_draft():
    pytest.importorskip("sklearn")
    published = lab.open("sample:licensing")
    asked = published.search("permit number")
    assert asked["stages"]["terms"][0] | {"rarity": None} == {
        "written": "permit", "term": "permit", "corrected": False, "weight": 1.0, "holders": 0, "rarity": None}
    drafted = lab.open("sample:licensing", change_set=lab.SAMPLE_DRAFT)
    assert drafted.change_set and drafted.change_set in {cs["id"] for cs in drafted.change_sets}
    found = drafted.search("permit number")
    assert found["hits"][0]["ref"] == "dataset:licenses/fields/license_number"
    assert found["stages"]["terms"][0]["holders"] == 1
    planned = drafted.plan("How many active licenses are there in Ohio?")
    assert planned["planner"] == "llm" and [m["role"] for m in planned["request"]] == ["system", "user"]
    assert "Question: How many active licenses are there in Ohio?" in planned["request"][-1]["text"]
    context = drafted.assistant_context("Which field holds the permit number?", {"kind": "dataset", "id": "licenses"})
    assert "dataset:licenses/fields/license_number" not in context["retrieval"]["refs"]  # the selection's own
    assert context["sections"][0] == "Current user"


def test_a_lab_is_opened_before_the_library_or_in_a_test(monkeypatch):
    monkeypatch.delenv("CATALOG_TESTING")
    monkeypatch.delenv("PYTEST_VERSION")
    with pytest.raises(RuntimeError, match="Restart the kernel"):
        lab.open("sample:clinvar")
    assert storage.settings().kind in ("sqlite", "postgresql", "azure-sql")
