"""BM25F: how well a document matches the words of a question, the same wherever the index is kept.

BM25 with fields (Robertson and Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond", 2009). A
document has what it is called, what it says, and example questions it answers. For each word of the question:

- How often the document holds it is counted per field, scaled by the field's weight and by how long the field
  is next to the average of the documents that have that field (`b`: 0 ignores length, 1 scales fully), and
  the fields are added.
- That count saturates, `tf / (k1 + tf)`: a second occurrence adds less than the first.
- The result is weighted by how rare the word is, `ln(1 + (N - n + 0.5) / (n + 0.5))`, where `n` of the
  index's `N` documents hold the word in any field.

A name is a field of its own, so a card of 8,000 characters does not hide what it is called. Names are scaled
by length less than the body is: a name that is the words asked comes before a longer name that contains
them, which is how a table is told from the relationships named after it. Rarity is counted over whole
documents, so a word is not rare for being in few names.

Only SQLite's own rank is BM25; PostgreSQL's has no rarity and SQL Server's is another formula. So the index
offers candidates and this function ranks them, on every database alike.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import math

from ihub_core import TextRecord, TextStatistics


@dataclass(frozen=True)
class Weights:
    """Per field, in the order names, body, examples.

    `b` is how much a field's length counts against it. Names had 0 at first; `tools/fit_search.py` showed 0.5
    to be better on catalogs it was not chosen on: a table asked for by its name came after the relationships
    whose longer names contain it."""
    weight: tuple[float, float, float] = (3.0, 1.0, 2.0)
    b: tuple[float, float, float] = (0.5, 0.75, 0.5)
    k1: float = 1.2


WEIGHTS = Weights()


def length(field: str) -> int:
    """How many words a field of a record holds."""
    return field.count(" ") + 1 if field else 0


def rarity(holders: int, documents: int) -> float:
    """BM25's weight of a word that `holders` of `documents` documents hold. Never negative."""
    holders = min(max(holders, 0), documents)
    return math.log(1 + (documents - holders + 0.5) / (holders + 0.5))


def statistics(records: Iterable[TextRecord], words: Sequence[str]) -> TextStatistics:
    """The statistics of these records alone, for ranking without an index."""
    wanted = set(words)
    documents, sums, having, holders = 0, [0, 0, 0], [0, 0, 0], dict.fromkeys(words, 0)
    for record in records:
        documents += 1
        found = set()
        for n, text in enumerate((record.names, record.body, record.examples)):
            if text:
                parts = text.split(" ")
                sums[n] += len(parts)
                having[n] += 1
                found.update(wanted.intersection(parts))
        for word in found:
            holders[word] += 1
    return TextStatistics(documents, averages(sums, having), holders)


def averages(sums: Sequence[int], having: Sequence[int]) -> tuple[float, float, float]:
    """The average length of each field over the records that have it. Counted over every record, a field few
    records have (example questions) would have an average near nothing, and the few would all count as long."""
    return tuple(total / count if count > 0 else 0.0 for total, count in zip(sums, having))


def _terms(words: Mapping[str, float], known: TextStatistics, weights: Weights):
    """What a score is made of besides a record's own counts: each word's rarity times what the word counts
    for, and each field's weight, `b` and average length."""
    documents = max(known.documents, 1)
    idf = {word: factor * rarity(known.holders.get(word, 0), documents) for word, factor in words.items()}
    return idf, [(weights.weight[n], weights.b[n], known.lengths[n] or 1.0) for n in range(3)]


def _total(idf: Mapping[str, float], counts: Mapping[str, float], k1: float) -> float:
    """A record's score from its scaled count of each word. Added in the order of the question's words, so
    the same counts give the same number however they were come by."""
    return sum(idf[word] * counts[word] / (k1 + counts[word]) for word in idf if word in counts)


def score(words: Mapping[str, float], records: Iterable[TextRecord], known: TextStatistics,
          weights: Weights | None = None) -> dict[str, float]:
    """The score of each record that holds a word, by record id. `words` gives each word of the question with
    what it counts for (1, or less for a word that stands in for a misspelt one). `weights` defaults to
    `WEIGHTS` as it is when called."""
    weights = weights or WEIGHTS
    idf, scale = _terms(words, known, weights)
    found: dict[str, float] = {}
    wanted = set(idf)
    for record in records:
        counts: dict[str, float] = {}
        for (weight, b, average), text in zip(scale, (record.names, record.body, record.examples)):
            if not text:
                continue
            parts = text.split(" ")
            held = wanted.intersection(parts)
            if not held:
                continue
            norm = weight / (1 - b + b * len(parts) / average) if b else weight
            for word in held:
                counts[word] = counts.get(word, 0.0) + norm * parts.count(word)
        if counts:
            found[record.id] = _total(idf, counts, weights.k1)
    return found


def score_counts(words: Mapping[str, float],
                 counted: Mapping[str, tuple[Sequence[int], Mapping[str, Sequence[int]]]], known: TextStatistics,
                 weights: Weights | None = None) -> dict[str, float]:
    """`score` for records whose words are already counted, as an index that keeps the counts gives them
    (`MemoryIndex.counts`): for each record id, the words in each field, and for each word of the question
    the record holds, how often in each field. The arithmetic is `score`'s, step for step, so a record has
    the same score whether its text was read or its counts were kept."""
    weights = weights or WEIGHTS
    idf, scale = _terms(words, known, weights)
    found: dict[str, float] = {}
    for key, (lengths, held) in counted.items():
        counts: dict[str, float] = {}
        for word, each in held.items():
            if word not in idf:
                continue
            total = 0.0
            for (weight, b, average), size, count in zip(scale, lengths, each):
                if count:
                    total += (weight / (1 - b + b * size / average) if b else weight) * count
            if total:
                counts[word] = total
        if counts:
            found[key] = _total(idf, counts, weights.k1)
    return found
