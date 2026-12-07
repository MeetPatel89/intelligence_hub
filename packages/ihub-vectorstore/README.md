# ihub-vectorstore

`InMemoryVectorStore()` holds process-local collections and uses Python's
standard library. Install `ihub-vectorstore[numpy]` for
`NumpyVectorStore(directory)`. Both implement the core `VectorStore`
protocol. Use cosine similarity, dot product or negative Euclidean distance.
Scores are higher for better matches and ties sort by record ID.

First call `ensure_collection(name, dimensions, metric, embedding_model)`.
Calling it again verifies the pinned configuration. Upserts replace the ID's
vector and metadata together. All records in a batch are validated before any
become visible. Metadata supports scalar values and nested core filter trees.
`get(name)` returns all records in ID order. With IDs it follows the requested
order and skips missing IDs. `ids(name)` lists the stored IDs in order without
reading their vectors. Deletion is idempotent.

The persistent store writes one NumPy archive per collection. Its JSON header
records the collection definition, sorted IDs and metadata. The float32 matrix
uses the same row order. Each mutation locks the collection, reads the latest
snapshot, writes a temporary file in the same directory, flushes it and
atomically replaces the previous snapshot. On Windows, a replace refused because
a virus scanner or indexer briefly holds the new file is retried up to ten
times, with backoff capped at one second. Reads and writers across local
processes use the same OS file lock. Collection names are hashed into paths.

Each instance keeps the latest snapshot of a collection in memory, with its
row norms. A read checks the file's identity (inode, modification time and
size) and reloads only after another writer replaced or removed it. A write
is on disk before it returns, so nothing waits in memory to be flushed, and it
recreates the directory if another process removed it. Queries
score the stored float32 matrix without copying it. This exact-search backend
is intended for collections that fit in memory.

To check another backend, subclass `ihub_vectorstore.testing.VectorStoreConformance`
in a pytest module and supply a fresh `store` fixture. The suite exercises pins,
filters, score order, invalid batches, replacement, deletion and isolation.
