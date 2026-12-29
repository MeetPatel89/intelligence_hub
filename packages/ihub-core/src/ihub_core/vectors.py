"""Collection, metadata filter and exact-nearest-neighbor contracts."""

from __future__ import annotations

from collections.abc import Collection as Ids, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

type Scalar = str | int | float | bool | None
type Metric = Literal["cosine", "dot", "euclidean"]


@dataclass(frozen=True)
class Eq:
    field: str
    value: Scalar


@dataclass(frozen=True)
class In:
    field: str
    values: tuple[Scalar, ...]


@dataclass(frozen=True)
class And:
    children: tuple[Filter, ...]


@dataclass(frozen=True)
class Or:
    children: tuple[Filter, ...]


@dataclass(frozen=True)
class Not:
    child: Filter


type Filter = Eq | In | And | Or | Not


def matches(where: Filter | None, metadata: Mapping[str, Scalar]) -> bool:
    match where:
        case None:
            return True
        case Eq(key, value):
            return key in metadata and metadata[key] == value
        case In(key, values):
            return key in metadata and metadata[key] in values
        case And(children):
            return all(matches(item, metadata) for item in children)
        case Or(children):
            return any(matches(item, metadata) for item in children)
        case Not(child):
            return not matches(child, metadata)
        case _:
            raise TypeError(f"Unknown filter {type(where).__name__}")


@dataclass(frozen=True)
class Collection:
    name: str
    dimensions: int
    metric: Metric
    embedding_model: str

    def __post_init__(self):
        if not self.name or self.dimensions < 1 or not self.embedding_model:
            raise ValueError("A collection needs a name, positive dimensions and an embedding model")
        if self.metric not in ("cosine", "dot", "euclidean"):
            raise ValueError("Unsupported vector metric")


@dataclass(frozen=True)
class VectorRecord:
    id: str
    vector: tuple[float, ...]
    metadata: Mapping[str, Scalar] = field(default_factory=dict)


@dataclass(frozen=True)
class VectorHit:
    id: str
    score: float
    metadata: Mapping[str, Scalar]


class VectorStore(Protocol):
    def ensure_collection(self, name: str, dimensions: int, metric: Metric, embedding_model: str) -> Collection: ...
    def upsert(self, name: str, records: Sequence[VectorRecord]) -> None: ...

    def query(self, name: str, vector: Sequence[float], k: int, where: Filter | None = None,
              ids: Ids[str] | None = None) -> list[VectorHit]:
        """The `k` best records, of those `where` matches and, with `ids`, of those records only."""
        ...

    def delete(self, name: str, ids: Sequence[str]) -> None: ...
    def get(self, name: str, ids: Sequence[str] | None = None) -> list[VectorRecord]: ...
    def ids(self, name: str) -> list[str]: ...

    def has(self, name: str, ids: Ids[str]) -> set[str]:
        """Which of `ids` are stored, without listing the collection."""
        ...

    def count(self, name: str) -> int: ...
