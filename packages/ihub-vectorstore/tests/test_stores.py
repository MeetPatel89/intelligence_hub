from concurrent.futures import ThreadPoolExecutor
import builtins

import pytest

from ihub_core import MissingDependencyError, VectorRecord
from ihub_vectorstore import InMemoryVectorStore, NumpyVectorStore
from ihub_vectorstore.testing import VectorStoreConformance


class TestMemory(VectorStoreConformance):
    @pytest.fixture
    def store(self):
        return InMemoryVectorStore()


class TestNumpy(VectorStoreConformance):
    @pytest.fixture
    def store(self, tmp_path):
        pytest.importorskip("numpy")
        return NumpyVectorStore(tmp_path)


def test_numpy_extra_names_install_target(tmp_path, monkeypatch):
    original = builtins.__import__

    def load(name, *args, **kwargs):
        if name == "numpy":
            raise ImportError
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", load)
    with pytest.raises(MissingDependencyError, match=r"ihub-vectorstore\[numpy\]"):
        NumpyVectorStore(tmp_path)


def test_concurrent_reopen_and_interrupted_replace(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("../names/are/data", 1, "dot", "m")

    def write(i):
        NumpyVectorStore(tmp_path).upsert("../names/are/data", [VectorRecord(str(i), (i,))])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(write, range(15)))
    assert store.count("../names/are/data") == 15
    with pytest.raises(ValueError):
        store.ensure_collection("../names/are/data", 1, "dot", "different")

    def interrupt(*_):
        raise OSError("simulated interrupted write")

    monkeypatch.setattr("ihub_vectorstore.numpy_store.os.replace", interrupt)
    with pytest.raises(OSError):
        store.delete("../names/are/data", ["0"])
    assert NumpyVectorStore(tmp_path).count("../names/are/data") == 15


