# ihub-retrieval

Pass a list of `Document(id, label, text)` to `search(documents, query)`.
Words are matched and ranked by SQLite FTS5, held in memory. Supplying both
an `Embedder` and a `VectorStore` enables cosine scoring. Reciprocal rank
fusion combines the word ranking and dense hits above 0.15. Ties break by ID.
Results expose both component scores.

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
- **Ranking.** FTS5's BM25 for what a document says and the example
  questions it answers. A word counts for more the fewer documents hold it,
  and a long document needs more of a word than a short one.
- **Where a word is.** A document is searched in three parts: what it is
  called, what it says and the example questions it answers. Pass them as
  `Document(..., parts=(names, body, examples))`. Left out, the label is the
  name and the text the body. Embeddings always read `text`.
- **Names.** A question word found in a name adds a fixed amount, whatever
  the word and however long the name: `NAME_WEIGHT` times what BM25 gives
  one occurrence of a word that a single document holds, in a text of usual
  length. FTS5 matches the names (a table of their own) and does not score
  them, for two reasons that were both measured. BM25 scales a match down by
  how long its text is, with a strength FTS5 fixes: with the name beside its
  card, a table of 1,000 columns counted its own name for an eighth of a
  usual card's and lost a search for it. And BM25 weighs a word by how few
  names hold it, which says nothing of what a question is about: "licenses
  for producer A9906586 in Ohio" went to Producers because more names hold
  "license" than "producer".
- **Weights.** `NAME_WEIGHT` 1, `BODY_WEIGHT` 1, `EXAMPLE_WEIGHT` 2. The
  sample catalogs' tests (routing, golden answers, both evaluations, the scale
  checks) pass alike with the name at 1, 2 and 4, so the values were chosen by
  margin: how far the right dataset leads the next one, by words alone, over
  16 questions of the licensing sample. The narrowest lead was 1.24 with the
  name at 0.5, 1.38 at 1, 1.19 at 2 and 1.10 at 4, where 1.10 is a tie to
  dataset ranking. A heavier name helps a question that names its dataset
  and says little else, and hurts one whose evidence is in the card text.
  With the examples at 1 the narrowest lead was 1.22, and at 4 it was 1.38
  as at 2. This is a judgement on one small catalog. Measure again before
  changing it.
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

BM25 counts how rare a word is over every card text of the corpus, so two
limits follow. A word that more than half of a corpus holds scores almost
nothing (millionths), which is right in a large catalog and makes a very small
one rank mostly by its names and rarer words. And SQLite must be built with
FTS5, which the python.org and uv builds are. Importing the package says so
when it is not.

For a document set that is searched more than once, build a `Corpus(documents)`
and keep it. It is two FTS5 tables in memory and is never changed. A `Scope` is
what one search may see: `Scope(corpus)`, or `Scope((corpus, marks), ...)` with
one byte per document, nonzero for the documents in scope, over one or more
corpora. Marks decide which documents a search returns, inside the SQL
statement that ranks them. They do not change a score: a word's rarity is the
corpus's own count, whatever the scope. Each corpus of a scope ranks its own
documents and the scores are merged. `search` takes a list, a `Corpus` or a
`Scope`. Keep a scope with its corpora: it remembers which of its texts the
store lacks, and asks about all of them again only when the collection has
shrunk or after `ABSENT_RECHECK_S`.

A corpus opens up to `READERS` (4) connections to its tables, so searches run
side by side. A search is one statement that filters, ranks, cuts to the
window and answers in one row. Reading ranked rows one at a time would hand
Python's interpreter lock back and forth between the threads.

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

Recent query vectors are cached per embedder instance, so repeated questions
cost no provider call. A corpus is indexed whole each time one is built: 0.1 s
for 18,500 documents. A provider, storage or dimension failure yields lexical
results and a content-free warning that names the error type. The failure and
its traceback are logged on the `ihub_retrieval` logger. The catalog builds its own documents and
translates these neutral hits into its HTTP response.
