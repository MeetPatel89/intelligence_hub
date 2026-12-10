"""Pure Python exact search and shared collection validation."""

from collections.abc import Collection as Ids, Sequence
from dataclasses import dataclass, field
import math
from threading import RLock

from ihub_core import Collection, Filter, Metric, VectorHit, VectorRecord, matches


def check_collection(actual: Collection, requested: Collection) -> None:
    if actual != requested:
        raise ValueError("Collection dimensions, metric or embedding model differ from the stored definition")


def checked_vector(spec: Collection, values: Sequence[float]) -> tuple[float, ...]:
    vector = tuple(float(x) for x in values)
    if len(vector) != spec.dimensions or not all(map(math.isfinite, vector)):
        raise ValueError("Vector must have the collection dimensions and finite coordinates")
    if spec.metric == "cosine" and not any(vector):
        raise ValueError("Cosine requires a nonzero vector")
    return vector


def checked_records(spec: Collection, records: Sequence[VectorRecord]) -> dict[str, VectorRecord]:
    result = {}
    for record in records:
        if not isinstance(record.id, str) or not record.id:
            raise ValueError("A vector record needs a nonempty string ID")
        metadata = dict(record.metadata)
        for key, value in metadata.items():
            if not isinstance(key, str) or not isinstance(value, (str, int, float, bool, type(None))):
                raise ValueError("Metadata must contain string keys and scalar values")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Metadata numbers must be finite")
        result[record.id] = VectorRecord(record.id, checked_vector(spec, record.vector), metadata)
    return result


def score(metric: Metric, left, right) -> float:
    if metric == "euclidean":
        return -math.dist(left, right)
    if metric == "cosine":
        left_norm, right_norm = math.hypot(*left), math.hypot(*right)
        return math.fsum((x / left_norm) * (y / right_norm) for x, y in zip(left, right))
    return math.sumprod(left, right)


@dataclass
class _Data:
    spec: Collection
    records: dict[str, VectorRecord] = field(default_factory=dict)


class InMemoryVectorStore:
    def __init__(self):
        self._collections: dict[str, _Data] = {}
        self._lock = RLock()

    def ensure_collection(self, name: str, dimensions: int, metric: Metric, embedding_model: str) -> Collection:
        spec = Collection(name, dimensions, metric, embedding_model)
        with self._lock:
            check_collection(self._collections.setdefault(name, _Data(spec)).spec, spec)
        return spec

    def upsert(self, name: str, records: Sequence[VectorRecord]) -> None:
        with self._lock:
            data = self._collections[name]
            data.records.update(checked_records(data.spec, records))

    def delete(self, name: str, ids: Sequence[str]) -> None:
        with self._lock:
            records = self._collections[name].records
            for key in ids:
                records.pop(key, None)

    def get(self, name: str, ids: Sequence[str] | None = None) -> list[VectorRecord]:
        with self._lock:
            records = self._collections[name].records
            selected = (records[i] for i in (sorted(records) if ids is None else ids) if i in records)
            return [VectorRecord(r.id, r.vector, dict(r.metadata)) for r in selected]

    def ids(self, name: str) -> list[str]:
        with self._lock:
            return sorted(self._collections[name].records)

    def has(self, name: str, ids: Ids[str]) -> set[str]:
        with self._lock:
            records = self._collections[name].records
            return {key for key in ids if key in records}

    def count(self, name: str) -> int:
        with self._lock:
            return len(self._collections[name].records)

    def query(self, name: str, vector: Sequence[float], k: int, where: Filter | None = None,
              ids: Ids[str] | None = None) -> list[VectorHit]:
        with self._lock:
            data = self._collections[name]
            probe = checked_vector(data.spec, vector)
            records = data.records.values() if ids is None else [data.records[i] for i in set(ids) if i in data.records]
            hits = [VectorHit(r.id, score(data.spec.metric, probe, r.vector), dict(r.metadata))
                    for r in records if matches(where, r.metadata)]
        return sorted(hits, key=lambda h: (-h.score, h.id))[:max(0, k)]
