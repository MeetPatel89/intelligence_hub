"""The word index of the app's store does what every word index does, on SQLite, PostgreSQL and SQL Server.

SQLite always runs. Set CATALOG_TEST_STORE_POSTGRES_DSN and CATALOG_TEST_STORE_MSSQL_DSN to run the same checks
on a server, each test in a schema of its own (see `test_storage.py`). SQL Server needs Full-Text Search.
"""
import importlib.util
import os
import secrets

import pytest

from ihub_core import TextRecord
from ihub_retrieval import Document, Fts5Index, search
from ihub_retrieval.testing import RECORDS, TextIndexChecks, read
from ihub_semantic import scratch, storage
from ihub_semantic.storage import Database, StoreSettings, fulltext
from ihub_semantic.storage.engine import server_engine

SERVERS = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}
KINDS = ["sqlite", "postgresql", "postgresql-without-pg_trgm", "azure-sql"]


@pytest.fixture(params=KINDS)
def opened(request, tmp_path):
    """Opens the word index of one store, and opens it again as another app instance would."""
    kind, _, without = request.param.partition("-without-")
    if kind == "sqlite":
        made = []

        def again():
            made.append(Fts5Index(tmp_path / fulltext.FILE) if made else fulltext.sqlite_index(tmp_path / fulltext.FILE))
            return made[-1]
        yield again
        fulltext.forget()
        return
    dsn = os.environ.get(SERVERS[kind])
    if not dsn:
        pytest.skip(f"Set {SERVERS[kind]} to a test database to run the word index checks on {kind}")
    schema = "ihub_t_" + secrets.token_hex(5)
    engine = server_engine(StoreSettings(kind, dsn, schema))
    database = Database(engine, schema=schema, name="search", lock_timeout_s=5.0)

    def again():
        if kind == "postgresql":
            return fulltext.PostgresIndex(database, trigram_extension=False if without else None)
        return fulltext.SqlServerIndex(database)
    try:
        yield again
    finally:
        database.drop_schema()
        engine.dispose()


@pytest.fixture
def index(opened):
    return opened()


class TestStoreIndex(TextIndexChecks):
    def test_numbers_and_codes_are_words_as_written(self, index):
        index.add([read("three", "Region 3", "third"), read("padded", "Order 00003", "padded"),
                   read("code", "Gene CYP2D6 p53", "codes"), read("year", "revenue2024", "glued"),
                   read("marked", "zqdabc zqd", "a word that begins as a kept number does")])
        self.settle(index)
        three, padded, code, part, year, marked = index.candidates(["3", "00003", "cyp2d6", "cyp", "2024", "zqdabc"], 10)
        assert three == ["three"] and padded == ["padded"] and code == ["code"] and part == []
        assert year == ["year"] and marked == ["marked"]
        assert index.statistics(["3", "00003", "zqdabc", "zqd"]).holders == {"3": 1, "00003": 1, "zqdabc": 1, "zqd": 1}
        index.delete(["padded", "marked"])
        self.settle(index)
        assert index.statistics(["3", "00003", "zqdabc"]).holders == {"3": 1, "00003": 0, "zqdabc": 0}
        assert index.candidates(["00003", "3"], 10) == [[], ["three"]]

    def test_words_of_any_script_and_the_longest_ones_are_kept(self, index):
        long = "x" * 64  # the longest word the reader gives
        index.add([read("scripts", "Straße данные 日本語", f"{long * 9} word")])
        self.settle(index)
        assert index.candidates(["strass", "данные", "日本語", "word", long], 5) == [["scripts"]] * 5
        assert index.statistics(["данные", long]).holders == {"данные": 1, long: 1}
        index.delete(["scripts"])
        assert index.count() == 0 and index.statistics(["word"]).holders == {"word": 0}

    def test_a_search_ranks_the_same_documents_wherever_the_index_is_kept(self, index):
        import random
        rng = random.Random(11)
        words = ["policy", "license", "status", "agency", "party_id", "code", "date", "contract", "holder", "premium",
                 "claimNumber", "Line-Of-Business", "état", "rows", "Order00003", "2024"]
        docs = [Document(f"d{i:03d}", " ".join(rng.choices(words, k=rng.randint(1, 3))),
                         " ".join(rng.choices(words, k=rng.randint(0, 40)))) for i in range(300)]
        memory = Fts5Index()
        for question in ("claim number of the party", "license status", "premium", "order 00003 in 2024", "holder"):
            expected = search(docs, question, limit=10, words=memory)
            found = search(docs, question, limit=10, words=index)
            self.settle(index)
            settled = search(docs, question, limit=10, words=index)
            for result in (found, settled):  # while the index is filling in the background, and after
                assert [h.id for h in result.hits] == [h.id for h in expected.hits]
                assert [h.lexical_score for h in result.hits] == pytest.approx([h.lexical_score for h in expected.hits])
        assert index.count() == memory.count()


