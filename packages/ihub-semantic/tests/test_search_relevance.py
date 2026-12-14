"""Search by words finds the card a question is about, however the question is written.

`ihub_semantic.evaluate_search` asks the labelled questions of `assets/search_cases.json` and the families it
derives from them. `BAR` is what word search reached when the set was written (13 December 2026, the in-memory
FTS5 index): a change to word search has to stay at or above it, family by family, and raises it when it
does better."""
import pytest

from ihub_semantic import evaluate_search

# family: (recall at five, mean reciprocal rank)
BAR = {
    "base": (0.981, 0.938),
    "typo": (0.885, 0.738),
    "plural": (0.981, 0.936),
    "british": (1.0, 1.0),
    "filler": (0.981, 0.938),
    "order": (0.980, 0.935),
    "capitals": (0.981, 0.936),
    "identifier": (0.622, 0.432),
    "column": (0.2, 0.04),
    "all": (0.882, 0.795),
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
