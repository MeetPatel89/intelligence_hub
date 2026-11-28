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