# ---------------------------------------------------------------- what a copy in memory follows

def test_a_store_s_index_counts_its_writes_and_gives_what_was_added_since(index):
    revision, held = index.state()
    assert held == 0 and index.after(0, 10) == [] and index.rows(0, 10) == [] and index.read(["licenses"]) == []
    index.add(RECORDS[:3])
    first = index.state()
    assert first[0] != revision and first[1] == 3
    index.add(RECORDS[:2])  # held already: nothing is written
    assert index.state() == first
    places = index.after(0, 10)
    assert [key for _, key in places] == [r.id for r in RECORDS[:3]] and places == sorted(places)
    assert index.after(places[0][0], 1) == [places[1]] and index.after(places[-1][0], 10) == []
    assert index.rows(places[0][0], 10) == [(places[1][0], RECORDS[1]), (places[2][0], RECORDS[2])]
    assert index.read(["termination", "absent", "licenses"]) == [RECORDS[0], RECORDS[2]]
    numbered = read("numbered", "Order 00003 of 2024", "zqdabc 7")
    index.delete([RECORDS[2].id, "absent"])  # the last one added
    second = index.state()
    assert second[0] != first[0] and second[1] == 2
    index.delete(["absent"])
    assert index.state() == second
    index.add([numbered])
    later = index.after(places[-1][0], 10)
    assert [key for _, key in later] == ["numbered"]  # a place is never given again
    assert index.rows(places[-1][0], 10) == [(later[0][0], numbered)] and index.read(["numbered"]) == [numbered]
    index.clear()
    assert index.state()[0] not in (revision, first[0], second[0]) and index.state()[1] == 0


def test_an_index_made_again_does_not_count_from_where_the_one_before_did(tmp_path):
    assert Fts5Index(tmp_path / "one.db").state()[0] != Fts5Index(tmp_path / "two.db").state()[0]


def test_a_search_file_of_an_earlier_layout_is_emptied_and_made_again(tmp_path):
    import sqlite3
    path = tmp_path / "search.db"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE texts (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE);"
                      "CREATE VIRTUAL TABLE words USING fts5(names, body, examples, tokenize='unicode61');"
                      "CREATE TABLE totals (one INTEGER PRIMARY KEY, documents INTEGER NOT NULL, names INTEGER NOT NULL, "
                      "body INTEGER NOT NULL, examples INTEGER NOT NULL, named INTEGER NOT NULL, bodied INTEGER NOT NULL, "
                      "exampled INTEGER NOT NULL);"
                      "INSERT INTO totals VALUES (1, 1, 1, 0, 0, 1, 0, 0); INSERT INTO texts VALUES (1, 'old');"
                      "INSERT INTO words(rowid, names, body, examples) VALUES (1, 'old', '', '');")
    old.commit()
    old.close()
    index = Fts5Index(path)
    assert index.count() == 0 and index.ids() == [] and index.candidates(["old"], 5) == [[]]
    index.add(RECORDS)
    assert Fts5Index(path).count() == 5  # and the file is kept as it is from then on