def test_numpy_reads_are_served_from_memory_until_the_file_changes(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    store, other = NumpyVectorStore(tmp_path), NumpyVectorStore(tmp_path)
    store.ensure_collection("docs", 2, "cosine", "m")
    store.upsert("docs", [VectorRecord("a", (1, 0)), VectorRecord("b", (0, 1))])
    loads = []
    original = NumpyVectorStore._load
    monkeypatch.setattr(NumpyVectorStore, "_load", lambda self, path: loads.append(path) or original(self, path))
    for _ in range(3):
        store.ensure_collection("docs", 2, "cosine", "m")
        assert [h.id for h in store.query("docs", (1, 0), 1)] == ["a"]
        assert store.count("docs") == 2 and store.ids("docs") == ["a", "b"]
    assert loads == []  # Its own writes left the latest snapshot in memory.
    other.upsert("docs", [VectorRecord("c", (1, 0.1))])  # Another writer, as a CLI rebuild would be.
    assert store.ids("docs") == ["a", "b", "c"]
    assert len(loads) == 2  # other read the first segment once, store read only the segment other added
    store.get("docs")[0].metadata["changed"] = True
    assert store.get("docs", ["a"])[0].metadata == {}
    for path in tmp_path.iterdir():
        if path.suffix != ".lock":
            path.unlink()  # A reset removes the collection files under a running server.
    with pytest.raises(KeyError):
        store.count("docs")
    store.ensure_collection("docs", 2, "cosine", "m")
    assert store.count("docs") == 0


def test_numpy_recreates_a_directory_removed_under_it(tmp_path):
    pytest.importorskip("numpy")
    import shutil
    directory = tmp_path / "vectors"
    store = NumpyVectorStore(directory)
    store.ensure_collection("docs", 1, "dot", "m")
    store.upsert("docs", [VectorRecord("a", (1,))])
    shutil.rmtree(directory)  # `catalog index reset` deletes the whole directory beside a running server.
    with pytest.raises(KeyError):
        store.ids("docs")
    store.ensure_collection("docs", 1, "dot", "m")
    store.upsert("docs", [VectorRecord("b", (2,))])
    assert NumpyVectorStore(directory).ids("docs") == ["b"]


def test_numpy_cosine_matches_the_reference_store(tmp_path):
    pytest.importorskip("numpy")
    import random
    rng = random.Random(7)
    records = [VectorRecord(f"r{i}", tuple(rng.uniform(-1, 1) for _ in range(16))) for i in range(50)]
    probe = tuple(rng.uniform(-1, 1) for _ in range(16))
    results = []
    for store in (InMemoryVectorStore(), NumpyVectorStore(tmp_path)):
        store.ensure_collection("c", 16, "cosine", "m")
        store.upsert("c", records)
        results.append(store.query("c", probe, 10))
    assert [h.id for h in results[0]] == [h.id for h in results[1]]
    assert [h.score for h in results[1]] == pytest.approx([h.score for h in results[0]], abs=1e-5)


def _written(monkeypatch):
    """Bytes of each file a store writes from here on."""
    sizes = []
    original = NumpyVectorStore._write

    def write(self, path, fill):
        original(self, path, fill)
        sizes.append(path.stat().st_size)

    monkeypatch.setattr(NumpyVectorStore, "_write", write)
    return sizes


def test_numpy_write_puts_on_disk_what_it_adds_not_the_collection(tmp_path, monkeypatch):
    """D-4: a checkpoint of an indexing pass writes its own records. Merges rewrite each record a logarithmic
    number of times, so the whole pass writes a small multiple of the collection, not its square."""
    pytest.importorskip("numpy")
    from ihub_vectorstore import numpy_store
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("c", 8, "dot", "m")
    sizes = _written(monkeypatch)
    batch, batches = 256, 40
    per_batch = []
    for b in range(batches):
        before = sum(sizes)
        store.upsert("c", [VectorRecord(f"{b:03d}-{i:04d}", (1, b + 1, i + 1, 0, 0, 0, 0, 1)) for i in range(batch)])
        per_batch.append(sum(sizes) - before)
    assert store.count("c") == batch * batches
    whole = sum(p.stat().st_size for p in tmp_path.glob("*.npz"))
    assert sorted(per_batch)[len(per_batch) // 2] <= 4 * per_batch[0]  # usually its own batch and a small merge
    assert sum(per_batch) <= 8 * whole  # rewriting the file each time would write about 20 times the collection
    assert len(list(tmp_path.glob("*.npz"))) <= 6 < numpy_store.MAX_SEGMENTS
    assert [h.id for h in store.query("c", (1, 40, 256, 0, 0, 0, 0, 1), 1)] == ["039-0255"]
    assert NumpyVectorStore(tmp_path).ids("c") == store.ids("c") == sorted(store.ids("c"))


def test_numpy_segments_answer_like_the_reference_store_through_writes_and_deletes(tmp_path):
    pytest.importorskip("numpy")
    import random
    from ihub_core import Eq
    rng = random.Random(11)
    for metric in ("cosine", "dot", "euclidean"):
        stores = (InMemoryVectorStore(), NumpyVectorStore(tmp_path / metric))
        for store in stores:
            store.ensure_collection("c", 6, metric, "m")
        for step in range(60):
            keys = [f"r{rng.randrange(400):03d}" for _ in range(rng.choice((1, 3, 40)))]
            if step % 4 == 3:
                for store in stores:
                    store.delete("c", keys)
            else:
                records = [VectorRecord(key, tuple(rng.uniform(-1, 1) for _ in range(6)),
                                        {"even": int(key[1:]) % 2 == 0}) for key in keys]
                for store in stores:
                    store.upsert("c", records)
            probe = tuple(rng.uniform(-1, 1) for _ in range(6))
            some = [f"r{rng.randrange(400):03d}" for _ in range(25)]
            for arguments in ({"k": 7}, {"k": 1000}, {"k": 5, "where": Eq("even", True)}, {"k": 5, "ids": some},
                              {"k": 50, "ids": some, "where": Eq("even", False)}, {"k": 3, "ids": []}):
                expected, found = (store.query("c", probe, **arguments) for store in stores)
                assert [h.id for h in found] == [h.id for h in expected], (metric, step, arguments)
                assert [h.score for h in found] == pytest.approx([h.score for h in expected], abs=1e-5)
                assert [h.metadata for h in found] == [h.metadata for h in expected]
            assert stores[1].ids("c") == stores[0].ids("c") and stores[1].count("c") == stores[0].count("c")
            assert stores[1].has("c", some) == stores[0].has("c", some)
        reopened = NumpyVectorStore(tmp_path / metric)
        assert [(r.id, r.metadata) for r in reopened.get("c")] == [(r.id, r.metadata) for r in stores[0].get("c")]
        for mine, theirs in zip(reopened.get("c"), stores[0].get("c")):
            assert mine.vector == pytest.approx(theirs.vector, abs=1e-6)


def test_numpy_ties_at_the_kth_score_go_to_the_lower_id(tmp_path):
    pytest.importorskip("numpy")
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("c", 2, "dot", "m")
    store.upsert("c", [VectorRecord(f"b{i:02d}", (1, 0)) for i in range(30)])
    store.upsert("c", [VectorRecord(f"a{i:02d}", (1, 0)) for i in range(5)] + [VectorRecord("z", (2, 0))])
    assert [h.id for h in store.query("c", (1, 0), 4)] == ["z", "a00", "a01", "a02"]
    store.delete("c", ["a00", "b00"])
    assert [h.id for h in store.query("c", (1, 0), 8)] == ["z", "a01", "a02", "a03", "a04", "b01", "b02", "b03"]


def test_numpy_reads_a_collection_an_earlier_version_wrote_as_one_file(tmp_path):
    pytest.importorskip("numpy")
    import json
    import numpy as np
    store = NumpyVectorStore(tmp_path)
    header = json.dumps({"spec": {"name": "old", "dimensions": 2, "metric": "dot", "embedding_model": "m"},
                         "ids": ["a", "b"], "metadata": [{"n": 1}, {}]})
    with store._path("old").open("wb") as stream:
        np.savez(stream, header=header, vectors=np.array([[1, 0], [0, 1]], dtype=np.float32))
    assert store.ids("old") == ["a", "b"] and store.get("old", ["a"])[0].metadata == {"n": 1}
    assert store.ensure_collection("old", 2, "dot", "m").dimensions == 2
    with pytest.raises(ValueError):
        store.ensure_collection("old", 3, "dot", "m")
    store.upsert("old", [VectorRecord("b", (0, 5)), VectorRecord("c", (3, 3))])
    assert [(h.id, h.score) for h in NumpyVectorStore(tmp_path).query("old", (0, 1), 3)] == [("b", 5), ("c", 3), ("a", 0)]
    store.delete("old", ["a", "b", "c"])
    assert store.count("old") == 0 and not store._path("old").exists()


def test_numpy_reader_follows_a_writer_that_merged_its_segments_away(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    writer, reader = NumpyVectorStore(tmp_path), NumpyVectorStore(tmp_path)
    writer.ensure_collection("c", 1, "dot", "m")
    writer.upsert("c", [VectorRecord("a", (1,)), VectorRecord("b", (2,))])
    stale = reader._state("c")  # IDs only: the vectors are read at the first query
    writer.upsert("c", [VectorRecord(f"n{i}", (3 + i,)) for i in range(4)])  # merges the first segment away
    assert not (tmp_path / stale.parts[0].file).exists()
    states = iter([stale])
    current = reader._state
    monkeypatch.setattr(reader, "_state", lambda name: next(states, None) or current(name))
    assert [h.id for h in reader.query("c", (1,), 2)] == ["n3", "n2"]
    assert [r.id for r in reader.get("c", ["a", "n0"])] == ["a", "n0"]


def test_numpy_keeps_the_collection_when_a_write_stops_between_segment_and_manifest(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    from ihub_vectorstore import numpy_store
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("c", 1, "dot", "m")
    store.upsert("c", [VectorRecord("a", (1,)), VectorRecord("b", (2,)), VectorRecord("c", (3,))])
    real = numpy_store.os.replace

    def replace(source, target):
        if str(target).endswith(".json"):
            raise OSError("stopped before the manifest")
        real(source, target)

    monkeypatch.setattr(numpy_store.os, "replace", replace)
    with pytest.raises(OSError):
        store.upsert("c", [VectorRecord("a", (9,))])
    monkeypatch.setattr(numpy_store.os, "replace", real)
    for reader in (store, NumpyVectorStore(tmp_path)):
        assert [(h.id, h.score) for h in reader.query("c", (1,), 3)] == [("c", 3), ("b", 2), ("a", 1)]
    store.upsert("c", [VectorRecord("a", (7,))])  # reuses the segment number the stopped write left behind
    assert [(h.id, h.score) for h in NumpyVectorStore(tmp_path).query("c", (1,), 1)] == [("a", 7)]
    assert len(list(tmp_path.glob("*.npz"))) == len(store._state("c").parts)
