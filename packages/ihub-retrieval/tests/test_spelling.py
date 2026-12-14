"""A word the index does not hold is searched as the word it was meant to be, when one is spelt nearly the same."""
import pytest

from ihub_retrieval import CORRECTED, Document, Fts5Index, lexical_scores, search, spelling
from ihub_retrieval.analysis import stem


@pytest.mark.parametrize("written, meant", [
    ("licence", "licens"), ("licneses", "licens"), ("termniated", "termin"), ("termniating", "termin"),
    ("classiifcation", "classif"), ("proudcers", "produc"), ("jurisidction", "jurisdict"), ("conrtact", "contract"),
    ("pennslyvania", "pennsylvania"), ("interpertations", "interpret"), ("subimtted", "submit")])
def test_a_misspelt_word_is_one_of_the_words_spelt_like_it(written, meant):
    others = ["term", "class", "classifi", "product", "licensur", "interpol", "submiss", "zebra"]
    found = dict(spelling.alike(stem(written), written, [meant, *others]))
    assert meant in found and min(found, key=lambda term: (found[term], term)) == meant


def test_a_word_that_is_only_alike_is_not_a_misspelling():
    for written, other in [("thanks", "that"), ("termniated", "term"), ("coverage", "govern"), ("status", "station"),
                           ("dormant", "dormitori"), ("producer", "reduc"), ("licenses", "silenc")]:
        assert spelling.alike(stem(written), written, [other]) == [], (written, other)
    assert spelling.alike("contract", "contract", ["contract"]) == []  # the word itself is no correction


def test_two_words_one_edit_away_are_both_offered_and_spelling_cannot_tell_a_rare_word_from_a_slip():
    # The search takes the one more texts hold.
    assert spelling.alike(stem("conrtact"), "conrtact", ["contract", "contact"]) == [("contact", 1), ("contract", 1)]
    # The stated limit: a word no text holds, one edit from a word some text holds, is read as that word.
    assert spelling.alike(stem("policy"), "policy", ["polic"]) == [("polic", 1)]
    assert spelling.alike(stem("status"), "status", ["state"]) == [("state", 1)]  # `states` is one letter away


def test_short_words_and_codes_are_not_checked():
    assert not spelling.checked("ohi") and not spelling.checked("a2345678") and not spelling.checked("2024")
    assert spelling.checked("licenc") and spelling.allowed("licens") == 1 and spelling.allowed("jurisdict") == 2


DOCS = [Document("licenses", "Licenses", "Producer licenses as recorded in the licensing system"),
        Document("status", "License status", "Whether a license is active, pending or terminated"),
        Document("contracts", "Contracts", "Agency contracts and their termination dates"),
        Document("contacts", "People", "A person to reach at the agency"),
        *(Document(f"other{i}", f"Thing {i}", f"Something else entirely {i}") for i in range(8))]


def test_a_search_finds_what_a_misspelt_word_meant_and_says_what_it_searched():
    index = Fts5Index()
    right = search(DOCS, "terminated contracts", words=index)
    wrong = search(DOCS, "termniated conrtacts", words=index)
    assert [h.id for h in wrong.hits] == [h.id for h in right.hits] and right.hits[0].id == "contracts"
    assert wrong.corrections == (("termniated", "termin"), ("conrtacts", "contract")) and right.corrections == ()
    # A corrected word counts for less than the same word asked for.
    assert wrong.hits[0].lexical_score == pytest.approx(CORRECTED * right.hits[0].lexical_score)
    assert search(DOCS, "licence status", words=index).hits[0].id == "status"


def test_a_word_the_index_holds_is_never_replaced():
    index = Fts5Index()
    held = search(DOCS, "person", words=index)
    assert held.corrections == () and [h.id for h in held.hits] == ["contacts"]
    # `contract` is one edit from `contact`, but no text is asked about a contact that is not there.
    found = search(DOCS + [Document("contact", "Contact", "the contact of an agency")], "contact", words=Fts5Index())
    assert found.corrections == () and found.hits[0].id == "contact"


def test_a_word_only_an_unindexed_text_holds_is_known(monkeypatch):
    import ihub_retrieval
    index = Fts5Index()
    search(DOCS, "licenses", words=index)
    monkeypatch.setattr(ihub_retrieval, "INLINE_WORDS", 0)
    new = Document("zebras", "Zebra crossings", "A place to cross")
    found = search(DOCS + [new], "zebra", words=index, inline=4)  # read by the search, not yet in the index
    assert found.corrections == () and [h.id for h in found.hits] == ["zebras"]


def test_nothing_is_corrected_without_an_index_or_when_nothing_is_alike():
    assert lexical_scores(DOCS, "termniated") == {}
    index = Fts5Index()
    assert search(DOCS, "xylophone", words=index).hits == () and search(DOCS, "xylophone", words=index).corrections == ()


def test_only_the_first_few_unknown_words_of_a_question_are_looked_up():
    import ihub_retrieval
    asked = []

    class Counting(Fts5Index):
        def near(self, words, limit=16):
            asked.append(list(words))
            return super().near(words, limit)

    index = Counting()
    search(DOCS, "licenses", words=index)
    found = search(DOCS, "zebra giraffe hippopotamus crocodile termniated conrtacts", words=index)
    assert len(asked) == 1 and len(asked[0]) == ihub_retrieval.CORRECTED_WORDS == 4
    assert found.corrections == ()  # the two misspelt words came after the first four unknown ones
    assert search(DOCS, "zebra giraffe termniated conrtacts", words=index).corrections == (
        ("termniated", "termin"), ("conrtacts", "contract"))

