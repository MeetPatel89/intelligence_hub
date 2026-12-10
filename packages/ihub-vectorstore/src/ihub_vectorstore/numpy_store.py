"""Model-pinned float32 collections kept in immutable segments, served from memory. NumPy is loaded at construction.

A collection is a manifest (`<hash>.json`) naming its segments (`<hash>.<n>.npz`). A write adds a segment holding
only the records it changes and replaces the manifest, so what a write puts on disk grows with the write, not with
the collection. Rows an upsert or delete retires are listed as dead in the manifest. A new segment is merged into
the ones before it while they are less than `MERGE_RATIO` times its size, which keeps the number of segments
logarithmic and rewrites each record a logarithmic number of times.
"""

from collections.abc import Collection as Ids, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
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


# A segment is merged into those before it until the one before is at least this many times its size.
MERGE_RATIO = 2
# More segments than this (many small writes that never met the ratio) are merged into one.
MAX_SEGMENTS = 24
# A segment more than this share dead is rewritten without its dead rows.
DEAD_SHARE = 0.5
# A reader that finds a segment gone (another process merged it away) reads the manifest again, this many times.
READ_ATTEMPTS = 5


class _Segment:
    """One immutable segment file: rows in ID order. Vectors, norms and the ID lookup are built when first used."""

    def __init__(self, store: "NumpyVectorStore", path: Path, spec: Collection, ids: list[str], metadata: list[dict]):
        self.store, self.path, self.spec, self.ids, self.metadata = store, path, spec, ids, metadata
        self._matrix = self._norms = self._rows = None
        self._lock = Lock()

    @property
    def matrix(self) -> "np.ndarray":
        with self._lock:
            if self._matrix is None:
                self._matrix = self.store._vectors(self.path)
            return self._matrix

    @property
    def norms(self) -> "np.ndarray":
        matrix = self.matrix
        with self._lock:
            if self._norms is None:
                # Row norms are computed once per segment, in float64 so they match a float64 recomputation.
                self._norms = self.store._np.linalg.norm(matrix.astype(self.store._np.float64), axis=1)
            return self._norms

    @property
    def rows(self) -> dict[str, int]:
        with self._lock:
            if self._rows is None:
                self._rows = {key: row for row, key in enumerate(self.ids)}
            return self._rows


@dataclass
class _Part:
    """A segment as the manifest lists it: its file, its row count and the rows that no longer count."""
    file: str
    rows: int
    dead: list[int] = field(default_factory=list)

    @property
    def live(self) -> int:
        return self.rows - len(self.dead)


class _State:
    """A collection as one manifest describes it. An ID is live in at most one segment."""

    def __init__(self, spec: Collection, parts: list[_Part], segments: list[_Segment], following: int):
        self.spec, self.parts, self.segments, self.following = spec, parts, segments, following
        self.dead = [frozenset(part.dead) for part in parts]
        self._ids: list[str] | None = None
        self._lock = Lock()

    def find(self, key: str) -> tuple[int, int] | None:
        """The segment and row of a live ID. Newer segments are asked first: recent writes are looked up most."""
        for number in range(len(self.parts) - 1, -1, -1):
            row = self.segments[number].rows.get(key)
            if row is not None and row not in self.dead[number]:
                return number, row
        return None

    @property
    def ids(self) -> list[str]:
        with self._lock:
            if self._ids is None:
                self._ids = sorted(key for segment, dead in zip(self.segments, self.dead)
                                   for row, key in enumerate(segment.ids) if row not in dead)
            return self._ids

    @property
    def count(self) -> int:
        return sum(part.live for part in self.parts)


