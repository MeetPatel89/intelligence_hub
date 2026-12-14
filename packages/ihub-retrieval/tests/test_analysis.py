"""Documents and questions are read into the same words, however a word is written."""
import pytest

from ihub_retrieval import analysis


@pytest.mark.parametrize("written", ["termination_date", "terminationDate", "TerminationDate", "TERMINATION_DATE",
                                     "termination date", "Termination-Date", "termination.date"])
def test_an_identifier_is_read_in_its_parts_however_it_is_written(written):
    assert analysis.asked(written) == ("termin", "date")


def test_a_document_also_holds_an_identifier_as_one_word():
    assert analysis.indexed("holder_key") == "holder key holderkey"
    assert analysis.indexed("holderKey") == "holder key holderkey"
    assert analysis.indexed("licenses.holder_key") == "licens holder key holderkey"
    assert "holderkey" in analysis.indexed("the holder_key column").split()
    assert analysis.asked("holderkey") == ("holderkey",)  # a question written as one word finds it


def test_letters_and_digits_part_only_into_words():
    assert analysis.asked("OpsOrder00003") == ("op", "order", "00003")
    assert analysis.asked("STR_0001") == ("str", "0001")
    assert analysis.asked("AH01") == ("ah", "01")
    assert analysis.asked("HTTPServer") == ("http", "server")
    for code in ("A2345678", "p53", "CYP2D6", "C0010674", "q3"):
        assert analysis.asked(code) == (code.lower(),)
    assert analysis.asked("revenue2024") == ("revenu", "2024")
    assert analysis.asked("LOAs") == ("loa",) and analysis.asked("userIDs") == ("user", "id")
    assert analysis.asked("URLsTable") == ("url", "tabl")


def test_inflections_share_a_stem():
    for words in (("license", "licenses", "licensed", "licensing"), ("terminated", "termination", "terminating"),
                  ("policy", "policies"), ("submission", "submissions")):
        assert len({analysis.stem(word) for word in words}) == 1, words
    assert analysis.stem("0042") == "0042" and analysis.stem("us") == "us"


def test_case_accents_and_unicode_forms_fold():
    assert analysis.asked("Café") == analysis.asked("CAFE") == analysis.asked("café") == ("cafe",)
    assert analysis.asked("ﬁnance") == analysis.asked("finance")  # a ligature
    assert analysis.asked("Straße") == ("strass",)
    assert analysis.asked("ДанныеКлиента") == analysis.asked("данные клиента")  # case parts a word in any script
    assert analysis.asked("日本語") == ("日本語",)


def test_a_possessive_is_dropped():
    assert analysis.asked("the producer's licenses") == analysis.asked("the producer’s licenses") == ("produc", "licens")


def test_stop_words_leave_a_question_and_stay_in_a_document():
    assert analysis.asked("How many dormant licenses are there?") == ("dormant", "licens")
    assert analysis.asked("Can you please show me the licenses") == ("licens",)
    assert analysis.indexed("How many are there") == "how mani are there"
    assert analysis.terms("how many are there") == frozenset()
    assert analysis.terms("how many are there", stop=False) == {"how", "mani", "are", "there"}


def test_spelled_gives_a_stem_the_word_it_was_written_as():
    assert analysis.spelled("Terminated licenses, termination") == {"termin": "terminated", "licens": "licenses"}


def test_indexed_text_is_words_and_single_spaces():
    text = analysis.indexed("  Rate — per\tunit (USD/kg), e.g. 12.5%\n“quoted” O'Brien  ")
    assert text == " ".join(text.split()) and all(part.isalnum() for part in text.split())


def test_a_word_is_cut_at_a_length_every_database_can_key():
    long = "x" * 600
    assert analysis.asked(long) == (long[:analysis.MAX_WORD],)
    assert analysis.indexed(f"{long} {long}_{long}") == " ".join([long[:64]] * 4)
    assert max(map(len, analysis.indexed("termination_date " + "ab_" * 300).split())) == 64


def test_reading_is_the_same_from_several_threads():
    from concurrent.futures import ThreadPoolExecutor
    words = [f"classification{n} submitting{n} licenses" for n in range(400)]
    expected = [analysis.indexed(word) for word in words]
    analysis._chunks.clear()
    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(analysis.indexed, words * 3)) == expected * 3
