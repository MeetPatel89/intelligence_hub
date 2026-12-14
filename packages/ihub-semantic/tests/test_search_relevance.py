"""Search by words finds the card a question is about, however the question is written.

`ihub_semantic.evaluate_search` asks the labelled questions of `assets/search_cases.json` and the families it
derives from them. `BAR` is what word search reaches: a change to word search has to stay at or above it,
family by family, and raises it when it does better. When the set was written (the in-memory FTS5 index with its
own Porter stemmer) it reached 0.882 and 0.795 over all cases, 0.622 and 0.432 on identifiers. British
spellings were then all first; one ("licence identifiers") is second until misspelt words are corrected."""
import pytest

from ihub_semantic import evaluate_search

# family: (recall at five, mean reciprocal rank)
BAR = {
    "base": (1.0, 0.941), "typo": (0.904, 0.797), "plural": (1.0, 0.939), "british": (1.0, 0.967),
    "filler": (1.0, 0.941), "order": (1.0, 0.938), "capitals": (1.0, 0.939), "identifier": (0.963, 0.713),
    "column": (1.0, 0.85), "all": (0.981, 0.877),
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
