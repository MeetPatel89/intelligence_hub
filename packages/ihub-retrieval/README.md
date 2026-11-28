# ihub-retrieval

Pass a list of `Document(id, label, text)` to `search(documents, query)`.
Lexical search normalizes terms, weights term and document frequency, and
boosts label matches. Supplying both an `Embedder` and a `VectorStore`
enables cosine scoring. Reciprocal rank fusion combines the lexical ranking
and dense hits above 0.15. Ties break by ID. Results expose both component scores.

The caller provides the complete visible snapshot and a stable namespace for
that scope. Include the corpus, endpoint identity and any access or domain
scope in the namespace. The collection name also incorporates the embedder
model ID. The query vector determines the collection dimensions. A SHA-256
fingerprint of each document's text identifies changed embeddings.

Index synchronization replaces changed IDs, checkpoints one provider batch
at a time and removes IDs absent from this scope. Returned vector fingerprints
must match the snapshot used by the caller. A provider, storage or dimension
failure yields lexical results and a content-free warning. The catalog builds
its own documents and translates these neutral hits into its HTTP response.
