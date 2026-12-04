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
    assert store.ids("docs") == ["a", "b", "c"] and len(loads) == 2  # other loaded once, store reloaded once
    store.get("docs")[0].metadata["changed"] = True
    assert store.get("docs", ["a"])[0].metadata == {}
    for path in tmp_path.glob("*.npz"):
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
