"""The value words of a catalog, found in a question by lookup.

A value mapping gives stored codes business labels and the synonyms people use for them. A question names a
value by any of the three. This module indexes them once for a catalog's content (`lexicon`), so finding the
ones a question names costs a dictionary lookup per word of the question, whatever the number of mappings and
values. Dataset ranking, the planners and the plan check all read the same index, so they agree on what a word
means.

Labels and synonyms match in any case; a stored code matches exactly as written and only when it has two or
more characters. A phrase matches whole words: it is not found inside a longer word or next to `&`. A phrase
with no letter or digit is not looked for.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .model import Model, value_groups

# A word of a phrase or question: `&` joins it, as in "P&C".
_WORD = re.compile(r"[\w&]+")
NEGATION = re.compile(r"\b(without|no|not|excluding|except)\b[\w\s]{0,20}$", re.I)
# Lexicons kept: the published catalog and a few open drafts.
_KEPT = 4


@dataclass(frozen=True)
class Entry:
    """One phrase of one mapping: a label or synonym, which stands for every code of its label, or a code."""
    mapping: str
    label: str
    phrase: str
    literals: tuple[str, ...]  # the codes the phrase stands for
    group: tuple[str, ...]  # every code of the label
    exact: bool  # a stored code: matched as written
    order: tuple[int, int]  # the label's place in the mapping, then label, synonyms and codes in turn
    lead: str = ""  # characters of the phrase before its first word and after its last, as in "(none)"
    tail: str = ""


@dataclass(frozen=True)
class Found:
    start: int
    end: int
    entry: Entry


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


class Lexicon:
    """Every phrase of every value mapping of one catalog, and the fields each mapping is used by."""

    def __init__(self, model: Model):
        self._phrases: dict[tuple[str, ...], list[Entry]] = {}
        self._codes: dict[tuple[str, ...], list[Entry]] = {}
        self._reach: dict[str, int] = {}  # a first word, folded, to the most words of a phrase that starts with it
        self._named: dict[str, dict[str, str]] = {}  # mapping to {folded label or synonym: label}
        self._groups: dict[str, dict[str, list[str]]] = {}
        self._labels: dict[str, dict[str, str]] = {}  # mapping to {code: its label}
        self.ambiguous: dict[str, list[tuple[str, list[str]]]] = {}  # mapping to [(phrase, the labels it names)]
        self.fields: dict[str, list[tuple[str, str]]] = {}
        for mapping in model.all("value_mapping"):
            self._add(mapping)
        for ds in model.datasets():
            for f in ds["fields"]:
                if f.get("value_mapping"):
                    self.fields.setdefault(f["value_mapping"], []).append((ds["name"], f["name"]))

    def _add(self, mapping: dict) -> None:
        name = mapping["name"]
        groups = {label: [str(c) for c in codes] for label, codes in value_groups(mapping).items()}
        synonyms: dict[str, set[str]] = {}
        for v in mapping["values"]:
            synonyms.setdefault(v["label"], set()).update(v.get("synonyms") or [])
        self._groups[name] = groups
        self._labels[name] = {code: label for label, codes in groups.items() for code in codes}
        named = self._named.setdefault(name, {})
        labels_of: dict[str, list[str]] = {}
        for place, (label, codes) in enumerate(groups.items()):
            group = tuple(codes)
            phrases = [label, *sorted(synonyms[label])]
            for turn, phrase in enumerate(phrases):
                self._index(self._phrases, Entry(name, label, phrase, group, group, False, (place, turn)), fold=True)
                if _fold(phrase):
                    named.setdefault(_fold(phrase), label)
                    known = labels_of.setdefault(_fold(phrase), [])
                    if label not in known:
                        known.append(label)
            for turn, code in enumerate(codes, len(phrases)):
                if len(code) >= 2:
                    self._index(self._codes, Entry(name, label, code, (code,), group, True, (place, turn)), fold=False)
        shared = [(phrase, labels) for phrase, labels in labels_of.items() if len(labels) > 1]
        if shared:
            self.ambiguous[name] = shared

    def _index(self, into: dict, entry: Entry, *, fold: bool) -> None:
        words = list(_WORD.finditer(entry.phrase))
        if not words:
            return
        lead, tail = entry.phrase[:words[0].start()], entry.phrase[words[-1].end():]
        if lead or tail:
            entry = Entry(entry.mapping, entry.label, entry.phrase, entry.literals, entry.group, entry.exact,
                          entry.order, lead, tail)
        key = tuple(w.group(0).casefold() if fold else w.group(0) for w in words)
        into.setdefault(key, []).append(entry)
        first = key[0].casefold()
        self._reach[first] = max(self._reach.get(first, 0), len(key))

    # ------------------------------------------------------------ lookups

    def found(self, question: str) -> list[Found]:
        """Every place the question names a value, overlaps included: one item per phrase and mapping."""
        words = [(m.start(), m.end(), m.group(0)) for m in _WORD.finditer(question)]
        folded = [text.casefold() for _, _, text in words]
        out = []
        for i, first in enumerate(folded):
            for n in range(1, min(self._reach.get(first, 0), len(words) - i) + 1):
                start, end = words[i][0], words[i + n - 1][1]
                for entry in self._phrases.get(tuple(folded[i:i + n]), ()):
                    if self._written(question, start, end, entry):
                        out.append(Found(start - len(entry.lead), end + len(entry.tail), entry))
                for entry in self._codes.get(tuple(text for _, _, text in words[i:i + n]), ()):
                    if self._written(question, start, end, entry):
                        out.append(Found(start - len(entry.lead), end + len(entry.tail), entry))
        return out

    @staticmethod
    def _written(question: str, start: int, end: int, entry: Entry) -> bool:
        """Whether the words found are the phrase as written: the same characters between and around them."""
        start, end = start - len(entry.lead), end + len(entry.tail)
        if start < 0 or end > len(question):
            return False
        text = question[start:end]
        if entry.exact:
            if text != entry.phrase:
                return False
        elif _fold(text) != _fold(entry.phrase):
            return False
        # A phrase that starts or ends with punctuation still stands apart from the words around it.
        before, after = question[start - 1:start], question[end:end + 1]
        return not (entry.lead and _WORD.fullmatch(before)) and not (entry.tail and _WORD.fullmatch(after))

    def resolve(self, mapping: str, text) -> tuple[str, list[str]] | None:
        """(label, its codes) when `text` is a label or synonym of the mapping, in any case, or one of its codes
        in another case that only one code matches. None for a stored code as written, and for anything else."""
        codes = self._labels.get(mapping)
        if codes is None or not isinstance(text, str) or text in codes:
            return None
        label = self._named[mapping].get(_fold(text))
        if label is not None:
            return label, list(self._groups[mapping][label])
        alike = [code for code in codes if code.casefold() == text.casefold()]
        return (codes[alike[0]], alike) if len(alike) == 1 else None

    def is_code(self, mapping: str, text) -> bool:
        return str(text) in self._labels.get(mapping, {})


_kept = None


def lexicon(model: Model) -> Lexicon:
    """The lexicon of a model's content, built once and kept while the content is in use."""
    global _kept
    from .retrieval import _Kept, model_key  # retrieval reads the cards, which read this module
    if _kept is None:
        _kept = _Kept(_KEPT)
    return _kept.get(model_key(model), lambda: Lexicon(model))


