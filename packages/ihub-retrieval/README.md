# ihub-retrieval

Pass a list of `Document(id, label, text)` to `search(documents, query)`.
Lexical search normalizes terms, weights term and document frequency, and
boosts label matches. Supplying both an `Embedder` and a `VectorStore`
enables cosine scoring. Reciprocal rank fusion combines the lexical ranking
and dense hits above 0.15. Ties break by ID. Results expose both component scores.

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

Recent query vectors are cached per embedder instance, and term counts per text
fingerprint, so repeated questions and repeated corpora cost no provider call
and no re-tokenising. A provider, storage or dimension failure yields lexical
results and a content-free warning that names the error type. The failure and
its traceback are logged on the `ihub_retrieval` logger. The catalog builds its own documents and
translates these neutral hits into its HTTP response.
