"""Atomic, model-pinned float32 snapshots. NumPy is loaded at construction."""

from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from ihub_core import Collection, Filter, Metric, MissingDependencyError, VectorHit, VectorRecord, matches
from .memory import check_collection, checked_records, checked_vector

if TYPE_CHECKING:
    import numpy as np


@contextmanager
def _locked(path: Path):
    """OS ownership releases the lock if a process exits during a snapshot write."""
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


@dataclass
class _Snapshot:
    spec: Collection
    ids: list[str]
    metadata: list[dict]
    matrix: "np.ndarray"


class NumpyVectorStore:
    def __init__(self, directory: str | Path):
        try:
            import numpy
        except ImportError as exc:
            raise MissingDependencyError("ihub-vectorstore[numpy]") from exc
        self._np = numpy
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, name) -> Path:
        return self.directory / (hashlib.sha256(name.encode()).hexdigest() + ".npz")

    def _load(self, path: Path) -> _Snapshot:
        try:
            with self._np.load(path, allow_pickle=False) as snapshot:
                header = json.loads(snapshot["header"].item())
                return _Snapshot(Collection(**header["spec"]), header["ids"], header["metadata"], snapshot["vectors"])
        except FileNotFoundError as exc:
            raise KeyError("Unknown vector collection") from exc

    def _save(self, path: Path, data: _Snapshot):
        header = json.dumps({"spec": asdict(data.spec), "ids": data.ids, "metadata": data.metadata}, allow_nan=False)
        with NamedTemporaryFile(dir=self.directory, delete=False) as stream:
            temp = Path(stream.name)
        try:
            with temp.open("wb") as stream:
                self._np.savez(stream, header=header, vectors=data.matrix)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def _read(self, name: str) -> _Snapshot:
        path = self._path(name)
        with _locked(path.with_suffix(".lock")):
            return self._load(path)

    def ensure_collection(self, name: str, dimensions: int, metric: Metric, embedding_model: str) -> Collection:
        spec = Collection(name, dimensions, metric, embedding_model)
        path = self._path(name)
        with _locked(path.with_suffix(".lock")):
            if path.exists():
                check_collection(self._load(path).spec, spec)
            else:
                matrix = self._np.empty((0, dimensions), dtype=self._np.float32)
                self._save(path, _Snapshot(spec, [], [], matrix))
        return spec

    def upsert(self, name: str, records: Sequence[VectorRecord]) -> None:
        path = self._path(name)
        with _locked(path.with_suffix(".lock")):
            data = self._load(path)
            changes = checked_records(data.spec, records)
            if not changes:
                return
            ids = sorted(set(data.ids) | changes.keys())
            old = {key: i for i, key in enumerate(data.ids)}
            matrix = self._np.empty((len(ids), data.spec.dimensions), dtype=self._np.float32)
            metadata = []
            with self._np.errstate(over="ignore", under="ignore"):
                for i, key in enumerate(ids):
                    if key in changes:
                        matrix[i] = changes[key].vector
                        metadata.append(dict(changes[key].metadata))
                    else:
                        matrix[i] = data.matrix[old[key]]
                        metadata.append(data.metadata[old[key]])
            if not self._np.isfinite(matrix).all() or (data.spec.metric == "cosine" and not matrix.any(axis=1).all()):
                raise ValueError("Vector cannot be represented in the collection as float32")
            self._save(path, _Snapshot(data.spec, ids, metadata, matrix))

    def delete(self, name: str, ids: Sequence[str]) -> None:
        path = self._path(name)
        remove = set(ids)
        with _locked(path.with_suffix(".lock")):
            data = self._load(path)
            keep = [i for i, key in enumerate(data.ids) if key not in remove]
            if len(keep) < len(data.ids):
                self._save(path, _Snapshot(data.spec, [data.ids[i] for i in keep],
                                           [data.metadata[i] for i in keep], data.matrix[keep]))

    def get(self, name: str, ids: Sequence[str] | None = None) -> list[VectorRecord]:
        data = self._read(name)
        positions = {key: i for i, key in enumerate(data.ids)}
        indices = range(len(data.ids)) if ids is None else (positions[k] for k in ids if k in positions)
        return [VectorRecord(data.ids[i], tuple(data.matrix[i].tolist()), data.metadata[i]) for i in indices]

    def count(self, name: str) -> int:
        return len(self._read(name).ids)

    def query(self, name: str, vector: Sequence[float], k: int, where: Filter | None = None) -> list[VectorHit]:
        data = self._read(name)
        probe = self._np.asarray(checked_vector(data.spec, vector), dtype=self._np.float64)
        indices = [i for i, meta in enumerate(data.metadata) if matches(where, meta)]
        if not indices or k <= 0:
            return []
        matrix = data.matrix[indices].astype(self._np.float64)
        if data.spec.metric == "euclidean":
            scores = -self._np.linalg.norm(matrix - probe, axis=1)
        elif data.spec.metric == "cosine":
            probe /= self._np.linalg.norm(probe)
            scores = (matrix @ probe) / self._np.linalg.norm(matrix, axis=1)
        else:
            scores = matrix @ probe
        # Snapshot rows are in ID order. Stable sorting also resolves ties at the kth row.
        best = self._np.argsort(-scores, kind="stable")[:k]
        return [VectorHit(data.ids[indices[j]], float(scores[j]), data.metadata[indices[j]]) for j in best]
