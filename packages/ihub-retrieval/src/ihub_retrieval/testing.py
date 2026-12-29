"""What every word index (`ihub_core.TextIndex`) does, as tests to hold one to.

A test module subclasses `TextIndexChecks` with an `index` fixture that gives an empty index. This package
holds its SQLite index to them, and `ihub_semantic` the ones it keeps in PostgreSQL and SQL Server.
"""
from ihub_core import TextRecord

from . import analysis


def read(key, names, body="", examples=""):
    return TextRecord(key, analysis.indexed(names), analysis.indexed(body), analysis.indexed(examples))


RECORDS = [
    read("licenses", "Licenses", "Producer licenses as recorded in the licensing system", "Which licenses cover accident and health"),
    read("status", "License status", "Current license status: active, pending, inactive, terminated"),
    read("termination", "Termination date termination_date", "When the license was terminated"),
    read("producers", "Producers", "One row per producer profile"),
    read("contracts", "Contracts", "Agent contracts as recorded in the contracting system"),
]


def alike(word: str, vocabulary, limit: int) -> list[str]:
    """What `TextIndex.near` answers for one word: the words that share the most of its three-letter runs."""
    runs = {word[i:i + 3] for i in range(len(word) - 2)}
    shared = {term: sum(run in term for run in runs) for term in vocabulary if term != word}
    return sorted((term for term, count in shared.items() if count), key=lambda term: (-shared[term], term))[:limit]


class TextIndexChecks:
    """Subclass in a test module, with an `index` fixture that gives an empty index."""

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
        assert all(abs(found - expected) < 1e-9 for found, expected in zip(known.lengths, (names, body, examples)))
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

    def test_words_spelt_alike_are_found_the_same_way_by_every_index(self, index):
        index.add(RECORDS)
        self.settle(index)
        vocabulary = {word for record in RECORDS for field in (record.names, record.body, record.examples)
                      for word in field.split() if len(word) >= 4 and not word.isdigit()}
        asked = ["termniat", "licenc", "zzzzqqq", "contracting", "record", "abc"]
        near = index.near(asked, limit=5)
        for word in asked:
            assert near.get(word, []) == alike(word, vocabulary, 5), word
        assert "termin" in near["termniat"] and "licens" in near["licenc"] and near.get("zzzzqqq", []) == []
        assert "record" not in near["record"]  # never the word itself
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
        settle = getattr(index, "settle", None)
        if settle is not None:
            assert settle()
