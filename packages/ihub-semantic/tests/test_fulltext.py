"""The word index of the app's store does what every word index does, on SQLite, PostgreSQL and SQL Server.

SQLite always runs. Set CATALOG_TEST_STORE_POSTGRES_DSN and CATALOG_TEST_STORE_MSSQL_DSN to run the same checks
on a server, each test in a schema of its own (see `test_storage.py`). SQL Server needs Full-Text Search.
"""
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
def index(request, tmp_path):
    kind, _, without = request.param.partition("-without-")
    if kind == "sqlite":
        yield fulltext.sqlite_index(tmp_path / fulltext.FILE)
        fulltext.forget()
        return
    dsn = os.environ.get(SERVERS[kind])
    if not dsn:
        pytest.skip(f"Set {SERVERS[kind]} to a test database to run the word index checks on {kind}")
    schema = "ihub_t_" + secrets.token_hex(5)
    engine = server_engine(StoreSettings(kind, dsn, schema))
    database = Database(engine, schema=schema, name="search", lock_timeout_s=5.0)
    try:
        if kind == "postgresql":
            yield fulltext.PostgresIndex(database, trigram_extension=False if without else None)
        else:
            yield fulltext.SqlServerIndex(database)
    finally:
        database.drop_schema()
        engine.dispose()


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
