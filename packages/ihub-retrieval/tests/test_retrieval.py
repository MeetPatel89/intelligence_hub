import math

import pytest

from ihub_core import (Collection, InvalidRequestError, UnavailableError, VectorHit, VectorRecord)
from ihub_core.testing import FakeEmbedder
from ihub_retrieval import (PENDING_WARNING, Corpus, Document, Scope, collection_name, index_documents,
                            lexical_scores, missing, prune, reciprocal_rank_fusion, search, terms)
from ihub_retrieval import STOP_WORDS, _best, spelled
from ihub_retrieval.words import match

DOCS = [Document("b", "Field", "policy records"), Document("a", "Policy", "policy policy")]


class Store:
    """The smallest VectorStore: this package's tests run without ihub-vectorstore installed."""

    def __init__(self):
        self.collections, self.writes, self.asked = {}, 0, []

    def ensure_collection(self, name, dimensions, metric, embedding_model):
        spec = Collection(name, dimensions, metric, embedding_model)
        assert self.collections.setdefault(name, (spec, {}))[0] == spec
        return spec

    def upsert(self, name, records):
        self.writes += 1
        self.collections[name][1].update({r.id: r for r in records})

    def delete(self, name, ids):
        for key in ids:
            self.collections[name][1].pop(key, None)

    def get(self, name, ids=None):
        records = self.collections[name][1]
        return [records[k] for k in (sorted(records) if ids is None else ids) if k in records]

    def ids(self, name):
        self.asked.append(("ids", len(self.collections[name][1])))
        return sorted(self.collections[name][1])

    def has(self, name, ids):
        self.asked.append(("has", len(ids)))
        return {key for key in ids if key in self.collections[name][1]}

    def count(self, name):
        return len(self.collections[name][1])

    def query(self, name, vector, k, where=None, ids=None):
        def cosine(left, right):
            return sum(x * y for x, y in zip(left, right)) / (math.hypot(*left) * math.hypot(*right))
        records = self.collections[name][1]
        self.asked.append(("query", k, None if ids is None else len(ids)))
        hits = [VectorHit(r.id, cosine(vector, r.vector), {}) for r in records.values() if ids is None or r.id in ids]
        return sorted(hits, key=lambda h: (-h.score, h.id))[:k]


def vectors(store, embedder, namespace="default"):
    return store.collections[collection_name(namespace, embedder.model_id)][1]


def test_lexical_weighting_and_fusion():
    result = search(DOCS, "policies policy")
    assert [h.id for h in result.hits] == ["a", "b"]
    assert result.mode == "lexical" and search(DOCS, "the").hits == ()
    scores = reciprocal_rank_fusion({"b": 1, "a": 1}, {"b": .9})
    assert scores["b"] > scores["a"]
    assert reciprocal_rank_fusion({"a": 1}, {"b": 1}, weights=[1, .5])["a"] > reciprocal_rank_fusion({"b": 1})["b"] / 2
    assert collection_name("scope", "v1") != collection_name("scope", "v2")


def test_vectors_are_keyed_by_text_so_equal_text_is_embedded_once():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    twins = [Document("published:x", "X", "same text"), Document("draft:x", "X", "same text")]
    result = index_documents(twins + DOCS, embedder=embedder, store=store, namespace="default")
    assert (result.documents, result.embedded, result.present) == (3, 3, 0)
    assert embedder.calls == [(("same text", "policy records", "policy policy"), "document")]
    assert set(vectors(store, embedder)) == {d.fingerprint for d in twins + DOCS}
    again = index_documents(DOCS, embedder=embedder, store=store, namespace="default")
    assert (again.embedded, again.present) == (0, 2) and len(embedder.calls) == 1


def test_a_changed_text_adds_a_vector_beside_the_old_one_until_pruned():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    published = Document("dataset:x", "X", "old description")
    draft = Document("dataset:x", "X", "new description")
    index_documents([published], embedder=embedder, store=store, namespace="default")
    index_documents([draft], embedder=embedder, store=store, namespace="default")
    assert set(vectors(store, embedder)) == {published.fingerprint, draft.fingerprint}
    assert prune({draft.fingerprint}, embedder=embedder, store=store, namespace="default") == 1
    assert set(vectors(store, embedder)) == {draft.fingerprint}
    assert prune(set(), embedder=FakeEmbedder(lambda _: (1,), model_id="unused"), store=store, namespace="default") == 0


