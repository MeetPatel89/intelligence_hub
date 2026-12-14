"""Whether a word of a question is a misspelling of a word the index holds.

The index offers the words it holds that share three-letter runs with the unknown one (`TextIndex.near`). Each
is confirmed here by edit distance (`rapidfuzz`, optimal string alignment: an insertion, a deletion, a
substitution or two neighbouring letters changing places each count one): one edit for a word of up to seven
letters, two for a longer one.

The index holds stems, and a misspelt word does not stem as the word it was meant to be: `termniated` stems to
`termniat`, three edits from `termin`. So a candidate is confirmed in one of three ways, the first that holds:

1. It is near the stem of the word as written (`licenc`, `licens`).
2. It is near the beginning of the word as written, and what follows is an ending the candidate takes:
   `termni` is one edit from `termin`, and `termin` + `ated` stems to `termin`. Without the ending, any short
   word the written one begins with (`term`) would pass.
3. One edit to the word as written gives a word that stems to it: `classiifcation` with two letters changed
   back is `classification`, which stems to `classif`.

Only a word no text holds is checked, so a correctly spelt word is never replaced, and a corrected word counts
for less than one that was asked. A word that is rightly absent from the catalog and happens to be one edit
from another (`contact`, `contract`) is searched as that other: the limit of correcting by spelling alone.
"""
from __future__ import annotations

from collections.abc import Iterable

from rapidfuzz.distance import OSA

from .analysis import MAX_WORD, stem

# A shorter word has too many neighbours one edit away, and a number is not misspelt.
MIN_LENGTH = 4
LONG = 8


def checked(word: str) -> bool:
    """Whether a word the index does not hold is looked up for a misspelling."""
    return len(word) >= MIN_LENGTH and not any(letter.isdigit() for letter in word)


def allowed(word: str) -> int:
    """Edits a word may be from the one it was meant to be."""
    return 1 if len(word) < LONG else 2


def distance(term: str, written: str, candidate: str) -> int | None:
    """Edits between a candidate and the term, or the beginning of the word as written when what follows it is
    an ending of the candidate. None when more than are allowed. The first letter must be the same: a slip
    there is rare, and without it short words have many false neighbours."""
    if not candidate or candidate[0] != term[0]:
        return None
    limit = allowed(candidate)
    best = OSA.distance(term, candidate, score_cutoff=limit)
    for size in range(max(MIN_LENGTH - 1, len(candidate) - 1), min(len(written), len(candidate) + 1) + 1):
        edits = OSA.distance(written[:size], candidate, score_cutoff=limit)
        if edits < best and stem(candidate + written[size:]) == candidate:
            best = edits
    return best if best <= limit else None


def one_edit_stems(written: str, letters: Iterable[str]) -> set[str]:
    """The stems of the words one edit from the written one: two neighbouring letters changed places, a letter
    dropped, and a letter of `letters` put in or in place of another. The first letter stays."""
    letters = sorted(set(letters))
    words = set()
    for at in range(1, len(written)):
        words.add(written[:at] + written[at + 1:])
        if at + 1 < len(written):
            words.add(written[:at] + written[at + 1] + written[at] + written[at + 2:])
        for letter in letters:
            words.add(written[:at] + letter + written[at:])
            words.add(written[:at] + letter + written[at + 1:])
    words.update(written + letter for letter in letters)
    words.discard(written)
    return {stem(word) for word in words}


def alike(term: str, written: str, candidates: Iterable[str]) -> list[tuple[str, int]]:
    """(candidate, edits) for each candidate near enough to be what was meant."""
    written = written.casefold()
    candidates = [candidate for candidate in candidates if candidate != term and candidate[:1] == term[:1]]
    found = {candidate: edits for candidate in candidates if (edits := distance(term, written, candidate)) is not None}
    unsure = [candidate for candidate in candidates if found.get(candidate, 2) > 1]
    if unsure and written.isalpha() and len(written) <= MAX_WORD:
        fixed = one_edit_stems(written, "".join(unsure))
        found.update((candidate, 1) for candidate in unsure if candidate in fixed)
    return sorted(found.items())
