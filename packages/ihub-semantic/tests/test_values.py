"""The value words a question names are found by lookup, whatever the number of mappings and values."""
from ihub_semantic import values
from ihub_semantic.model import Model


def mapping(name, rows):
    return {"name": name, "domain": "d", "label": name.title(), "description": "",
            "values": [{"value": code, "label": label, "description": "", "synonyms": list(synonyms)}
                       for code, label, *synonyms in rows]}


def dataset(name, fields):
    return {"name": name, "label": name.title(), "domain": "d", "source": name.upper(), "row_meaning": "",
            "primary_key": ["id"], "fields": [{"name": "id", "label": "Id", "expression": {"sql": "ID"}}] + [
                {"name": f, "label": f.title(), "expression": {"sql": f.upper()}, "value_mapping": m}
                for f, m in fields.items()]}


STATUS = mapping("status", [("A", "Active", "in force", "currently selling"), ("T", "Terminated", "termed"),
                            ("TX", "Terminated", "cancelled"), ("P", "Pending")])
STATES = mapping("states", [("NY", "New York"), ("OH", "Ohio"), ("YK", "York")])
LINES = mapping("lines", [("AH", "Accident & Health", "accident and health", "a&h"), ("PC", "Property & Casualty", "p&c"),
                          ("NA", "(none)")])


def catalog():
    licenses = dataset("licenses", {"status": "status", "state": "states", "home_state": "states"})
    products = dataset("products", {"line": "lines"})
    covers = {"name": "covers", "domain": "d", "label": "Covers", "from": "products", "to": "licenses", "from_columns": ["id"],
              "to_columns": ["id"], "cardinality": "many_to_one"}
    return Model({"domain": {"d": {"name": "d", "label": "D"}}, "relationship": {"covers": covers},
                  "dataset": {"licenses": licenses, "products": products},
                  "value_mapping": {m["name"]: m for m in (STATUS, STATES, LINES)}}, 1)


def bound(question, model=None, base="licenses"):
    model = model or catalog()
    return [(scope, field, codes, negated) for scope, field, codes, _, negated, _ in
            values.bind(question, model, model.dataset(base), [])]


def test_labels_synonyms_and_codes_resolve_to_stored_codes():
    assert bound("termed licenses") == [(None, "status", ["T", "TX"], False)]  # a label's synonyms stand for all its codes
    assert bound("licenses that are CURRENTLY  selling") == [(None, "status", ["A"], False)]  # any case, any spacing
    assert bound("licenses with status TX") == [(None, "status", ["TX"], False)]  # a code stands for itself
    assert bound("licenses with status tx") == []  # and is matched as written
    assert bound("a pending license in ohio") == [(None, "status", ["P"], False), (None, "state", ["OH"], False)]
    matches = list(values.bind("termed", catalog(), catalog().dataset("licenses"), []))
    assert matches[0][3] == ["T", "TX"] and matches[0][5] == '"termed" → Terminated (T, TX)'


def test_the_longest_phrase_wins_and_a_part_of_the_question_is_read_once():
    assert bound("licenses in New York") == [(None, "state", ["NY"], False)]  # not York as well
    assert bound("licenses in York and New York") == [(None, "state", ["NY"], False), (None, "state", ["YK"], False)]
    # Two fields share the mapping: the first field of the dataset takes the phrase.
    assert bound("Ohio") == [(None, "state", ["OH"], False)]
    consumed = [(0, 4)]
    assert list(values.bind("Ohio licenses", catalog(), catalog().dataset("licenses"), consumed)) == []


def test_a_phrase_matches_whole_words_only():
    assert bound("the terminator") == [] and bound("pendings") == []
    assert bound("licenses for P&C", base="products") == [(None, "line", ["PC"], False)]
    assert bound("licenses for P&Co", base="products") == []
    assert bound("accident and health", base="products") == [(None, "line", ["AH"], False)]
    assert bound("Accident & Health products", base="products") == [(None, "line", ["AH"], False)]
    assert bound("line is (none) here", base="products") == [(None, "line", ["NA"], False)]
    assert bound("there is none here", base="products") == []