def _stamp(path: Path):
    """What identifies one written file. Every write replaces the file, so a new one has a new inode."""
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
    """Keeps each collection's segments in memory and reads only what another writer added or replaced.

    Every mutation is on disk when it returns, so another process (or another instance in this one) that writes
    or removes a collection is seen at the next read. A collection written by an earlier version, one
    `<hash>.npz` file, is read as its first segment."""

    def __init__(self, directory: str | Path):
        try:
            import numpy
        except ImportError as exc:
            raise MissingDependencyError("ihub-vectorstore[numpy]") from exc
        self._np = numpy
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._cache: dict[Path, tuple[tuple, _State]] = {}
        self._segments: dict[Path, tuple[tuple, _Segment]] = {}
        self._cache_lock = Lock()

    # ------------------------------------------------------------ files

    def _path(self, name) -> Path:
        """The collection's file as an earlier version wrote it. Its manifest, segments and lock share the stem."""
        return self.directory / (hashlib.sha256(name.encode()).hexdigest() + ".npz")

    def _load(self, path: Path) -> _Segment:
        """A segment's IDs and metadata. Its vectors are read when first needed (`_vectors`)."""
        with self._np.load(path, allow_pickle=False) as archive:
            header = json.loads(archive["header"].item())
        return _Segment(self, path, Collection(**header["spec"]), header["ids"], header["metadata"])

    def _vectors(self, path: Path) -> "np.ndarray":
        with self._np.load(path, allow_pickle=False) as archive:
            matrix = archive["vectors"]
        matrix.flags.writeable = False
        return matrix

    def _write(self, path: Path, fill) -> None:
        """Write a file whole or not at all: a temporary file in the same directory, flushed, then renamed."""
        with NamedTemporaryFile(dir=self.directory, delete=False) as stream:
            temp = Path(stream.name)
        try:
            with temp.open("wb") as stream:
                fill(stream)
                stream.flush()
                os.fsync(stream.fileno())
            _replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def _segment(self, path: Path) -> _Segment:
        """The segment a file holds, read once for as long as the file is the same."""
        stamp = _stamp(path)
        with self._cache_lock:
            kept = self._segments.get(path)
        if kept and kept[0] == stamp:
            return kept[1]
        segment = self._load(path)
        with self._cache_lock:
            self._segments[path] = (stamp, segment)
        return segment

    def _add_segment(self, name: str, number: int, spec: Collection, ids: list[str], metadata: list[dict],
                     matrix: "np.ndarray") -> _Part:
        path = self._path(name).with_suffix(f".{number}.npz")
        header = json.dumps({"spec": asdict(spec), "ids": ids, "metadata": metadata}, allow_nan=False)
        self._write(path, lambda stream: self._np.savez(stream, header=header, vectors=matrix))
        matrix.flags.writeable = False
        segment = _Segment(self, path, spec, ids, metadata)
        segment._matrix = matrix
        with self._cache_lock:
            self._segments[path] = (_stamp(path), segment)
        return _Part(path.name, len(ids))

    # ------------------------------------------------------------ state

    def _forget(self, name: str, keep: frozenset[Path] = frozenset()) -> None:
        """Drop what is held of the collection's segments, except `keep`."""
        stem = self._path(name).stem
        for path in [p for p in self._segments if p.name.split(".")[0] == stem and p not in keep]:
            del self._segments[path]

    def _identity(self, name: str) -> tuple:
        """Which manifest the collection has now: its own, or an earlier version's single file."""
        legacy = self._path(name)
        try:
            return ("manifest", *_stamp(legacy.with_suffix(".json")))
        except FileNotFoundError:
            pass
        try:
            return ("file", *_stamp(legacy))
        except FileNotFoundError as exc:
            with self._cache_lock:
                self._cache.pop(legacy, None)
                self._forget(name)
            raise KeyError("Unknown vector collection") from exc

    def _read(self, name: str, identity: tuple) -> _State:
        legacy = self._path(name)
        if identity[0] == "file":
            segment = self._segment(legacy)
            return _State(segment.spec, [_Part(legacy.name, len(segment.ids))], [segment], 1)
        manifest = json.loads(legacy.with_suffix(".json").read_text())
        parts = [_Part(p["file"], p["rows"], list(p["dead"])) for p in manifest["segments"]]
        segments = [self._segment(self.directory / part.file) for part in parts]
        return _State(Collection(**manifest["spec"]), parts, segments, manifest["next"])

    def _remember(self, name: str, identity: tuple, state: _State) -> None:
        with self._cache_lock:
            self._cache[self._path(name)] = (identity, state)
            self._forget(name, frozenset(segment.path for segment in state.segments))

    def _state(self, name: str) -> _State:
        """The collection as it is on disk now: the kept state while its manifest is unchanged, else a fresh read.
        A manifest replaced between reading it and reading its segments is read again."""
        for _ in range(READ_ATTEMPTS):
            identity = self._identity(name)
            with self._cache_lock:
                cached = self._cache.get(self._path(name))
            if cached and cached[0] == identity:
                return cached[1]
            try:
                with _locked(self._path(name).with_suffix(".lock")):
                    identity = self._identity(name)
                    state = self._read(name, identity)
            except FileNotFoundError:
                continue
            self._remember(name, identity, state)
            return state
        raise KeyError("Unknown vector collection")

    def _current(self, name: str) -> _State:
        """Call with the collection's lock held."""
        identity = self._identity(name)
        with self._cache_lock:
            cached = self._cache.get(self._path(name))
        if cached and cached[0] == identity:
            return cached[1]
        try:
            state = self._read(name, identity)
        except FileNotFoundError as exc:  # Its segments were removed without it.
            raise KeyError("Unknown vector collection") from exc
        self._remember(name, identity, state)
        return state

    def _commit(self, name: str, spec: Collection, parts: list[_Part], following: int) -> None:
        """Call with the collection's lock held. Makes `parts` the collection and removes segments it left out."""
        legacy = self._path(name)
        manifest = json.dumps({"version": 1, "spec": asdict(spec), "next": following,
                               "segments": [asdict(part) for part in parts]})
        self._write(legacy.with_suffix(".json"), lambda stream: stream.write(manifest.encode()))
        state = _State(spec, parts, [self._segment(self.directory / part.file) for part in parts], following)
        self._remember(name, self._identity(name), state)
        used = {part.file for part in parts}
        for path in (legacy, *self.directory.glob(legacy.stem + ".*.npz")):
            if path.name not in used:
                try:
                    path.unlink(missing_ok=True)
                except OSError:  # Held open by a reader on Windows: the next write removes it.
                    pass

    def _merged(self, spec: Collection, pairs: list[tuple[_Part, _Segment]]):
        """The live rows of some segments as one, in ID order."""
        np = self._np
        entries = []
        for number, (part, segment) in enumerate(pairs):
            dead = set(part.dead)
            entries += [(key, number, row) for row, key in enumerate(segment.ids) if row not in dead]
        entries.sort()
        source = np.array([e[1] for e in entries], dtype=np.int64)
        rows = np.array([e[2] for e in entries], dtype=np.int64)
        matrix = np.empty((len(entries), spec.dimensions), dtype=np.float32)
        for number, (_, segment) in enumerate(pairs):
            target = np.nonzero(source == number)[0]
            if len(target):
                matrix[target] = segment.matrix[rows[target]]
        return [e[0] for e in entries], [pairs[e[1]][1].metadata[e[2]] for e in entries], matrix

    def _compact(self, name: str, spec: Collection, parts: list[_Part], following: int) -> tuple[list[_Part], int]:
        """Drop empty segments, rewrite one that is mostly dead, and merge the newest into those before it while
        they are less than `MERGE_RATIO` times its size (all of them past `MAX_SEGMENTS`)."""
        parts = [part for part in parts if part.live]
        merge = 1
        while merge < len(parts) and parts[-merge - 1].live < MERGE_RATIO * sum(p.live for p in parts[-merge:]):
            merge += 1
        if len(parts) > MAX_SEGMENTS:
            merge = len(parts)
        groups = [[part] for part in parts[:len(parts) - merge]] + ([parts[len(parts) - merge:]] if parts else [])
        result = []
        for group in groups:
            if len(group) == 1 and len(group[0].dead) <= DEAD_SHARE * group[0].rows:
                result.append(group[0])
                continue
            pairs = [(part, self._segment(self.directory / part.file)) for part in group]
            result.append(self._add_segment(name, following, spec, *self._merged(spec, pairs)))
            following += 1
        return result, following

    # ------------------------------------------------------------ the store

    def ensure_collection(self, name: str, dimensions: int, metric: Metric, embedding_model: str) -> Collection:
        spec = Collection(name, dimensions, metric, embedding_model)
        try:
            check_collection(self._state(name).spec, spec)
            return spec
        except KeyError:
            pass
        with _locked(self._path(name).with_suffix(".lock")):
            try:
                check_collection(self._current(name).spec, spec)
            except KeyError:
                self._commit(name, spec, [], 1)
        return spec

    def upsert(self, name: str, records: Sequence[VectorRecord]) -> None:
        np = self._np
        with _locked(self._path(name).with_suffix(".lock")):
            state = self._current(name)
            changes = checked_records(state.spec, records)
            if not changes:
                return
            ids = sorted(changes)
            matrix = np.empty((len(ids), state.spec.dimensions), dtype=np.float32)
            with np.errstate(over="ignore", under="ignore"):
                for row, key in enumerate(ids):
                    matrix[row] = changes[key].vector
            if not np.isfinite(matrix).all() or (state.spec.metric == "cosine" and not matrix.any(axis=1).all()):
                raise ValueError("Vector cannot be represented in the collection as float32")
            parts = [_Part(part.file, part.rows, list(part.dead)) for part in state.parts]
            for key in ids:  # The rows these records replace no longer count.
                at = state.find(key)
                if at:
                    parts[at[0]].dead.append(at[1])
            parts.append(self._add_segment(name, state.following, state.spec, ids,
                                           [dict(changes[key].metadata) for key in ids], matrix))
            self._commit(name, state.spec, *self._compact(name, state.spec, parts, state.following + 1))

    def delete(self, name: str, ids: Sequence[str]) -> None:
        with _locked(self._path(name).with_suffix(".lock")):
            state = self._current(name)
            found = [at for key in set(ids) if (at := state.find(key))]
            if not found:
                return
            parts = [_Part(part.file, part.rows, list(part.dead)) for part in state.parts]
            for number, row in found:
                parts[number].dead.append(row)
            self._commit(name, state.spec, *self._compact(name, state.spec, parts, state.following))

    def _reading(self, name: str, read):
        """`read(state)`, again from a fresh manifest when another process merged a segment away meanwhile."""
        for _ in range(READ_ATTEMPTS):
            state = self._state(name)
            try:
                return read(state)
            except FileNotFoundError:
                with self._cache_lock:
                    self._cache.pop(self._path(name), None)
        raise KeyError("Unknown vector collection")

    def get(self, name: str, ids: Sequence[str] | None = None) -> list[VectorRecord]:
        def read(state: _State):
            found = []
            for key in (state.ids if ids is None else ids):
                at = state.find(key)
                if at:
                    segment = state.segments[at[0]]
                    found.append(VectorRecord(key, tuple(segment.matrix[at[1]].tolist()), dict(segment.metadata[at[1]])))
            return found
        return self._reading(name, read)

    def ids(self, name: str) -> list[str]:
        return list(self._state(name).ids)

    def has(self, name: str, ids: Ids[str]) -> set[str]:
        state = self._state(name)
        return {key for key in ids if state.find(key)}

    def count(self, name: str) -> int:
        return self._state(name).count

    def query(self, name: str, vector: Sequence[float], k: int, where: Filter | None = None,
              ids: Ids[str] | None = None) -> list[VectorHit]:
        return self._reading(name, lambda state: self._query(state, vector, k, where, ids))

    def _best(self, scores: "np.ndarray", k: int) -> list[int]:
        """Positions of the `k` highest scores, best first, ties by position. Only the candidates are sorted."""
        np = self._np
        if k < len(scores):
            kth = np.partition(scores, len(scores) - k)[len(scores) - k]
            candidates = np.nonzero(scores >= kth)[0]  # every tie at the kth score, in position order
            return candidates[np.argsort(-scores[candidates], kind="stable")][:k].tolist()
        return np.argsort(-scores, kind="stable").tolist()

    def _query(self, state: _State, vector, k: int, where: Filter | None, ids: Ids[str] | None) -> list[VectorHit]:
        np = self._np
        probe = np.asarray(checked_vector(state.spec, vector), dtype=np.float64)
        if k <= 0:
            return []
        chosen: dict[int, list[int]] | None = None
        if ids is not None:
            chosen = {}
            for key in set(ids):
                at = state.find(key)
                if at:
                    chosen.setdefault(at[0], []).append(at[1])
        found = []
        for number, (part, segment, dead) in enumerate(zip(state.parts, state.segments, state.dead)):
            rows = None if chosen is None else sorted(chosen.get(number, ()))  # None: every live row
            if where is not None:
                rows = [row for row in (range(part.rows) if rows is None else rows)
                        if row not in dead and matches(where, segment.metadata[row])]
            if not part.live or (rows is not None and not rows):
                continue
            # A few rows are copied out and scored; most of a segment is scored where it lies.
            whole = rows is None or 4 * len(rows) >= part.rows
            scored = segment.matrix if whole else segment.matrix[rows]
            if state.spec.metric == "euclidean":
                scores = -np.linalg.norm(scored.astype(np.float64) - probe, axis=1)
            elif state.spec.metric == "cosine":
                unit = (probe / np.linalg.norm(probe)).astype(np.float32)
                scores = (scored @ unit) / (segment.norms if whole else segment.norms[rows])
            else:
                # A float32 probe keeps the product in the stored matrix instead of a float64 copy of it.
                scores = scored @ probe.astype(np.float32)
            if rows is None:
                if dead:
                    scores[list(dead)] = -np.inf
            elif whole:
                scores = scores[rows]
            # Segment rows are in ID order, so position order is ID order: ties at the kth row go to the lower ID.
            for j in self._best(scores, k):
                row = j if rows is None else rows[j]
                if row not in dead:
                    found.append((float(scores[j]), segment.ids[row], segment.metadata[row]))
        found.sort(key=lambda hit: (-hit[0], hit[1]))
        return [VectorHit(key, score, dict(metadata)) for score, key, metadata in found[:k]]
