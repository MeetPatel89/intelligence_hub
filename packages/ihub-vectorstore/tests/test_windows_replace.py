import os

import pytest

from ihub_core import VectorRecord
from ihub_vectorstore import NumpyVectorStore, numpy_store


def flaky_replace(failures):
    real, failing = os.replace, iter([True] * failures)

    def replace(source, target):
        if next(failing, False):
            raise PermissionError(5, "Access is denied")
        real(source, target)

    return replace


def test_transient_windows_sharing_violation_is_retried(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("c", 1, "dot", "m")
    sleeps = []
    monkeypatch.setattr(numpy_store, "_WINDOWS", True)
    monkeypatch.setattr(numpy_store.os, "replace", flaky_replace(2))
    monkeypatch.setattr(numpy_store.time, "sleep", sleeps.append)
    store.upsert("c", [VectorRecord("a", (1,))])
    assert store.count("c") == 1
    assert sleeps == [0.05, 0.1]
    assert not [p for p in tmp_path.iterdir() if p.suffix not in (".npz", ".json", ".lock")]


def test_refused_replace_outside_windows_is_not_retried(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    store = NumpyVectorStore(tmp_path)
    store.ensure_collection("c", 1, "dot", "m")
    monkeypatch.setattr(numpy_store, "_WINDOWS", False)
    monkeypatch.setattr(numpy_store.os, "replace", flaky_replace(1))
    monkeypatch.setattr(numpy_store.time, "sleep", lambda _: pytest.fail("must not wait"))
    with pytest.raises(PermissionError):
        store.upsert("c", [VectorRecord("a", (1,))])
    assert store.count("c") == 0
