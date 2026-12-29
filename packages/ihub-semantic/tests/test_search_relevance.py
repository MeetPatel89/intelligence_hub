"""Search by words finds the card a question is about, however the question is written.

`ihub_semantic.evaluate_search` asks the labelled questions of `assets/search_cases.json` and the families it
derives from them. `BAR` is what word search reaches: a change to word search has to stay at or above it,
family by family, and raises it when it does better. When the set was written (the in-memory FTS5 index with its
own Porter stemmer) it reached 0.882 and 0.795 over all cases, 0.622 and 0.432 on identifiers. British
spellings were then all first; one ("licence identifiers") is second, as "license identifiers" is: the card of a
test named for identifiers comes before the field. Identifiers reached 0.963 and 0.713 until names were scaled
by their length (`tools/fit_search.py`): a table of the scale fixture asked for by its name came fourth, after
relationships named after it."""
import os
import secrets

import pytest

from ihub_semantic import evaluate_search
from ihub_semantic.storage import Database, StoreSettings, fulltext
from ihub_semantic.storage.engine import server_engine

SERVERS = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}

# family: (recall at five, mean reciprocal rank)
BAR = {
    "base": (1.0, 0.944), "typo": (1.0, 0.938), "plural": (1.0, 0.941), "british": (1.0, 0.967),
    "filler": (1.0, 0.944), "order": (1.0, 0.94), "capitals": (1.0, 0.941), "identifier": (1.0, 0.994),
    "column": (1.0, 0.85), "all": (1.0, 0.95),
}


@pytest.fixture(scope="module")
def measured():
    return evaluate_search.run()


def test_every_family_has_cases():
    counts = {}
    for case in evaluate_search.cases():
        counts[case.family] = counts.get(case.family, 0) + 1
    assert set(counts) == set(BAR) - {"all"}
    assert all(count >= 10 for count in counts.values()), counts
    assert {case.catalog for case in evaluate_search.cases()} == {"licensing", "clinvar", "scale"}


@pytest.mark.parametrize("family", sorted(BAR))
def test_word_search_meets_the_bar(measured, family):
    recall, mrr = BAR[family]
    got = measured["families"][family]
    failed = [f for f in measured["failures"] if family in (f["family"], "all")][:5]
    assert got["recall"] >= recall - 0.0005, failed
    assert got["mrr"] >= mrr - 0.0005, failed


def test_the_families_change_the_question_they_are_given():
    assert evaluate_search.typo("jurisdiction of a license") == "jurisidction of a license"
    assert evaluate_search.plural("types of contract") == "types of contracts"
    assert evaluate_search.plural("product category") == "product categories"
    assert evaluate_search.british("license identifiers") == "licence identifiers"
    assert evaluate_search.british("name of the producer") is None
    assert evaluate_search.order("home states of producers") == "producers of states home"


def test_every_question_finds_the_same_cards_in_the_same_order_from_memory(measured):
    """The index held in memory chooses each word's records by the score itself, where a database's rank is
    only like it, and scores from the counts it keeps, not from the texts. Every labelled question is still
    answered as SQLite's index answers it."""
    pytest.importorskip("numpy")
    from ihub_retrieval import MemoryIndex
    found = evaluate_search.run(evaluate_search.searching(MemoryIndex))
    different = {key: (measured["ranked"][key], hits) for key, hits in found["ranked"].items()
                 if hits != measured["ranked"][key]}
    assert not different, f"{len(different)} of {len(found['ranked'])} questions differ: {sorted(different.items())[:3]}"
    assert found["families"] == measured["families"]


@pytest.mark.parametrize("answered", ["by the store", "from memory"])
@pytest.mark.parametrize("kind", sorted(SERVERS))
def test_every_question_finds_the_same_cards_in_the_same_order_on_a_server(kind, answered, measured):
    """The ranking is the app's, so the word index of PostgreSQL or SQL Server answers every labelled question
    as SQLite's does: the same five cards in the same order. So does the copy of it a server keeps in memory
    (`fulltext.Mirror`), which is written with the store and then asked in its place."""
    dsn = os.environ.get(SERVERS[kind])
    if not dsn:
        pytest.skip(f"Set {SERVERS[kind]} to a test database to compare word search on {kind}")
    if answered == "from memory":
        pytest.importorskip("numpy")
    made = []

    def make():
        schema = "ihub_t_" + secrets.token_hex(5)
        engine = server_engine(StoreSettings(kind, dsn, schema))
        database = Database(engine, schema=schema, name="search", lock_timeout_s=5.0)
        made.append((database, engine))
        kept = (fulltext.PostgresIndex if kind == "postgresql" else fulltext.SqlServerIndex)(database)
        if answered == "by the store":
            return kept
        copy = fulltext.Mirror(kept, 256)
        assert copy.load()
        return copy

    try:
        found = evaluate_search.run(evaluate_search.searching(make))
    finally:
        for database, engine in made:
            database.drop_schema()
            engine.dispose()
    different = {key: (measured["ranked"][key], hits) for key, hits in found["ranked"].items()
                 if hits != measured["ranked"][key]}
    assert not different, f"{len(different)} of {len(found['ranked'])} questions differ: {sorted(different.items())[:3]}"
    assert found["families"] == measured["families"]

