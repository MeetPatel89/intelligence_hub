"""The contract of a full-text index: where the words of documents are kept, and found by.

An index holds records that were already read into words (`TextRecord`): it splits each field on spaces and
keeps every word as it is, so SQLite FTS5, a PostgreSQL `tsvector` and a SQL Server full-text index all hold
the same words. It answers which records hold a word and how common each word is. Ranking is the caller's: an
index's own rank only decides which records it offers when a word has more than were asked for.
"""
from __future__ import annotations

from collections.abc import Collection as Ids, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class TextRecord:
    """One text as the index holds it. `id` names the text (a digest of it). Each field is its words in reading
    order, separated by single spaces: letters and digits only."""
    id: str
    names: str = ""
    body: str = ""
    examples: str = ""


@dataclass(frozen=True)
class TextStatistics:
    """What ranking needs to know of the whole index: how many records it holds, the average number of words in
    each field (names, body, examples) over the records that have the field, and how many records hold each
    word asked about."""
    documents: int = 0
    lengths: tuple[float, float, float] = (0.0, 0.0, 0.0)
    holders: Mapping[str, int] = field(default_factory=dict)


class TextIndex(Protocol):
    def has(self, ids: Ids[str]) -> set[str]:
        """Which of these records the index holds."""
        ...

    def add(self, records: Sequence[TextRecord]) -> None:
        """Keep these records. One the index already holds is left as it is: an id names one text."""
        ...

    def delete(self, ids: Sequence[str]) -> None: ...
    def ids(self) -> list[str]: ...
    def count(self) -> int: ...
    def clear(self) -> None: ...

    def statistics(self, words: Sequence[str]) -> TextStatistics: ...

    def candidates(self, words: Sequence[str], limit: int, ids: Ids[str] | None = None) -> list[list[str]]:
        """For each word, the ids of up to `limit` records that hold it, the index's best first. With `ids`,
        of those records only."""
        ...

    def unsettled(self) -> set[str]:
        """Ids of records that were added but that `candidates` may not find yet, where the index is filled in
        the background. The caller matches those itself."""
        ...

    def near(self, words: Sequence[str], limit: int = 16) -> dict[str, list[str]]:
        """For each word, words the index holds that are spelt like it: those that share the most of the word's
        distinct three-letter runs, then in code point order. Only words of four letters or more that are not
        numbers are offered, and never the word itself. Every index answers alike, so a misspelt word is
        corrected the same way wherever the index is kept."""
        ...


class TextCounts(Protocol):
    """What an index that keeps how often each record holds each word offers besides `TextIndex`. Ranking then
    needs no text read again."""

    def counts(self, words: Sequence[str],
               ids: Ids[str]) -> dict[str, tuple[tuple[int, int, int], dict[str, tuple[int, int, int]]]] | None:
        """For each of these records the index holds: how many words its names, body and examples have, and
        for each of these words it holds, how often in each. None when the index cannot say now, and the
        caller reads the texts."""
        ...