def test_hybrid_scores_each_visible_document_by_its_text_and_reuses_the_query_vector():
    store = Store()
    embedder = FakeEmbedder(lambda text: (1, 0), max_batch_size=1)
    stranger = Document("other-draft:z", "Z", "policy text another draft wrote")
    index_documents([stranger], embedder=embedder, store=store, namespace="default")
    result = search(DOCS, "unrelated", embedder=embedder, store=store)
    assert result.mode == "hybrid" and [h.id for h in result.hits] == ["a", "b"]
    assert [purpose for _, purpose in embedder.calls] == ["document", "query", "document", "document"]
    assert all(h.vector_score == pytest.approx(1) for h in result.hits)  # Not the stranger's vector.
    calls = len(embedder.calls)
    assert search(DOCS, "unrelated", embedder=embedder, store=store).mode == "hybrid"
    assert len(embedder.calls) == calls  # The same question and texts: nothing to embed.


def test_a_bounded_search_leaves_bulk_indexing_to_the_indexer():
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0))
    index_documents(DOCS[:1], embedder=embedder, store=store, namespace="default")
    many = DOCS + [Document(f"d{i}", "Policy", f"policy {i}") for i in range(5)]
    result = search(many, "policy", embedder=embedder, store=store, inline=2)
    assert result.warnings == (PENDING_WARNING,) and result.mode == "hybrid"
    assert [len(texts) for texts, purpose in embedder.calls if purpose == "document"] == [1]
    assert {h.id for h in result.hits if h.vector_score} == {"b"}
    few = search(many[:3], "policy", embedder=embedder, store=store, inline=2)
    assert few.warnings == () and all(h.vector_score for h in few.hits)
    assert len(missing(many, embedder=embedder, store=store, namespace="default")) == 4


def test_an_anchor_ranks_documents_like_it():
    store = Store()
    encode = {"licenses card": (1, 0), "lines card": (.9, .1), "agency card": (0, 1), "people card": (.1, .9)}
    docs = [Document(text.split()[0], text.title(), text) for text in encode]
    embedder = FakeEmbedder(lambda text: encode.get(text, (.5, .5)))
    plain = {h.id: h.score for h in search(docs, "card", embedder=embedder, store=store, limit=4).hits}
    anchored = search(docs, "card", embedder=embedder, store=store, limit=4, anchor="licenses").hits
    assert anchored[0].id == "lines" and anchored[0].score > plain["lines"]
    assert next(h.score for h in anchored if h.id == "people") == pytest.approx(plain["people"])
    # Without vectors, words of the anchor's label stand in for its vector.
    labelled = [Document("licenses", "Licenses", "licenses card"), Document("agency", "Agency", "agency card"),
                Document("lines", "License lines", "license lines card")]
    assert search(labelled, "card", limit=3, anchor="licenses").hits[0].id == "lines"


def test_partial_failure_keeps_completed_batches_and_answers_with_words(caplog):
    store = Store()

    def encode(text):
        if text == DOCS[1].text:
            raise UnavailableError("private detail")
        return (1,)

    with caplog.at_level("WARNING", logger="ihub_retrieval"):
        result = search(DOCS, "policy", embedder=FakeEmbedder(encode, max_batch_size=1), store=store)
    assert store.writes == 1 and store.count(next(iter(store.collections))) == 1
    assert result.mode == "lexical" and result.hits[0].id == "a"
    # The caller learns the error type; the provider's message stays in the operational log.
    assert result.warnings == ("Embedding retrieval unavailable (UnavailableError); used lexical search.",)
    assert "private detail" not in repr(result)
    assert "Dense retrieval failed" in caplog.text
    with pytest.raises(ValueError):
        search(DOCS * 2, "duplicate")