def test_a_server_s_index_of_an_earlier_layout_is_dropped_and_made_again(opened):
    index = opened()
    if isinstance(index, Fts5Index):
        return  # the file's own layout number does this, above
    index.add(RECORDS)
    index.db.set_layout("search", 1)
    index.db._ready.clear()  # as a process started after the upgrade finds it
    again = opened()
    assert again.count() == 0 and again.ids() == [] and again.after(0, 5) == []
    again.add(RECORDS[:2])
    assert again.settle()
    assert set(again.candidates(["licens"], 5)[0]) == {"licenses", "status"}
    assert again.statistics(["licens", "termin"]).holders == {"licens": 2, "termin": 1} and again.db.layout("search") == fulltext.VERSION


# ---------------------------------------------------------------- the copy in memory

in_memory = pytest.mark.skipif(importlib.util.find_spec("numpy") is None,
                               reason="the copy of the word index in memory needs NumPy (ihub-retrieval[numpy])")


class Asked:
    """An index that says how often it was asked anything."""

    def __init__(self, index):
        self.index, self.calls = index, []

    def __getattr__(self, name):
        found = getattr(self.index, name)
        if not callable(found):
            return found

        def call(*args, **kwargs):
            self.calls.append(name)
            return found(*args, **kwargs)
        return call


@in_memory
class TestMirror(TestStoreIndex):
    """The copy in memory, written through to each store, does what the store's index does."""

    @pytest.fixture
    def index(self, opened):
        mirror = fulltext.Mirror(opened(), 64)
        assert mirror.load() and mirror.status()["served_from"] == "memory"
        return mirror

    def test_the_store_holds_what_the_copy_holds(self, index):
        index.add(RECORDS)
        index.delete(["status"])
        self.settle(index)
        assert index.kept.count() == index.count() == 4 and index.kept.ids() == index.ids()
        words = ["licens", "record", "termin", "absent"]
        assert index.kept.statistics(words) == index.statistics(words)
        assert [set(found) for found in index.kept.candidates(words, 10)] == [set(found) for found in index.candidates(words, 10)]
        index.clear()
        assert index.kept.count() == index.count() == 0


@in_memory
def test_a_filled_copy_answers_a_search_without_asking_the_store(opened, monkeypatch):
    monkeypatch.setattr(fulltext, "FOLLOW_S", 3600.0)
    kept = Asked(opened())
    mirror = fulltext.Mirror(kept, 64)
    docs = [Document(r.id, r.names, f"{r.body} {r.examples}") for r in RECORDS]
    question = "licence termniation of producers"
    before = search(docs, question, words=mirror)  # the store answers, and is given the texts it lacks
    settle = getattr(kept.index, "settle", None)
    assert settle is None or settle()
    before = search(docs, question, words=mirror)
    assert mirror.status()["served_from"] == "store" and mirror.counts(["licens"], ["licenses"]) is None
    assert "candidates" in kept.calls and "statistics" in kept.calls and "near" in kept.calls
    assert mirror.load()
    del kept.calls[:]
    after = search(docs, question, words=mirror)
    assert kept.calls == [], kept.calls
    assert [hit.id for hit in after.hits] == [hit.id for hit in before.hits] and len(after.hits) >= 3
    assert [hit.lexical_score for hit in after.hits] == [hit.lexical_score for hit in before.hits]
    assert after.corrections == before.corrections and after.corrections
    said = mirror.status()
    assert said["served_from"] == "memory" and said["state"] == "serving" and said["megabytes"] >= 0
    assert said["texts"] == len(docs) and said["limit_mb"] == 64


