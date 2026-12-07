"""Atomic, model-pinned float32 snapshots, served from memory. NumPy is loaded at construction."""

from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from typing import TYPE_CHECKING

from ihub_core import Collection, Filter, Metric, MissingDependencyError, VectorHit, VectorRecord, matches
from .memory import check_collection, checked_records, checked_vector

if TYPE_CHECKING:
    import numpy as np

# Only Windows retries a refused replace; tests patch this instead of os.name, which also selects the file lock.
_WINDOWS = os.name == "nt"


@contextmanager
def _locked(path: Path):
    """OS ownership releases the lock if a process exits during a snapshot write."""
    path.parent.mkdir(parents=True, exist_ok=True)  # Another process may have removed the whole directory.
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
    norms: "np.ndarray | None" = None


def _stamp(path: Path):
    """What identifies one written snapshot. Every write replaces the file, so a new snapshot has a new inode."""
    info = os.stat(path)
    return info.st_ino, info.st_mtime_ns, info.st_size


def _replace(source: Path, target: Path, attempts: int = 10) -> None:
    # Windows scanners and indexers briefly open new files without delete sharing.
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not _WINDOWS or attempt == attempts - 1:
                raise
            time.sleep(min(0.05 * 2 ** attempt, 1.0))


class NumpyVectorStore:
    """Keeps each collection's latest snapshot in memory and reloads it only when its file changes.

    Every mutation is on disk when it returns, so another process (or another instance in this one) that writes
    or removes a collection file is seen at the next read."""

    def __init__(self, directory: str | Path):
        try:
            import numpy
        except ImportError as exc:
            raise MissingDependencyError("ihub-vectorstore[numpy]") from exc
        self._np = numpy
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._cache: dict[Path, tuple[tuple, _Snapshot]] = {}
        self._cache_lock = Lock()

    def _path(self, name) -> Path:
        return self.directory / (hashlib.sha256(name.encode()).hexdigest() + ".npz")

    def _load(self, path: Path) -> _Snapshot:
        with self._np.load(path, allow_pickle=False) as snapshot:
            header = json.loads(snapshot["header"].item())
            matrix = snapshot["vectors"]
        matrix.flags.writeable = False
        return _Snapshot(Collection(**header["spec"]), header["ids"], header["metadata"], matrix)

    def _snapshot(self, path: Path) -> _Snapshot:
        """The snapshot the file holds now: the cached copy while the file is unchanged, else a fresh load."""
        try:
            stamp = _stamp(path)
        except FileNotFoundError as exc:
            with self._cache_lock:
                self._cache.pop(path, None)
            raise KeyError("Unknown vector collection") from exc
        with self._cache_lock:
            cached = self._cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        with _locked(path.with_suffix(".lock")):
            try:
                stamp = _stamp(path)
                data = self._load(path)
            except FileNotFoundError as exc:
                raise KeyError("Unknown vector collection") from exc
        self._remember(path, stamp, data)
        return data

    def _remember(self, path: Path, stamp, data: _Snapshot):
        with self._cache_lock:
            self._cache[path] = (stamp, data)

    def _save(self, path: Path, data: _Snapshot):
        header = json.dumps({"spec": asdict(data.spec), "ids": data.ids, "metadata": data.metadata}, allow_nan=False)
        with NamedTemporaryFile(dir=self.directory, delete=False) as stream:
            temp = Path(stream.name)
        try:
            with temp.open("wb") as stream:
                self._np.savez(stream, header=header, vectors=data.matrix)
                stream.flush()
                os.fsync(stream.fileno())
            _replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        data.matrix.flags.writeable = False
        self._remember(path, _stamp(path), data)

    def _current(self, path: Path) -> _Snapshot:
        """Call with the collection's lock held."""
        try:
            stamp = _stamp(path)
        except FileNotFoundError as exc:
            raise KeyError("Unknown vector collection") from exc
        with self._cache_lock:
            cached = self._cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        data = self._load(path)
        self._remember(path, stamp, data)
        return data

    def ensure_collection(self, name: str, dimensions: int, metric: Metric, embedding_model: str) -> Collection:
        spec = Collection(name, dimensions, metric, embedding_model)
        path = self._path(name)
        try:
            check_collection(self._snapshot(path).spec, spec)
            return spec
        except KeyError:
            pass
        with _locked(path.with_suffix(".lock")):
            if path.exists():
                check_collection(self._current(path).spec, spec)
            else:
                matrix = self._np.empty((0, dimensions), dtype=self._np.float32)
                self._save(path, _Snapshot(spec, [], [], matrix))
        return spec

    def upsert(self, name: str, records: Sequence[VectorRecord]) -> None:
        path = self._path(name)
        with _locked(path.with_suffix(".lock")):
            data = self._current(path)
            changes = checked_records(data.spec, records)
            if not changes:
                return
            ids = sorted(set(data.ids) | changes.keys())
            old = {key: i for i, key in enumerate(data.ids)}
            matrix = self._np.empty((len(ids), data.spec.dimensions), dtype=self._np.float32)
            kept = [(i, old[key]) for i, key in enumerate(ids) if key not in changes]
            if kept:
                rows, sources = zip(*kept)
                matrix[list(rows)] = data.matrix[list(sources)]
            metadata = [data.metadata[old[key]] if key not in changes else dict(changes[key].metadata) for key in ids]
            with self._np.errstate(over="ignore", under="ignore"):
                for i, key in enumerate(ids):
                    if key in changes:
                        matrix[i] = changes[key].vector
            if not self._np.isfinite(matrix).all() or (data.spec.metric == "cosine" and not matrix.any(axis=1).all()):
                raise ValueError("Vector cannot be represented in the collection as float32")
            self._save(path, _Snapshot(data.spec, ids, metadata, matrix))

    def delete(self, name: str, ids: Sequence[str]) -> None:
        path = self._path(name)
        remove = set(ids)
        with _locked(path.with_suffix(".lock")):
            data = self._current(path)
            keep = [i for i, key in enumerate(data.ids) if key not in remove]
            if len(keep) < len(data.ids):
                self._save(path, _Snapshot(data.spec, [data.ids[i] for i in keep],
                                           [data.metadata[i] for i in keep], data.matrix[keep]))

    def get(self, name: str, ids: Sequence[str] | None = None) -> list[VectorRecord]:
        data = self._snapshot(self._path(name))
        positions = {key: i for i, key in enumerate(data.ids)}
        indices = range(len(data.ids)) if ids is None else (positions[k] for k in ids if k in positions)
        return [VectorRecord(data.ids[i], tuple(data.matrix[i].tolist()), dict(data.metadata[i])) for i in indices]

    def ids(self, name: str) -> list[str]:
        return list(self._snapshot(self._path(name)).ids)

    def count(self, name: str) -> int:
        return len(self._snapshot(self._path(name)).ids)

    def query(self, name: str, vector: Sequence[float], k: int, where: Filter | None = None) -> list[VectorHit]:
        data = self._snapshot(self._path(name))
        probe = self._np.asarray(checked_vector(data.spec, vector), dtype=self._np.float64)
        if where is None:
            indices = None
            if not data.ids or k <= 0:
                return []
        else:
            indices = [i for i, meta in enumerate(data.metadata) if matches(where, meta)]
            if not indices or k <= 0:
                return []
        matrix = data.matrix if indices is None else data.matrix[indices]
        if data.spec.metric == "euclidean":
            scores = -self._np.linalg.norm(matrix.astype(self._np.float64) - probe, axis=1)
        elif data.spec.metric == "cosine":
            if data.norms is None:
                # Row norms are computed once per snapshot, in float64 so they match a float64 recomputation.
                data.norms = self._np.linalg.norm(data.matrix.astype(self._np.float64), axis=1)
            norms = data.norms if indices is None else data.norms[indices]
            unit = (probe / self._np.linalg.norm(probe)).astype(self._np.float32)
            scores = (matrix @ unit) / norms
        else:
            # A float32 probe keeps the product in the stored matrix instead of a float64 copy of it.
            scores = matrix @ probe.astype(self._np.float32)
        # Snapshot rows are in ID order. Stable sorting also resolves ties at the kth row.
        best = self._np.argsort(-scores, kind="stable")[:k]
        position = (lambda j: j) if indices is None else (lambda j: indices[j])
        return [VectorHit(data.ids[position(j)], float(scores[j]), dict(data.metadata[position(j)])) for j in best]
