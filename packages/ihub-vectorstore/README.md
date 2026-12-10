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
reading their vectors, and `has(name, ids)` says which of some IDs are stored
without listing the collection. `query(..., ids=)` ranks only the named
records, so a caller that already knows its candidates does not score the
collection. Deletion is idempotent.

The persistent store keeps a collection as immutable segments. Each segment
is a NumPy archive (`<hash>.<n>.npz`) whose JSON header records the collection
definition, sorted IDs and metadata, with a float32 matrix in the same row
order. A manifest (`<hash>.json`) names the segments and, for each, the rows
that a later upsert or delete retired. A mutation locks the collection, writes
one new segment holding only the records it changes, then replaces the
manifest; each file is written to a temporary file in the same directory,
flushed and renamed, so a write that stops part way leaves the previous
manifest in force. What a write puts on disk grows with the write, not with
the collection.

A new segment is merged into the ones before it while they are less than
`MERGE_RATIO` (2) times its size, a segment more than half dead is rewritten
without its dead rows, and more than `MAX_SEGMENTS` (24) segments are merged
into one. The number of segments stays logarithmic in the collection, and a
record is rewritten a logarithmic number of times over its life. A collection
written by an earlier version, a single `<hash>.npz`, is read as its first
segment and joins the manifest at the next write.

On Windows, a replace refused because a virus scanner or indexer briefly holds
the new file is retried up to ten times, with backoff capped at one second.
Reads and writers across local processes use the same OS file lock. Collection
names are hashed into paths.

Each instance keeps the segments of a collection in memory: IDs and metadata
when the manifest is read, vectors and row norms when a segment is first
scored. A read checks the manifest's identity (inode, modification time and
size) and then reads only the segments another writer added. A reader that
finds a segment merged away reads the manifest again. A write is on disk
before it returns, so nothing waits in memory to be flushed, and it recreates
the directory if another process removed it. Queries score the stored float32
matrices without copying them and sort only the rows that can reach the best
`k`. This exact-search backend is intended for collections that fit in memory.

To check another backend, subclass `ihub_vectorstore.testing.VectorStoreConformance`
in a pytest module and supply a fresh `store` fixture. The suite exercises pins,
filters, score order, invalid batches, replacement, deletion and isolation.
