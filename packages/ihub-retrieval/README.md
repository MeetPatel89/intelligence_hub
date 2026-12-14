# ihub-retrieval

Pass a list of `Document(id, label, text)` to `search(documents, query)`.
Words are read here, kept in a word index and ranked with BM25F. Supplying
both an `Embedder` and a `VectorStore` enables cosine scoring. Reciprocal rank
fusion combines the word ranking and dense hits above 0.15. Ties break by ID.
Results expose both component scores, and with `explain=True` what each stage
produced (see [Explaining a search](#explaining-a-search)).
[How retrieval works](../../docs/retrieval.md) follows a catalog question
through these stages and what the app does with the hits.

## Word search

Words are read here, once, for documents and questions alike
(`ihub_retrieval.analysis`). The index is given text that is already read and
matches it word for word.

- **Reading.** Unicode forms, accents and case are folded and a possessive
  `'s` dropped. An identifier is read in its parts, so `termination_date`,
  `terminationDate` and `TerminationDate` are all `termination`, `date`; a
  document also holds it as one word (`terminationdate`). Letters and digits
  part where both sides are at least two long (`Order00003`), so `A2345678`
  and `p53` stay whole. Each word is stemmed by the Snowball English stemmer
  (`snowballstemmer`), so `licenses`, `License` and `licensing` are one word.
  English only.
- **Where a word is.** A document is searched in three parts: what it is
  called, what it says and the example questions it answers. Pass them as
  `Document(..., parts=(names, body, examples))`. Left out, the label is the
  name and the text the body. Embeddings always read `text`.
- **Ranking.** BM25F (`ihub_retrieval.ranking`): BM25 over the three parts.
  How often a document holds a word is counted per part, scaled by the part's
  weight and by how long the part is next to the average, added up, and then
  saturated, so a second occurrence adds less than the first. The result is
  weighted by how rare the word is over whole documents.
- **Weights.** Names 3, examples 2, body 1. How much a part's length counts
  against it (`b`) is 0.5 for names and examples and 0.75 for the body; `k1`
  is 1.2. A name is a part of its own, so a table of 1,000 columns is found
  by what it is called. A name that is the words asked comes before a longer
  name that contains them: without that, a table asked for by its name came
  after the relationships named after it. Rarity is counted over whole
  documents, not over names, where a word in few names says nothing of what
  a question is about. A part's average length is taken over the documents
  that have the part, since few have example questions.
  `uv run tools/fit_search.py` tries other weights on the labelled questions
  of `ihub_semantic.evaluate_search` with scikit-learn, choosing on all
  catalogs but one and scoring on that one. Change a weight only when it
  says the change holds on questions it was not chosen by.
  What `b` does to a name, worked through. A word's count in the names is
  multiplied by `3 / (1 - b + b * words in these names / average words in
  names)`. In the generated catalog of the labelled set (926 texts, 6.9 words
  in the names on average) the question `crm account 00014` meets a dataset
  called that and relationships named after it:

  | Card | Words in its names | `crm`, `account`, `00014` there | Score, `b` 0 | Score, `b` 0.5 |
  | --- | ---: | --- | ---: | ---: |
  | Relationship `crm_account_00014_int_0002_to_crm_claim_00044` | 17 | 4, 2, 2 | 6.213 | 6.024 |
  | Relationship `risk_account_00018_to_crm_account_00014` | 15 | 2, 4, 2 | 6.212 | 6.061 |
  | Dataset `crm_account_00014` | 7 | 2, 2, 2 | 6.142 | 6.140 |

  With `b` at 0 the relationship is first because its names say `crm` four
  times. At 0.5 its counts are divided by 1 - 0.5 + 0.5 * 17 / 6.9 = 1.73 and
  the dataset's by 1.007, so the dataset is first. The scores are close: this
  weight settles which of several cards that all hold the words comes first.
  It was the only weight of six that `fit_search.py` chose the same way on
  every catalog it was held out from (0.5, 0.5 and 0.3); choosing all six
  together picked another combination each time, and the one chosen without
  the ClinVar questions scored 0.915 on them against 0.930 before. Since
  other names a card goes by are part of its names, a card with many of them
  has each count for a little less.
- **Misspelt words.** A word of the question that no text holds is looked up
  for a misspelling (`ihub_retrieval.spelling`). The index offers the words it
  holds that share three-letter runs with it, and each is confirmed by edit
  distance with `rapidfuzz`: one edit for a word of up to seven letters, two
  for a longer one, the first letter the same. Since the index holds stems and
  a misspelt word stems badly, a candidate also passes when it is that near
  the beginning of the word as written and the rest is an ending it takes, or
  when one edit to the written word gives a word that stems to it. The nearest
  wins, then the one more texts hold. The word found is searched in place of
  the misspelt one and counts for `CORRECTED` (0.7) of a word that was asked.
  `SearchResult.corrections` says what was replaced. A word some text holds
  is never replaced, so `licence` finds `license` only where no card says
  `licence`. Spelling cannot tell a slip from a rare word: a word no text
  holds that is one edit from another (`contact`, `contract`) is searched as
  the other. The first four unknown words of a question are looked up
  (`CORRECTED_WORDS`), since each is a statement to the index. Only with a
  word index: a search without one reads every text and corrects nothing.
- **Stop words.** `stopwords/english.stop` is the Snowball English list as
  PostgreSQL ships it. `stopwords/requests.stop` adds the few words people
  ask with ("show", "list", "many", "ones"), and is the only word list kept
  here.
  Stop words are left out of the query. Documents are indexed whole. A query
  of stop words alone finds nothing.
- **Outside the index.** `terms(text)` gives the stems of a text as the index
  holds them, without stop words unless `stop=False`, and `spelled(text)` the
  word each stem was written as. Use them wherever words are compared, so
  nothing reads differently from the index.

### The word index

A `TextIndex` (`ihub_core`) keeps each distinct text once, already read into
words, under a digest of its three parts (`Document.word_key`). It answers
which texts hold a word and how many texts hold each word. `Fts5Index` is the
one kept here: SQLite FTS5 in memory, or in a file when given a path. The
application's store keeps the same index in PostgreSQL or SQL Server. Pass
one as `search(..., words=index)`. `Fts5Index(path, read_only=True)` opens a
file that exists for reading only: SQLite refuses every write, and nothing is
made or emptied.

A search asks the index two things. First the statistics of its words: how
many texts there are, how long their parts are on average, and how many hold
each word. Then, for each word, the `WORD_CANDIDATES` (200) texts the index
ranks best for that word alone. Each word brings its own, so a word most texts
hold cannot crowd out a rare one. The candidates are scored here, by the one
BM25F function, so the ranking is the same whichever database holds the index.
The index's own rank (FTS5's `bm25`) only decides which texts of a very common
word are offered.

The index also holds texts of other scopes. A scope of up to 400 texts is
given to the index to choose among. For a larger one the index is asked for
more candidates until each word has its share in scope.

`MemoryIndex` is a `TextIndex` held in this process's memory, for searches
that should ask nothing of a database. For each word it keeps the texts that
hold it and how often each does in its names, body and examples, and for
each text how long those parts are. That is all BM25F needs, so:

- a word's candidates are its best texts by the word's own share of the
  score, counted over every text that holds the word. The cut is exact, and
  texts level at the cut are taken in key order;
- `counts(words, ids)` gives what the candidates hold of the question's
  words, and `ranking.score_counts` scores them from that. The arithmetic is
  `ranking.score`'s step for step, so a text has the same score whether its
  words were counted when it was indexed or read for the search. An index
  that offers `counts` (`ihub_core.TextCounts`) is asked for them, and only
  a text it does not answer for is read;
- words spelt like a misspelt one are found from the three-letter runs of
  the words it holds, by the rule every index follows.

It keeps no text and does not outlast the process: put it in front of an
index that does (the application's store does this, see
`ihub_semantic.storage.fulltext`). It takes about ten bytes for each word of
a text plus about 300 for each distinct word, 22 MB for the 18,517 texts of
the reference catalog; `size()` says how much. A deleted text stays in its
arrays, marked, until as many are marked as are live. It needs NumPy:
install `ihub-retrieval[numpy]`. What a search takes with it is measured in
[Designing for production scale](../../docs/scale.md#searching).

A text the index lacks is written by the search that finds it missing, so an
edit is searchable at once. With an indexer at work (`inline` set), a search
writes at most `INLINE_WORDS` (256) texts and reads the rest itself, up to
`READ_LIMIT` (2,000): beyond that it searches what is indexed and says the
index is still building. An index that is filled in the background says which
texts are `unsettled`, and those are read here too. What the index holds is
asked once for a scope; `forget_words(index)` after deleting from it.

An indexing pass uses `unindexed(keys, index)` for the texts the index lacks,
`index_words(records, index)` to write them in batches, and
`prune_words(keep, index)` to delete what nothing uses. `prune_words` lists
the index only when it holds another number of texts than it should.

Without an index (`words` left out) every text in scope is read for each
search and the statistics are those of the scope. That suits a few thousand
documents and needs no setup.

How rare a word is, is counted over every text of the index, so two limits
follow. A word that more than half of the texts hold scores little, which is
right in a large catalog and makes a very small one rank mostly by its names
and rarer words. And SQLite must be built with FTS5 and its trigram tokenizer
(3.34 or later), which the python.org and uv builds are. Creating an
`Fts5Index` says so when it is not.

### Documents and scopes

For a document set that is searched more than once, build a `Corpus(documents)`
and keep it. It lists the documents and is never changed. A `Scope` is what
one search may see: `Scope(corpus)`, or `Scope((corpus, marks), ...)` with one
byte per document, nonzero for the documents in scope, over one or more
corpora. `search` takes a list, a `Corpus` or a `Scope`. Keep a scope with its
corpora: it remembers which of its texts the vector store lacks, and asks
about all of them again only when the collection has shrunk or after
`ABSENT_RECHECK_S`.

An `Fts5Index` opens up to `READERS` (4) connections, so searches run side by
side while one writer adds texts.

Each ranking gives the fusion its best `window` documents: `RANK_WINDOW` (200),
or four times `limit` when that is more. A document below the window in one
ranking gets nothing from it, the usual bound on rank fusion. The scores
reported for a hit are its own in both rankings, also when one ranking alone
brought it in.

The vector store is asked for the nearest texts, not for every vector. A scope
that is a small share of the collection is ranked among its own texts
(`query(..., ids=)`). Otherwise the store ranks the collection, and is asked
for four times as many until enough of the nearest are in scope. Texts are
looked up with `has`; the collection is listed only by `prune`.

The caller decides which documents a search may see and passes exactly those.
Vectors are content-addressed: each is stored under the SHA-256 fingerprint of
the text it embeds, in one collection per namespace and embedder model ID.
Include the corpus and endpoint identity in the namespace, but not access or
domain scope: filter the document list instead. Equal text in two documents,
scopes or draft versions is embedded once. Changed text adds a vector beside
the old one, so two callers never overwrite each other's vectors. The first
embedding fixes the collection's dimensions.

`index_documents(documents, embedder=, store=, namespace=)` embeds every text
that has no vector yet, at most 256 texts or 400,000 characters per provider
call. It writes vectors every `checkpoint_s` seconds or 2,048 vectors, and
when it ends or fails, so a later pass resumes.
A batch the provider rejects as invalid is split until the text at fault is
found. That text is reported in `skipped`, and callers pass it back in `skip`.
Rate limits, timeouts, outages and authentication failures stop the pass and
propagate. `should_stop` is checked between batches. Embedding input is cut to
`MAX_EMBED_CHARS`, while the fingerprint covers the full text.
`missing(...)` lists texts without a vector. `prune(keep, ...)` deletes vectors
whose fingerprint is not in `keep`.

`search` embeds missing texts itself before scoring. Pass `inline=n` to embed
only when at most `n` texts are missing. Otherwise the search scores the
documents that have vectors, matches the rest by words, and adds a content-free
warning. Pass `anchor` (a document ID) to also rank documents similar to that
document, at `anchor_weight` (half by default) in the fusion. Without vectors,
the anchor's label words stand in for its vector. The anchor itself is not
boosted.

### Fusion

`reciprocal_rank_fusion` reads each ranking best first, ties by ID
(`ranked`), and gives a document at place `rank` of a ranking
`weight / (FUSION_K + rank)`, with `FUSION_K` 60. A document's fused score is
the sum over the rankings, so a document both rankings place well beats one
that only one ranking places first. The word ranking and the vector ranking
weigh 1 each, the ranking by likeness to an anchor `anchor_weight`. A vector
ranking keeps only texts whose cosine is above `VECTOR_FLOOR` (0.15). Scores
themselves never cross rankings: a BM25F score and a cosine are not on one
scale, and only places are added.

### Explaining a search

`search(..., explain=True)` also returns `SearchResult.stages`, gathered by
the search that ranked the hits, so it cannot differ from what ranked them:

| Field | What it holds |
| --- | --- |
| `terms` | Each word of the question: as written, the term searched (its stem, or the word in place of a misspelling), its weight, how many texts hold it and its rarity |
| `documents`, `lengths` | N of the rarity, and the average words in names, body and examples |
| `words` | The word ranking, best first: each document's BM25F score, the words in each of its parts and how often each term is in each part |
| `unindexed`, `written` | Texts the word index lacked, and how many this search wrote itself |
| `vectors` | The vector ranking, best first: each document's cosine, with those at or under the floor marked as left out |
| `collection`, `probe` | The collection searched and the query's vector |
| `embedded`, `unembedded`, `vector_error` | Texts this search embedded, texts still without a vector, and why there are no vectors when embedding failed |
| `anchor`, `anchor_by`, `like` | The anchor, whether likeness was measured by vectors or by its label's words, and that ranking |
| `rankings`, `weights`, `fused` | The rankings fused and their weights, and every document they gave the fusion: its place in each, what each gave it, the sum. The hits are the first `limit` |

A match's score is `ranking.score_counts` of its counts, lengths and the
terms' holders, so the arithmetic can be redone by hand. Each ranking holds at
most `window` documents, so stages are bounded whatever the corpus holds.
Nothing is gathered without `explain`.

Recent query vectors are cached per embedder instance, so repeated questions
cost no provider call. A corpus is indexed whole each time one is built: 0.1 s
for 18,500 documents. A provider, storage or dimension failure yields lexical
results and a content-free warning that names the error type. The failure and
its traceback are logged on the `ihub_retrieval` logger. The catalog builds its own documents and
translates these neutral hits into its HTTP response.
