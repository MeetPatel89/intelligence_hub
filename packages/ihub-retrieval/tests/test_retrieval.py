import math

import pytest

from ihub_core import (Collection, InvalidRequestError, UnavailableError, VectorHit, VectorRecord)
from ihub_core.testing import FakeEmbedder
import ihub_retrieval
from ihub_retrieval import (PENDING_WARNING, WORDS_PENDING_WARNING, Corpus, Document, Fts5Index, Scope, asked,
                            collection_name, index_documents, lexical_scores, missing, prune, ranking, record,
                            reciprocal_rank_fusion, search, terms)
from ihub_retrieval import STOP_WORDS, spelled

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
    assert lexical_scores(docs, "distinct")["lines"] > 0 and "are" in record(docs[0]).body.split()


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


def _random_documents(count=300, seed=5):
    import random
    rng = random.Random(seed)
    words = ["policy", "policies", "license", "status", "agency", "party", "id", "code", "date", "the", "of",
             "contract", "holder", "premium", "claim_number", "Line-Of-Business", "état", "rows"]
    return rng, [Document(f"d{i:03d}", " ".join(rng.choices(words, k=rng.randint(1, 3))),
                          " ".join(rng.choices(words, k=rng.randint(0, 40)))) for i in range(count)]


def test_without_an_index_a_scope_is_read_and_ranked_by_what_it_holds():
    rng, docs = _random_documents()
    corpus = Corpus(docs)
    for query in ["policy", "license status", "claim number of the party", "ID", "état line business", "nothing"]:
        found = lexical_scores(corpus, query)
        assert found == lexical_scores(docs, query)  # a list is read as a corpus is
        assert found.keys() == {d.id for d in docs if terms(query) & (terms(d.label) | terms(d.text))}
        assert all(score > 0 for score in found.values())
    # Marks decide which documents a search sees. How rare a word is, is counted over those.
    first, second = Corpus(docs[:120]), Corpus(docs[120:])
    marks = [bytes(rng.random() < .6 for _ in part.ids) for part in (first, second)]
    seen = [d for part, mark in ((docs[:120], marks[0]), (docs[120:], marks[1])) for d, m in zip(part, mark) if m]
    scope = Scope((first, marks[0]), (second, marks[1]))
    assert scope.size == len(seen)
    for query in ["policy status", "agency contract date", "premium"]:
        expected = lexical_scores(scope, query)
        assert expected == lexical_scores(seen, query) and len(expected) > 20
        ranked = sorted(expected, key=lambda k: (-expected[k], k))[:10]
        hits = search(scope, query, limit=10).hits
        assert [h.id for h in hits] == ranked and [h.lexical_score for h in hits] == [expected[k] for k in ranked]
    with pytest.raises(ValueError):
        Corpus(docs[:2] + docs[:1])
    with pytest.raises(ValueError):
        Scope((first, b"\x01"))


def _exact(docs, query, index):
    """Every matching document's score, with the index's statistics."""
    words = dict.fromkeys(asked(query), 1.0)
    by_key = ranking.score(words, [record(d) for d in docs], index.statistics(list(words)))
    return {d.id: by_key[d.word_key] for d in docs if d.word_key in by_key}


def test_a_word_index_offers_each_word_s_texts_and_the_scores_are_bm25f():
    rng, docs = _random_documents()
    index, corpus = Fts5Index(), Corpus(docs)
    assert index.count() == 0
    found = lexical_scores(corpus, "claim number", index)  # the first search writes what the index lacks
    assert index.count() == len({d.word_key for d in docs}) and set(index.ids()) == {d.word_key for d in docs}
    # A word fewer texts hold than the index offers brings every one of them.
    assert index.statistics(["claim"]).holders["claim"] < ihub_retrieval.WORD_CANDIDATES
    assert found == pytest.approx(_exact(docs, "claim number", index)) and len(found) > 20
    # A scope sees its own documents; a word weighs what the whole index says it does.
    marks = bytes(rng.random() < .5 for _ in docs)
    seen = [d for d, mark in zip(docs, marks) if mark]
    scoped = lexical_scores(Scope((corpus, marks)), "claim number", index)
    assert scoped == pytest.approx({key: score for key, score in found.items() if key in {d.id for d in seen}})
    few = Scope((corpus, bytes(i < 40 for i in range(len(docs)))))  # a small scope is given to the index
    assert lexical_scores(few, "policy status", index) == pytest.approx(_exact(docs[:40], "policy status", index))
    # The same documents again add nothing, and another list of the same texts shares what is held.
    lexical_scores([Document(f"copy-{d.id}", d.label, d.text) for d in docs], "premium", index)
    assert index.count() == len({d.word_key for d in docs})


def test_a_word_most_texts_hold_is_cut_to_the_index_s_best_and_a_rare_one_still_brings_its_own(monkeypatch):
    docs = [Document(f"d{i:03d}", f"Doc {i}", f"policy {'status ' * (i % 7)} number {i}") for i in range(400)]
    docs.append(Document("rare", "Reinsurance treaty", "policy of another kind"))
    index, corpus = Fts5Index(), Corpus(docs)
    monkeypatch.setattr(ihub_retrieval, "WORD_CANDIDATES", 25)
    found = lexical_scores(corpus, "policy reinsurance", index)
    exact = _exact(docs, "policy reinsurance", index)
    assert 25 <= len(found) <= 26 and len(exact) == 401
    assert all(score == pytest.approx(exact[key]) for key, score in found.items())
    assert max(found, key=found.get) == "rare" == search(corpus, "policy reinsurance", words=index).hits[0].id
    # A larger scope than the index is given to choose among is asked for more until the scope has its share.
    half = Scope((corpus, bytes(i % 2 for i in range(len(docs)))))
    assert len(lexical_scores(half, "policy", index)) == 25


