"""Which dataset answers a question: retrieval rank decides, a name in the question breaks ties."""
import pytest

from ihub_semantic import routing, store
from ihub_semantic.model import Model
from ihub_semantic.runtime import ask

DOMAIN = "routing"


def dataset(name, label):
    return {"name": name, "label": label, "domain": DOMAIN, "source": name.upper(), "row_meaning": "",
            "primary_key": [], "fields": [{"name": "code", "label": "Code", "expression": {"sql": "CODE"}}]}


def model(identifier=None):
    m = Model({"domain": {DOMAIN: {"name": DOMAIN, "label": "Routing", **(
                   {"identifier_default": {"field": identifier, "pattern": r"X\d+"}} if identifier else {})}},
               "dataset": {"orders": dataset("orders", "Orders"), "shipments": dataset("shipments", "Shipments")}}, 1)
    return m


def scored(monkeypatch, **lexical):
    hits = [{"ref": f"dataset:{name}", "label": name.title(), "lexical_score": score, "vector_score": 0.0}
            for name, score in lexical.items()]
    monkeypatch.setattr(routing, "search", lambda *a, **k: {"hits": hits, "mode": "lexical", "warnings": []})


def test_rank_decides_even_when_the_question_names_another_dataset(monkeypatch):
    scored(monkeypatch, orders=10.0, shipments=8.0)
    ranking = routing.rank_datasets("shipments that are late", model(), DOMAIN)
    assert ranking["dataset"]["name"] == "orders" and not ranking["fallback"]
    assert [c["ref"] for c in ranking["candidates"]] == ["dataset:orders", "dataset:shipments"]
    assert ranking["candidates"][1]["named"] and not ranking["candidates"][1]["tied"]


def test_a_name_breaks_a_tie_within_the_margin(monkeypatch):
    scored(monkeypatch, orders=10.0, shipments=9.2)
    ranking = routing.rank_datasets("shipments that are late", model(), DOMAIN)
    assert ranking["dataset"]["name"] == "shipments"
    assert all(c["tied"] for c in ranking["candidates"]) and "names it" in ranking["reason"]
    # Without a name the better score wins the tie.
    assert routing.rank_datasets("late ones", model(), DOMAIN)["dataset"]["name"] == "orders"


@pytest.mark.parametrize("question,identifier,expected", [
    ("shipments please", None, "shipments"),
    ("anything X12", "shipments.code", "shipments"),
    ("anything", None, "orders"),
])
def test_nothing_matched_falls_back_with_a_note(monkeypatch, question, identifier, expected):
    scored(monkeypatch)
    ranking = routing.rank_datasets(question, model(identifier), DOMAIN)
    assert ranking["fallback"] and ranking["dataset"]["name"] == expected
    assert ranking["reason"].startswith("No catalog text matched")


def test_seeded_questions_route_by_rank():
    published = store.published_model()

    def chosen(question):
        return routing.rank_datasets(question, published, "producer_licensing", dense=False)["dataset"]["name"]
    # "license" names Licenses, but the product line card is the clearly better match.
    assert chosen("Which product lines does license L1 cover?") == "license_product_lines"
    assert chosen("How many producers by home state") == "producers"
    assert chosen("licenses with a termination date between 1st September 2025 and 31st December 2025") == "licenses"


def test_every_planned_answer_says_how_it_was_routed():
    answer = ask("How many licenses by state", store.published_model(), "producer_licensing")
    assert answer["routing"]["decision"] == "dataset" and answer["routing"]["chosen"] == "dataset:licenses"
    assert answer["routing"]["candidates"][0]["chosen"] and answer["routing"]["reason"]