def test_a_text_the_provider_refuses_is_skipped_without_blocking_the_rest():
    store = Store()
    docs = [Document(str(i), "D", f"text {i}") for i in range(6)]

    class Picky(FakeEmbedder):
        def embed(self, texts, *, purpose="document"):
            if "text 3" in texts:
                self.calls.append((tuple(texts), purpose))
                raise InvalidRequestError("too long")
            return super().embed(texts, purpose=purpose)

    embedder = Picky(lambda _: (1, 0))
    result = index_documents(docs, embedder=embedder, store=store, namespace="default")
    assert result.embedded == 5 and result.skipped == [docs[3].fingerprint]
    again = index_documents(docs, embedder=embedder, store=store, namespace="default", skip=set(result.skipped))
    assert again.embedded == 0 and again.skipped == []


def test_indexing_stops_between_batches_and_writes_what_it_has():
    store, embedder = Store(), FakeEmbedder(lambda _: (1,), max_batch_size=1)
    seen = []
    result = index_documents(DOCS + [Document("c", "C", "third")], embedder=embedder, store=store,
                             namespace="default", on_progress=seen.append, should_stop=lambda: len(seen) >= 2)
    assert result.embedded == 2 and store.writes == 1


def test_long_texts_are_cut_for_the_provider_but_keyed_by_their_full_text():
    store, embedder = Store(), FakeEmbedder(lambda _: (1,))
    long = Document("t", "T", "x" * 20000)
    index_documents([long], embedder=embedder, store=store, namespace="default")
    assert len(embedder.calls[0][0][0]) == 8000
    assert set(vectors(store, embedder)) == {long.fingerprint}
    assert isinstance(next(iter(vectors(store, embedder).values())), VectorRecord)