def bind(question: str, model: Model, base: dict, consumed: list[tuple[int, int]]):
    """The values the question names that `base` or a dataset one relationship away can filter on.

    The longest phrases are taken first, a field of `base` before one across a relationship, and a part of the
    question is read once: `consumed` holds the spans already taken and gains the ones taken here. Yields
    (relationship name or None for the base, field, matched codes, all codes of the label, negated,
    explanation)."""
    found = lexicon(model).found(question)
    if not found:
        return
    scopes = [(None, base)] + [(r["name"], model.dataset(other)) for r, other in model.relationships_of(base["name"])]
    wanted = {item.entry.mapping for item in found}
    places: dict[str, list[tuple[int, int, str | None, str]]] = {}
    for at, (scope, ds) in enumerate(scopes):
        for number, f in enumerate(ds["fields"] if ds else ()):
            if f.get("value_mapping") in wanted:
                places.setdefault(f["value_mapping"], []).append((at, number, scope, f["name"]))
    candidates = []
    for item in found:
        for at, number, scope, field_name in places.get(item.entry.mapping, ()):
            # Longest phrase first, the base before a related dataset, then the catalog's own order.
            rank = (-len(item.entry.phrase), scope is not None, at, number, item.entry.order, item.start)
            candidates.append((rank, item, scope, field_name))
    candidates.sort(key=lambda c: c[0])
    for _, item, scope, field_name in candidates:
        if any(item.start < end and item.end > start for start, end in consumed):
            continue
        consumed.append((item.start, item.end))
        negated = bool(NEGATION.search(question[:item.start]))
        entry = item.entry
        how = f'"{question[item.start:item.end]}" → {entry.label} ({", ".join(entry.literals)})'
        yield scope, field_name, list(entry.literals), list(entry.group), negated, how
