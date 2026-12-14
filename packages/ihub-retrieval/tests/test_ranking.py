"""BM25F scores what a document is called, what it says and its examples, and ranks by how rare a word is."""
import math

from ihub_core import TextRecord, TextStatistics
from ihub_retrieval import ranking


def known(documents=100, lengths=(2.0, 20.0, 5.0), **holders):
    return TextStatistics(documents, lengths, holders)


def test_rarity_is_bm25s():
    assert ranking.rarity(1, 100) == math.log(1 + 99.5 / 1.5)
    assert ranking.rarity(100, 100) > 0 and ranking.rarity(0, 0) > 0
    assert ranking.rarity(1, 100) > ranking.rarity(10, 100) > ranking.rarity(90, 100)
    assert ranking.rarity(500, 100) == ranking.rarity(100, 100)  # a stale count cannot make a weight negative


def test_a_word_counts_most_in_a_name_then_an_example_then_the_body():
    stats = known(licens=10)
    body = " ".join(["word"] * 19)
    named = ranking.score({"licens": 1}, [TextRecord("a", "licens", body + " other", "")], stats)["a"]
    example = ranking.score({"licens": 1}, [TextRecord("a", "other", body + " other", "licens four word here now")], stats)["a"]
    said = ranking.score({"licens": 1}, [TextRecord("a", "other", body + " licens", "")], stats)["a"]
    assert named > example > said > 0


def test_a_long_name_counts_as_a_short_one_and_a_long_body_counts_less():
    stats = known(licens=10)
    short = ranking.score({"licens": 1}, [TextRecord("a", "licens")], stats)["a"]
    long = ranking.score({"licens": 1}, [TextRecord("a", "licens " + " ".join(["x"] * 30))], stats)["a"]
    assert short == long
    brief = ranking.score({"licens": 1}, [TextRecord("a", "", "licens word")], stats)["a"]
    wordy = ranking.score({"licens": 1}, [TextRecord("a", "", "licens " + " ".join(["x"] * 400))], stats)["a"]
    assert brief > wordy


def test_a_second_occurrence_adds_less_than_the_first():
    stats = known(licens=10)
    one = ranking.score({"licens": 1}, [TextRecord("a", "", "licens x x x")], stats)["a"]
    two = ranking.score({"licens": 1}, [TextRecord("a", "", "licens licens x x")], stats)["a"]
    assert one < two < 2 * one


def test_a_rare_word_outweighs_a_common_one_and_a_factor_scales_a_word():
    stats = known(dormant=1, licens=60)
    records = [TextRecord("rare", "", "dormant x x x"), TextRecord("common", "", "licens x x x")]
    found = ranking.score({"dormant": 1, "licens": 1}, records, stats)
    assert found["rare"] > found["common"]
    assert ranking.score({"dormant": 0.5}, records, stats)["rare"] == 0.5 * ranking.score({"dormant": 1}, records, stats)["rare"]


def test_a_record_without_a_word_of_the_question_has_no_score():
    assert ranking.score({"licens": 1}, [TextRecord("a", "other", "words here")], known(licens=1)) == {}


def test_statistics_count_records_and_lengths():
    records = [TextRecord("a", "licens id", "the licens of a produc"), TextRecord("b", "produc", "name", "which produc")]
    found = ranking.statistics(records, ["licens", "produc", "absent"])
    assert found.documents == 2 and found.lengths == (1.5, 3.0, 2.0)  # over the records that have the field
    assert found.holders == {"licens": 1, "produc": 2, "absent": 0}
    assert ranking.statistics([], ["x"]) == TextStatistics(0, (0.0, 0.0, 0.0), {"x": 0})
