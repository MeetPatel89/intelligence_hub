"""The word index held in memory does what every word index does, cuts each word's records exactly by BM25F,
and gives counts from which a record scores as it does from its text."""
from concurrent.futures import ThreadPoolExecutor
import random
import tracemalloc

import pytest

np = pytest.importorskip("numpy")

from ihub_core import TextRecord  # noqa: E402
from ihub_retrieval import MemoryIndex, memory, ranking  # noqa: E402
from ihub_retrieval.testing import RECORDS, TextIndexChecks, read  # noqa: E402


class TestMemory(TextIndexChecks):
    @pytest.fixture
    def index(self):
        return MemoryIndex()


WORDS = [f"w{n:02d}" for n in range(40)]


def corpus(count=400, seed=7):
    rng = random.Random(seed)

    def field(most):
        return " ".join(rng.choices(WORDS, weights=[1 / (n + 1) for n in range(40)], k=rng.randint(0, most)))
    return [TextRecord(f"k{rng.random():.12f}", field(6), field(60), field(12) if n % 3 == 0 else "") for n in range(count)]


def test_a_words_records_are_cut_by_that_words_own_score_and_level_ones_by_key():
    records = corpus()
    index = MemoryIndex()
    index.add(records)
    known = index.statistics(WORDS)
    for word in WORDS[:12]:
        scores = ranking.score({word: 1.0}, records, known)
        exact = [key for _, key in sorted((-score, key) for key, score in scores.items())]
        for limit in (1, 7, 50, 1000):
            assert index.candidates([word], limit) == [exact[:limit]], (word, limit)
    some = [record.id for record in records[::9]]
    among = ranking.score({"w03": 1.0}, [record for record in records[::9]], known)
    assert index.candidates(["w03"], 5, some) == [[key for _, key in sorted((-score, key) for key, score in among.items())][:5]]


def test_many_records_level_on_a_word_are_cut_in_key_order_however_many():
    index = MemoryIndex()
    level = [TextRecord(f"same{n:05d}", "alpha beta", "gamma") for n in random.Random(3).sample(range(3000), 3000)]
    index.add(level + [TextRecord("best", "alpha", "gamma")])
    assert index.candidates(["alpha"], 4) == [["best", "same00000", "same00001", "same00002"]]
    assert index.candidates(["alpha"], 3000)[0][-1] == "same02998"
    few = MemoryIndex()
    few.add(level[:100] + [TextRecord("best", "alpha", "gamma")])
    assert few.candidates(["alpha"], 3) == [["best", *sorted(record.id for record in level[:100])[:2]]]


def test_counts_give_the_score_that_reading_the_text_gives_to_the_last_digit():
    records = corpus()
    index = MemoryIndex()
    index.add(records)
    question = {"w00": 1.0, "w05": 0.7, "w17": 1.0, "w31": 1.0, "absent": 1.0}
    known = index.statistics(list(question))
    counted = index.counts(list(question), [record.id for record in records] + ["nowhere"])
    assert len(counted) == len(records)  # every record held is answered for, with or without the words
    read_score = ranking.score(question, records, known)
    assert ranking.score_counts(question, counted, known) == read_score and len(read_score) > 300
    other = ranking.Weights(weight=(2.0, 1.0, 4.0), b=(0.0, 0.3, 1.0), k1=0.9)
    assert ranking.score_counts(question, counted, known, other) == ranking.score(question, records, known, other)
    lengths, held = counted[records[0].id]
    assert lengths == tuple(ranking.length(text) for text in (records[0].names, records[0].body, records[0].examples))
    assert all(sum(each) > 0 for each in held.values()) and index.counts(["w00"], []) == {}


def test_deleted_records_are_dropped_from_the_arrays_and_nothing_else_changes(monkeypatch):
    monkeypatch.setattr(memory, "COMPACT_ROWS", 50)
    records = corpus(300)
    index, fresh = MemoryIndex(), MemoryIndex()
    index.add(records)
    gone = [record.id for record in records[::2]] + [record.id for record in records[1::8]]
    index.delete(gone[:100])
    assert index._dead == 100  # marked, and still in the arrays
    index.delete(gone[100:])
    assert index._dead == 0 and len(index._keys) == index.count() == 300 - len(gone)
    fresh.add([record for record in records if record.id not in set(gone)])
    question = ["w00", "w02", "w11", "w39"]
    assert index.statistics(question) == fresh.statistics(question) and index.ids() == fresh.ids()
    assert index.candidates(question, 20) == fresh.candidates(question, 20)
    assert index.counts(question, index.ids()) == fresh.counts(question, fresh.ids())
    index.add(records[:3])  # one deleted before is held again, as a new record
    assert index.count() == fresh.count() + 3 and records[0].id in index.candidates(["w00"], 1000)[0] + index.ids()


def test_a_word_no_live_record_holds_is_not_offered_as_a_spelling():
    index = MemoryIndex()
    index.add(RECORDS)
    index.delete(["termination", "status"])
    assert index._dead == 2 and "termin" not in index.near(["termniat"])["termniat"]
    assert index.statistics(["termin", "licens"]).holders == {"termin": 0, "licens": 1}
    assert index.candidates(["termin", "licens"], 5) == [[], ["licenses"]]


def test_searches_writes_and_deletes_run_side_by_side(monkeypatch):
    monkeypatch.setattr(memory, "COMPACT_ROWS", 4)
    index = MemoryIndex()
    index.add(RECORDS)

    def work(n):
        if n % 5 == 0:
            index.add([read(f"new{n}", f"New {n}", "producer licenses")])
        if n % 7 == 0:
            index.delete([f"new{n - 7}", f"new{n - 2}"])
        index.near(["licenc"])
        index.counts(["licens"], index.ids())
        return len(index.candidates(["licens"], 500)[0]) + index.statistics(["licens"]).holders["licens"] * 0

    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(work, range(200)))
    assert min(found) >= 3 and index.count() == len(index.ids()) == index.statistics([]).documents
    assert index.statistics(["licens"]).holders["licens"] == len(index.candidates(["licens"], 500)[0])


def test_an_array_something_else_still_reads_does_not_stop_a_write():
    index = MemoryIndex()
    index.add(RECORDS)
    kept = [memoryview(each) for each in (index._held[0], index._tf[0], index._alive, *index._lengths)]
    index.add([read("more", "Licenses again", "more licenses")])
    assert index.count() == 6 and "more" in index.candidates(["licens"], 10)[0] and kept


def test_size_says_about_how_much_memory_the_index_holds():
    records = corpus(4000, seed=11) + [read(f"t{n}", f"crm_account_{n:05d} to sales_order_{n:05d}", "relationship") for n in range(4000)]
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    index = MemoryIndex()
    index.add(records)
    measured = tracemalloc.get_traced_memory()[0] - before
    tracemalloc.stop()
    assert 0.7 < index.size() / measured < 1.4, (index.size(), measured)
    index.clear()
    assert index.size() == 0