@in_memory
def test_what_another_instance_writes_is_found_at_once_and_its_counts_follow(opened):
    here, there = fulltext.Mirror(opened(), 64), fulltext.Mirror(opened(), 64)
    here.add(RECORDS[:3])
    assert here.load() and there.load()
    there.add(RECORDS[3:])
    # A search asks for the records of its scope: the ones this copy lacks are read from the store by id.
    assert here.has([r.id for r in RECORDS] + ["absent"]) == {r.id for r in RECORDS}
    assert here.candidates(["contract"], 5) == [["contracts"]] and here.count() == 5
    there.add([read("more", "More producers", "another producer profile")])
    assert here.statistics(["produc"]).holders == {"produc": 2}  # not followed yet
    here.follow()
    assert here.statistics(["produc"]) == there.statistics(["produc"]) and here.count() == 6
    there.delete(["more", "licenses"])
    here.follow()
    assert here.count() == 4 and not here.has(["more", "licenses"]) and here.candidates(["licens"], 9) == there.candidates(["licens"], 9)
    assert here.statistics(["licens", "produc"]) == there.statistics(["licens", "produc"])
    there.clear()
    there.add(RECORDS[:1])
    here.follow()
    assert here.count() == 1 and here.candidates(["licens", "contract"], 9) == [["licenses"], []]
    here.follow()  # nothing was written: one look at the store's count of writes, and no more
    asked = Asked(here.kept)
    here.kept = asked
    here.follow()
    assert asked.calls == ["state"]


@in_memory
def test_records_written_while_the_copy_is_filled_are_in_it(opened, monkeypatch):
    monkeypatch.setattr(fulltext, "LOAD_ROWS", 2)
    kept, other = opened(), opened()
    kept.add(RECORDS)

    class Meanwhile(Asked):
        def rows(self, place, limit):
            if place and len(self.calls) < 3:  # between two pages, another instance writes and deletes
                other.add([read("late", "Late arrival", "written during the load")])
                other.delete(["licenses"])
            self.calls.append("rows")
            return self.index.rows(place, limit)
    mirror = fulltext.Mirror(Meanwhile(kept), 64)
    assert mirror.load()
    assert mirror.count() == other.state()[1] == 5 and set(mirror._memory.ids()) == set(other.ids())
    assert [set(found) for found in mirror.candidates(["late", "licens"], 9)] == [{"late"}, {"status", "termination"}]


@in_memory
def test_a_copy_larger_than_it_may_be_is_dropped_and_the_store_answers(opened):
    kept = opened()
    kept.add(RECORDS)
    small = fulltext.Mirror(kept, 0.0005)
    assert not small.load()
    said = small.status()
    assert said["served_from"] == "store" and said["state"] == "refused" and "CATALOG_SEARCH_MEMORY_MB" in said["note"]
    assert small.count() == 5 and small.counts(["licens"], ["licenses"]) is None
    grown = fulltext.Mirror(kept, 0.06)
    assert grown.load()
    grown.add([read(f"n{n:04d}", f"Name {n} word{n}", f"body {n} other{n}") for n in range(400)])
    assert grown.status()["state"] == "refused" and grown.count() == kept.count() == 405
    grown.settle() if hasattr(kept, "settle") else None
    assert grown.candidates(["word7"], 5) == [["n0007"]]


@in_memory
def test_a_started_copy_fills_in_the_background_and_follows_when_searches_arrive(opened, monkeypatch):
    import time
    monkeypatch.setattr(fulltext, "FOLLOW_S", 0.0)
    here, there = fulltext.Mirror(opened(), 64), opened()
    here.add(RECORDS)
    here.start()
    here.start()  # once is enough
    try:
        deadline = time.monotonic() + 30
        while here.status()["served_from"] != "memory" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert here.status()["served_from"] == "memory"
        there.add([read("elsewhere", "Written elsewhere", "by another instance of the app")])
        while here.statistics(["elsewher"]).holders["elsewher"] != 1 and time.monotonic() < deadline:
            time.sleep(0.01)  # each search that finds a look due has the background thread take it
        assert here.statistics(["elsewher"]).holders == {"elsewher": 1} and here.count() == 6
    finally:
        here.stop()
    assert here.status()["served_from"] == "memory"  # filled, it goes on answering
    there.delete(["elsewhere"])
    here.statistics(["elsewher"])  # with nothing in the background, the search that finds a look due takes it
    assert here.count() == 5


