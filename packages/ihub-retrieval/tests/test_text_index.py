"""What every word index does, held to the SQLite one here. `ihub_semantic` runs the same checks on
PostgreSQL and SQL Server (`test_fulltext.py`), which import them from this file."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from ihub_core import TextRecord
from ihub_retrieval import Fts5Index, analysis


def read(key, names, body="", examples=""):
    return TextRecord(key, analysis.indexed(names), analysis.indexed(body), analysis.indexed(examples))


RECORDS = [
    read("licenses", "Licenses", "Producer licenses as recorded in the licensing system", "Which licenses cover accident and health"),
    read("status", "License status", "Current license status: active, pending, inactive, terminated"),
    read("termination", "Termination date termination_date", "When the license was terminated"),
    read("producers", "Producers", "One row per producer profile"),
    read("contracts", "Contracts", "Agent contracts as recorded in the contracting system"),
]


class Checks:
    """Subclass with an `index` fixture that gives an empty index."""

    def test_an_index_holds_each_text_once(self, index):
        assert index.count() == 0 and index.ids() == [] and index.has(["licenses"]) == set()
        index.add(RECORDS)
        index.add(RECORDS[:2] + [read("licenses", "Something else entirely")])  # an id names one text
        assert index.count() == 5 and index.ids() == sorted(r.id for r in RECORDS)
        assert index.has(["licenses", "absent", "status"]) == {"licenses", "status"}
        assert index.candidates(["els"], 5) == [[]]

    def test_statistics_say_how_many_records_hold_a_word(self, index):
        index.add(RECORDS)
        self.settle(index)
        known = index.statistics(["licens", "record", "produc", "absent"])
        assert known.documents == 5
        assert known.holders == {"licens": 3, "record": 2, "produc": 2, "absent": 0}
        names = sum(len(r.names.split()) for r in RECORDS) / 5
        body = sum(len(r.body.split()) for r in RECORDS) / 5
        examples = len(RECORDS[0].examples.split())  # the average of the records that have examples: one
        assert known.lengths == pytest.approx((names, body, examples))
        assert index.statistics([]).holders == {}

    def test_each_word_brings_the_records_that_hold_it(self, index):
        index.add(RECORDS)
        self.settle(index)
        licens, produc, absent = index.candidates(["licens", "produc", "absent"], 10)
        assert set(licens) == {"licenses", "status", "termination"} and set(produc) == {"licenses", "producers"}
        assert absent == []
        assert index.candidates(["terminationdate"], 10) == [["termination"]]  # an identifier as one word
        assert index.candidates([], 10) == [] and index.candidates(["licens"], 0) == [[]]

    def test_a_word_many_records_hold_is_cut_to_the_limit_and_to_the_given_records(self, index):
        many = [read(f"k{n:03d}", f"Thing {n}", "the common word and filler " * (1 + n % 3)) for n in range(120)]
        index.add(many + [read("named", "Common", "x")])
        self.settle(index)
        best, = index.candidates(["common"], 20)
        assert len(best) == 20 and len(set(best)) == 20
        among, = index.candidates(["common"], 20, ids=["k003", "k077", "named", "nowhere"])
        assert set(among) == {"k003", "k077", "named"}
        assert index.candidates(["common"], 20, ids=[]) == [[]]
        wide, = index.candidates(["common"], 500)
        assert len(wide) == 121

    def test_deleting_takes_a_record_out_of_every_answer(self, index):
        index.add(RECORDS)
        index.delete(["licenses", "absent"])
        self.settle(index)
        assert index.count() == 4 and not index.has(["licenses"])
        assert set(index.candidates(["licens"], 10)[0]) == {"status", "termination"}
        assert index.statistics(["licens", "accid"]).holders == {"licens": 2, "accid": 0}
        index.add([RECORDS[0]])
        self.settle(index)
        assert index.statistics(["licens"]).holders == {"licens": 3} and index.statistics([]).documents == 5

    def test_clearing_empties_the_index(self, index):
        index.add(RECORDS)
        index.clear()
        self.settle(index)
        known = index.statistics(["licens"])
        assert index.count() == 0 and known.documents == 0 and known.holders == {"licens": 0}
        assert known.lengths == (0.0, 0.0, 0.0) and index.candidates(["licens"], 5) == [[]]

    def test_words_spelt_alike_are_found(self, index):
        index.add(RECORDS)
        self.settle(index)
        near = index.near(["termniat", "licenc", "zzzzqqq"])
        assert "termin" in near["termniat"] and "licens" in near["licenc"]
        assert near.get("zzzzqqq", []) == []
        index.delete(["termination", "status"])
        self.settle(index)
        assert "termin" not in index.near(["termniat"]).get("termniat", [])  # no record holds it any more

    def test_many_records_are_added_and_asked_about_in_batches(self, index):
        many = [read(f"b{n:04d}", f"Item {n}", f"body of item {n} shared") for n in range(1100)]
        index.add(many)
        self.settle(index)
        assert index.count() == 1100 and len(index.has([r.id for r in many] + ["none"])) == 1100
        assert index.statistics(["share"]).holders == {"share": 1100}
        index.delete([r.id for r in many[:1000]])
        assert index.count() == 100

    def settle(self, index):
        """Wait until what was written can be found, where the index is filled in the background."""


class TestFts5InMemory(Checks):
    @pytest.fixture
    def index(self):
        return Fts5Index()


class TestFts5InAFile(Checks):
    @pytest.fixture
    def index(self, tmp_path):
        return Fts5Index(tmp_path / "search.db")

    def test_the_file_is_read_by_the_next_index_opened_on_it(self, tmp_path):
        Fts5Index(tmp_path / "kept.db").add(RECORDS)
        again = Fts5Index(tmp_path / "kept.db")
        assert again.count() == 5 and set(again.candidates(["produc"], 5)[0]) == {"licenses", "producers"}

    def test_searches_and_writes_run_side_by_side(self, index):
        index.add(RECORDS)

        def work(n):
            if n % 5 == 0:
                index.add([read(f"new{n}", f"New {n}", "producer licenses")])
            return len(index.candidates(["licens"], 500)[0])

        with ThreadPoolExecutor(8) as pool:
            counts = list(pool.map(work, range(60)))
        assert min(counts) >= 3 and index.count() == 5 + 12


def test_unsettled_is_empty_where_the_index_is_written_with_the_record():
    index = Fts5Index()
    index.add(RECORDS)
    assert index.unsettled() == set()