def test_texts_the_index_lacks_are_read_by_the_search(monkeypatch):
    _, docs = _random_documents(120)
    index, corpus = Fts5Index(), Corpus(docs)
    scanned = search(corpus, "claim number of the party", limit=10)
    monkeypatch.setattr(ihub_retrieval, "INLINE_WORDS", 0)
    # With an indexer at work (`inline`), a search writes only a small gap: the rest it reads itself.
    found = search(corpus, "claim number of the party", limit=10, words=index, inline=4)
    assert index.count() == 0 and found.warnings == ()
    assert [(h.id, h.lexical_score) for h in found.hits] == [(h.id, pytest.approx(h.lexical_score)) for h in scanned.hits]
    # Part of the corpus indexed: the indexed and the unindexed are ranked together.
    ihub_retrieval.index_words((record(d) for d in docs[:60]), index)
    mixed = search(Corpus(docs), "claim number of the party", limit=10, words=index, inline=4)
    assert index.count() == len({d.word_key for d in docs[:60]})
    assert {h.id for h in mixed.hits} & {d.id for d in docs[60:]} and {h.id for h in mixed.hits} & {d.id for d in docs[:60]}
    # More missing than a search reads: it says the index is still building, and searches what is indexed.
    monkeypatch.setattr(ihub_retrieval, "READ_LIMIT", 10)
    partial = search(Corpus(docs), "claim number of the party", limit=10, words=index, inline=4)
    assert partial.warnings == (WORDS_PENDING_WARNING,) and {h.id for h in partial.hits} <= {d.id for d in docs[:60]}


def test_texts_an_index_has_not_finished_indexing_are_read_by_the_search():
    _, docs = _random_documents(80)

    class Slow(Fts5Index):
        """Like SQL Server: a record is held at once and found by its words only later."""
        late: set = set()

        def candidates(self, words, limit, ids=None):
            return [[key for key in keys if key not in self.late] for keys in super().candidates(words, limit, ids)]

        def unsettled(self):
            return set(self.late)

    index, settled = Slow(), Fts5Index()
    expected = search(Corpus(docs), "policy status", limit=10, words=settled)
    index.late = {d.word_key for d in docs[::2]}
    found = search(Corpus(docs), "policy status", limit=10, words=index)
    assert [(h.id, h.lexical_score) for h in found.hits] == [(h.id, h.lexical_score) for h in expected.hits]


def test_the_index_is_asked_once_which_of_a_scope_s_texts_it_holds():
    _, docs = _random_documents(100)

    class Counting(Fts5Index):
        asked = 0

        def has(self, ids):
            self.asked += 1
            return super().has(ids)

    index, corpus = Counting(), Corpus(docs)
    scope = Scope(corpus)
    for _ in range(5):
        search(scope, "policy status", words=index)
    assert index.asked == 2  # before writing what was missing, and after
    search(Scope(Corpus(docs)), "policy status", words=index)  # another scope of texts already known to be held
    assert index.asked == 2
    index.delete([docs[0].word_key])  # the index has shrunk: everything is asked about again, and written
    search(scope, "policy status", words=index)
    assert index.asked == 4 and index.count() == len({d.word_key for d in docs})


def test_an_indexing_pass_writes_what_is_missing_and_prunes_what_nothing_uses():
    _, docs = _random_documents(60)

    class Counting(Fts5Index):
        asked, listed = 0, 0

        def has(self, ids):
            self.asked += len(ids)
            return super().has(ids)

        def ids(self):
            self.listed += 1
            return super().ids()

    index = Counting()
    keys = {d.word_key for d in docs}
    assert ihub_retrieval.unindexed(keys, index) == keys
    assert ihub_retrieval.index_words((record(d) for d in docs[:40]), index) == 40
    assert ihub_retrieval.unindexed(keys, index) == {d.word_key for d in docs[40:]}
    asked = index.asked
    assert ihub_retrieval.unindexed({d.word_key for d in docs[:40]}, index) == set() and index.asked == asked
    stopped = ihub_retrieval.index_words((record(d) for d in docs[40:]), index, should_stop=lambda: True)
    assert stopped == 20 and index.count() == len(keys)  # one batch: a stop is asked between batches
    # Nothing is listed while the index holds as many texts as are kept.
    assert ihub_retrieval.prune_words(keys, index) == 0 and index.listed == 0
    kept = {d.word_key for d in docs[:50]}
    assert ihub_retrieval.prune_words(kept, index) == len(keys - kept) and set(index.ids()) == kept
    # What was pruned is known to be gone. The forty the index was known to hold are not asked about again:
    # only the twenty written since.
    asked = index.asked
    assert ihub_retrieval.unindexed(keys, index) == keys - kept and index.asked == asked + 20
    assert [h.id for h in search(docs, "policy status", words=index).hits] and index.count() == len(keys)


def test_searches_of_one_index_run_side_by_side(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    docs = [Document(f"d{i:03d}", "Doc", f"policy {'status ' * (i % 7)} number {i}") for i in range(400)]
    for index in (Fts5Index(), Fts5Index(tmp_path / "search.db")):
        corpus = Corpus(docs)
        with ThreadPoolExecutor(16) as pool:
            found = list(pool.map(lambda _: [h.id for h in search(corpus, "policy status", limit=20, words=index).hits],
                                  range(200)))
        assert all(ids == found[0] for ids in found) and len(found[0]) == 20
        assert index.count() == 400 and 1 <= len(index._connections) <= ihub_retrieval.fts5.READERS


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