def test_without_numpy_the_store_answers_and_says_why(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "numpy", None)
    kept = Fts5Index(tmp_path / "search.db")
    mirror = fulltext.Mirror(kept, 64)
    mirror.add(RECORDS)
    assert not mirror.load()
    said = mirror.status()
    assert said["served_from"] == "store" and said["state"] == "off" and "NumPy" in said["note"]
    assert mirror.candidates(["contract"], 5) == [["contracts"]] and mirror.count() == 5


def test_the_deployment_s_records_are_read_without_writing(tmp_path, monkeypatch):
    from ihub_semantic import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    storage.configure(StoreSettings("sqlite"))
    try:
        assert list(fulltext.records()) == [] and not (tmp_path / fulltext.FILE).exists()
        kept = fulltext.sqlite_index(tmp_path / fulltext.FILE)
        kept.add(RECORDS)
        found = list(fulltext.records(batch=2))
        assert sorted(found, key=lambda r: r.id) == sorted(RECORDS, key=lambda r: r.id)
        assert kept.count() == len(RECORDS)
    finally:
        storage.configure(None)
        fulltext.forget()


@in_memory
def test_the_deployment_s_index_is_given_with_its_copy_unless_none_may_be_kept(tmp_path, monkeypatch):
    from ihub_semantic import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    storage.configure(StoreSettings("sqlite"))
    try:
        mirror = fulltext.current()
        assert isinstance(mirror, fulltext.Mirror) and fulltext.current() is mirror
        assert mirror.kept is fulltext.sqlite_index(tmp_path / fulltext.FILE)
        assert fulltext.status() == {"served_from": "store", "state": "off", "limit_mb": config.SEARCH_MEMORY_MB}
        fulltext.serve()
        assert mirror._thread is not None
        fulltext.forget()
        assert mirror._thread is None and fulltext.current() is not mirror
        monkeypatch.setattr(config, "SEARCH_MEMORY_MB", 0.0)
        fulltext.forget()
        assert isinstance(fulltext.current(), Fts5Index) and fulltext.status() == {"served_from": "store", "state": "off"}
        fulltext.serve()  # nothing to start
        assert fulltext.report()["memory_mb"] == 0.0
    finally:
        storage.configure(None)


def test_the_store_s_index_is_one_object_and_is_made_for_the_store_in_use(tmp_path, monkeypatch):
    first = fulltext.sqlite_index(tmp_path / "search.db")
    assert fulltext.sqlite_index(tmp_path / "search.db") is first and isinstance(first, Fts5Index)
    first.add(RECORDS)
    fulltext.forget()
    again = fulltext.sqlite_index(tmp_path / "search.db")
    assert again is not first and again.count() == len(RECORDS)  # the file keeps what was indexed
    fulltext.forget()


def test_a_test_cannot_open_a_real_search_index(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    monkeypatch.setattr(scratch, "disposable_path", lambda path: False)
    with pytest.raises(storage.NotDisposable):
        fulltext.sqlite_index(real / "search.db")
    assert not (real / "search.db").exists()
    fulltext.forget()


def test_a_number_is_kept_as_letters_for_sql_server_and_read_back():
    text = "order 00003 of 2024 zqdabc zqd zqdzqd cyp2d6 3"
    kept = fulltext._encode(text)
    assert kept == "order zqdaaaad of zqdcace zqdzqdabc zqdzqd zqdzqdzqd cyp2d6 zqdd"
    assert fulltext._decode(kept) == text and not any(part.isdigit() for part in kept.split())
    assert fulltext._encode("") == "" and fulltext._decode("") == ""
    assert isinstance(read("a", "b"), TextRecord)