def test_batches_are_bounded_by_count_and_size():
    from ihub_retrieval import INDEX_BATCH_CHARS
    store, embedder = Store(), FakeEmbedder(lambda _: (1,), max_batch_size=4)
    docs = [Document(str(i), "D", f"text {i}") for i in range(10)]
    index_documents(docs, embedder=embedder, store=store, namespace="default")
    assert [len(texts) for texts, _ in embedder.calls] == [4, 4, 2]
    big = [Document(f"b{i}", "B", f"{i}" + "x" * 7999) for i in range(INDEX_BATCH_CHARS // 8000 + 1)]
    wide = FakeEmbedder(lambda _: (1,), model_id="wide", max_batch_size=2048)
    index_documents(big, embedder=wide, store=store, namespace="default")
    assert [len(texts) for texts, _ in wide.calls] == [INDEX_BATCH_CHARS // 8000, 1]


def test_words_are_read_as_the_index_reads_them_and_stop_words_are_left_out_of_what_is_asked():
    assert terms("Policies of the party_id") == {"polici", "parti", "id"}
    assert terms("Policies of the party_id", stop=False) == {"polici", "of", "the", "parti", "id"}
    assert terms("État") == terms("etat") and terms("Licenses") == terms("license") == terms("licensing")
    assert terms("How many are there? Show me the list.") == frozenset()
    assert {"how", "are", "there", "which", "many", "show", "ones"} <= STOP_WORDS and "license" not in STOP_WORDS
    assert spelled("Which licensed producers hold Licenses?") == {"licens": "licensed", "produc": "producers", "hold": "hold"}
    docs = [Document("lines", "License product lines", "Rows are distinct combinations. How many lines there are."),
            Document("licenses", "Licenses", "A permit to sell. Status: active, dormant."),
            *(Document(f"other{i}", "Producer", f"A person or agency {i}") for i in range(6))]
    # The words a question is asked with find nothing, so they cannot outvote the words it is about.
    assert search(docs, "How many are there?").hits == ()
    assert [h.id for h in search(docs, "How many dormant ones are there?").hits] == ["licenses"]
    # A stop word is still indexed: it is what is asked that leaves it out.
    assert lexical_scores(docs, "distinct")["lines"] > 0 and Corpus(docs).ranked('"are"') != []


def test_a_word_counts_by_where_a_document_holds_it():
    docs = [Document("name", "x", "one", parts=("premium", "what it says here", "")),
            Document("body", "x", "two", parts=("other", "premium it says here", "")),
            Document("example", "x", "three", parts=("other", "what it says here", "premium")),
            *(Document(f"d{i}", "x", f"text {i}", parts=("other", "what it says here", "")) for i in range(8))]
    scores = lexical_scores(docs, "premiums")
    assert scores.keys() == {"name", "body", "example"}
    assert scores["name"] > scores["example"] > scores["body"] > 0
    # Left out, the label is what the document is called and the text what it says.
    plain = lexical_scores([Document("a", "Premium", "amount"), Document("b", "Amount", "premium"),
                            *(Document(f"d{i}", "x", "y") for i in range(8))], "premium")
    assert plain["a"] > plain["b"] > 0


def test_the_index_ranks_what_a_scope_may_see_with_the_corpus_own_weights():
    import random
    rng = random.Random(5)
    words = ["policy", "policies", "license", "status", "agency", "party", "id", "code", "date", "the", "of",
             "contract", "holder", "premium", "claim_number", "Line-Of-Business", "état", "rows"]
    docs = [Document(f"d{i:03d}", " ".join(rng.choices(words, k=rng.randint(1, 3))),
                     " ".join(rng.choices(words, k=rng.randint(0, 40)))) for i in range(300)]
    corpus = Corpus(docs)
    for query in ["policy", "license status", "claim number of the party", "ID", "état line business", "nothing"]:
        found = lexical_scores(corpus, query)
        assert found == lexical_scores(docs, query)  # a list is indexed as a corpus is
        assert found.keys() == {d.id for d in docs if terms(query) & (terms(d.label) | terms(d.text))}
        assert all(score > 0 for score in found.values())
    # Marks decide which documents a search returns. A document's score is the one its corpus gives it.
    first, second = Corpus(docs[:120]), Corpus(docs[120:])
    marks = [bytes(rng.random() < .6 for _ in part.ids) for part in (first, second)]
    seen = {d.id for part, mark in ((docs[:120], marks[0]), (docs[120:], marks[1])) for d, m in zip(part, mark) if m}
    scope = Scope((first, marks[0]), (second, marks[1]))
    assert scope.size == len(seen)
    for query in ["policy status", "agency contract date", "premium"]:
        whole = {**lexical_scores(first, query), **lexical_scores(second, query)}
        expected = lexical_scores(scope, query)
        assert expected == {key: score for key, score in whole.items() if key in seen} and len(expected) > 20
        ranked = sorted(expected, key=lambda k: (-expected[k], k))[:10]
        hits = search(scope, query, limit=10).hits
        assert [h.id for h in hits] == ranked and [h.lexical_score for h in hits] == [expected[k] for k in ranked]
        assert list(_best(scope, match(query), 10)) == ranked
    with pytest.raises(ValueError):
        Corpus(docs[:2] + docs[:1])
    with pytest.raises(ValueError):
        Scope((first, b"\x01"))


def test_searches_of_one_corpus_run_side_by_side_on_a_few_connections():
    from concurrent.futures import ThreadPoolExecutor
    import ihub_retrieval
    docs = [Document(f"d{i:03d}", "Doc", f"policy {'status ' * (i % 7)} number {i}") for i in range(400)]
    corpus = Corpus(docs)
    expected = [h.id for h in search(corpus, "policy status", limit=20).hits]
    with ThreadPoolExecutor(16) as pool:
        found = list(pool.map(lambda _: [h.id for h in search(corpus, "policy status", limit=20).hits], range(200)))
    assert all(ids == expected for ids in found)
    assert 1 <= len(corpus._connections) <= ihub_retrieval.READERS


def test_a_search_asks_the_store_for_the_nearest_texts_not_for_every_vector():
    import random
    rng = random.Random(3)
    store = Store()
    docs = [Document(f"d{i:04d}", f"Doc {i}", f"text number {i}") for i in range(3000)]
    vector = {d.text: (rng.uniform(.1, 1), rng.uniform(.1, 1), rng.uniform(.1, 1)) for d in docs}
    embedder = FakeEmbedder(lambda text: vector.get(text, (1, .5, .2)), max_batch_size=4096)
    index_documents(docs, embedder=embedder, store=store, namespace="default")
    corpus = Corpus(docs)
    everything, few = Scope(corpus), Scope((corpus, bytes(i % 100 == 0 for i in range(3000))))

    def cosine(doc):
        left, right = (1, .5, .2), vector[doc.text]
        return sum(x * y for x, y in zip(left, right)) / (math.hypot(*left) * math.hypot(*right))

    for scope, visible in ((everything, docs), (few, docs[::100])):
        store.asked.clear()
        result = search(scope, "unrelated question", embedder=embedder, store=store, limit=5)
        expected = sorted(visible, key=lambda d: (-cosine(d), d.id))[:5]
        assert [h.id for h in result.hits] == [d.id for d in expected] and result.mode == "hybrid"
        assert [h.vector_score for h in result.hits] == pytest.approx([cosine(d) for d in expected])
        assert not [call for call in store.asked if call[0] == "ids"]  # the collection is never listed
        assert max(call[1] for call in store.asked if call[0] == "query") <= 400  # nor ranked whole
    # The whole corpus is ranked by the store as it is; a small share of it is ranked among its own texts.
    assert [call for call in store.asked if call[0] == "query"] == [("query", 200, 30)]
    # A scope that is most of the collection widens what it asks for until enough of the nearest are its own.
    most = Scope((corpus, bytes(i % 3 != 0 for i in range(3000))))
    store.asked.clear()
    result = search(most, "unrelated question", embedder=embedder, store=store, limit=5, window=300)
    assert [h.id for h in result.hits] == [d.id for d in sorted(
        (d for i, d in enumerate(docs) if i % 3), key=lambda d: (-cosine(d), d.id))[:5]]
    assert [call[1:] for call in store.asked if call[0] == "query"] == [(600, None)]


def test_a_kept_scope_asks_only_about_the_texts_it_found_without_a_vector(monkeypatch):
    import ihub_retrieval
    store, embedder = Store(), FakeEmbedder(lambda _: (1, 0), max_batch_size=64)
    docs = [Document(f"d{i}", "Policy", f"policy {i}") for i in range(40)]
    index_documents(docs[:30], embedder=embedder, store=store, namespace="default")
    scope = Scope(Corpus(docs))
    assert search(scope, "policy", embedder=embedder, store=store, inline=2).warnings == (PENDING_WARNING,)
    assert [call for call in store.asked if call[0] == "has"][-1] == ("has", 40)
    store.asked.clear()
    index_documents(docs[30:38], embedder=embedder, store=store, namespace="default")
    assert search(scope, "policy", embedder=embedder, store=store, inline=2).warnings == ()  # two left: embedded here
    asked = [call[1] for call in store.asked if call[0] == "has"]
    assert asked == [8, 10, 2, 2]  # the indexer's own, the ten absent, then the two embedded, before and after
    store.asked.clear()
    assert search(scope, "policy", embedder=embedder, store=store, inline=2).warnings == ()
    assert not [call for call in store.asked if call[0] == "has"]  # nothing was absent: nothing to ask
    # A collection that shrank (a reset, a prune) is asked about every text again.
    store.delete(collection_name("default", embedder.model_id), [docs[0].fingerprint, docs[1].fingerprint, docs[2].fingerprint])
    store.asked.clear()
    assert search(scope, "policy", embedder=embedder, store=store, inline=2).warnings == (PENDING_WARNING,)
    assert ("has", 40) in store.asked
    later = ihub_retrieval.time.monotonic() + ihub_retrieval.ABSENT_RECHECK_S + 1
    monkeypatch.setattr(ihub_retrieval.time, "monotonic", lambda: later)
    store.asked.clear()
    search(scope, "policy", embedder=embedder, store=store, inline=2)
    assert ("has", 40) in store.asked  # and after ABSENT_RECHECK_S, whatever the count says


def test_each_ranking_gives_the_fusion_its_best_window():
    docs = [Document(f"d{i:03d}", "Doc", "policy " * (i + 1)) for i in range(50)]
    full = search(docs, "policy", limit=50)
    assert [h.id for h in full.hits] == [f"d{i:03d}" for i in range(49, -1, -1)]
    narrow = search(docs, "policy", limit=50, window=10)
    assert [h.id for h in narrow.hits] == [f"d{i:03d}" for i in range(49, 39, -1)]
    assert [h.score for h in narrow.hits] == [h.score for h in full.hits[:10]]