def test_values_of_a_related_dataset_are_bound_across_the_relationship_and_negation_is_read():
    assert bound("termed licenses with a&h") == [(None, "status", ["T", "TX"], False), ("covers", "line", ["AH"], False)]
    assert bound("licenses not termed") == [(None, "status", ["T", "TX"], True)]
    assert bound("licenses without p&c") == [("covers", "line", ["PC"], True)]
    # A dataset that cannot filter on the value is not given it.
    assert bound("termed and a&h", base="products") == [("covers", "status", ["T", "TX"], False), (None, "line", ["AH"], False)]
    alone = catalog()
    alone.elements["relationship"].clear()
    assert bound("termed and a&h", alone, "products") == [(None, "line", ["AH"], False)]


def test_a_plan_value_is_resolved_against_one_mapping():
    lexicon = values.lexicon(catalog())
    assert lexicon.resolve("status", "terminated") == ("Terminated", ["T", "TX"])
    assert lexicon.resolve("status", "Currently Selling") == ("Active", ["A"])
    assert lexicon.resolve("status", "tx") == ("Terminated", ["TX"])  # one code in another case
    assert lexicon.resolve("status", "TX") is None and lexicon.is_code("status", "TX")  # already a stored code
    assert lexicon.resolve("status", "revoked") is None and not lexicon.is_code("status", "revoked")
    assert lexicon.resolve("states", "termed") is None and lexicon.resolve("unknown", "termed") is None
    assert lexicon.fields["states"] == [("licenses", "state"), ("licenses", "home_state")]


def test_a_phrase_that_names_two_labels_of_a_mapping_is_reported():
    model = catalog()
    model.put("value_mapping", "status", mapping("status", [("A", "Active", "open"), ("P", "Pending", "Open")]))
    assert values.lexicon(model).ambiguous == {"status": [("open", ["Active", "Pending"])]}
    assert values.lexicon(catalog()).ambiguous == {}


class Counted(dict):
    reads = 0

    def get(self, key, default=None):
        Counted.reads += 1
        return super().get(key, default)


def test_finding_values_reads_the_index_by_the_words_of_the_question():
    model = catalog()
    model.put("value_mapping", "products", mapping("products", [(f"C{i:05d}", f"Product line {i:05d}", f"plan {i:05d}")
                                                                for i in range(5000)]))
    model.dataset("licenses")["fields"].append({"name": "product", "label": "Product", "expression": {"sql": "P"},
                                               "value_mapping": "products"})
    lexicon = values.Lexicon(model)
    lexicon._phrases, lexicon._codes = Counted(lexicon._phrases), Counted(lexicon._codes)
    question = "termed licenses in New York with plan 04321 or product line 00017 and code C00003"
    found = {(item.entry.mapping, item.entry.literals) for item in lexicon.found(question)}
    assert found == {("status", ("T", "TX")), ("states", ("NY",)), ("states", ("YK",)), ("products", ("C04321",)),
                     ("products", ("C00017",)), ("products", ("C00003",))}
    # Two lookups for each word and phrase length tried: nothing is read for each of the 10,000 phrases.
    assert Counted.reads <= 2 * len(question.split()) * 3
    assert sorted(bound(question, model))[:4] == [(None, "product", ["C00003"], False), (None, "product", ["C00017"], False),
                                                  (None, "product", ["C04321"], False), (None, "state", ["NY"], False)]


def test_validation_says_when_a_mapping_is_unused_or_a_phrase_names_two_labels():
    from ihub_semantic.models import normalize
    from ihub_semantic.validation import validate_structure

    model = catalog()
    model.put("value_mapping", "spare", mapping("spare", [("X", "Extra")]))
    model.put("value_mapping", "tiers", mapping("tiers", [("G", "Gold", "top"), ("P", "Platinum", "top", "best")]))
    model.dataset("products")["fields"].append({"name": "tier", "label": "Tier", "expression": {"sql": "TIER"},
                                                "value_mapping": "tiers"})
    model = Model({kind: {name: normalize(kind, body) for name, body in items.items()}
                   for kind, items in model.elements.items()}, 1)
    said = [(i["level"], i["element"], i["message"]) for i in validate_structure(model, physical=False) if i["check"] == "values"]
    assert said == [
        ("warning", "value_mapping:spare", "No field uses value mapping “Spare”, so no question can use it. Attach it to a field."),
        ("warning", "value_mapping:tiers", "“top” names Gold and Platinum. A question that says it is answered with Gold.")]
    assert bound("top products", model, "products") == [(None, "tier", ["G"], False)]
