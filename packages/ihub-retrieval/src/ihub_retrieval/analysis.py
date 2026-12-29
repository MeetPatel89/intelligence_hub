"""Words as search reads them: one reader, in the app, for documents and questions alike.

Whatever holds the index (SQLite FTS5, a PostgreSQL `tsvector`, a SQL Server full-text index) is given text this
module has already read, and indexes it word for word. So a question finds the same documents on every
database, a word compared outside the index (`terms`) is the word the index holds, and none of the databases'
own stemmers and stop lists, which disagree, is used.

Reading a text:

1. Unicode forms are folded (NFKC), accents dropped and case folded, so `Café`, `CAFE` and `cafe` are one word.
2. A possessive `'s` is dropped.
3. Words are runs of letters and digits. An identifier is read in its parts and, in a document, whole as well:
   `termination_date`, `terminationDate` and `TerminationDate` all read `termination`, `date`, and a document
   also holds `terminationdate` for a question that writes it as one word. Letters and digits part where both
   sides are at least two long (`Order00003`, `AH01`), so `A2345678` and `p53` stay whole.
4. Each word is stemmed by the Snowball English stemmer (the `snowballstemmer` library; PostgreSQL's `english`
   configuration is the same algorithm). Numbers and one- and two-letter words are left as they are.

Stop words are data (`stopwords/`): the Snowball English list as PostgreSQL ships it, and the few words people
ask with. They are left out of what is asked, never out of what is indexed.

English only: the stemmer and the stop list are the two things to change for another language.
"""
from __future__ import annotations

from importlib import resources
import re
from threading import Lock
import unicodedata

import snowballstemmer

LANGUAGE = "english"
# A chunk is letters and digits, with underscores inside: what an identifier is written as.
_CHUNK = re.compile(r"[^\W_]+(?:_+[^\W_]+)*")
_POSSESSIVE = re.compile(r"(?<=[^\W_])['’]s\b", re.IGNORECASE)
# The pieces of one run of letters and digits, by the shape of the run (U an upper-case letter, D a digit, l any
# other letter): an acronym before a capitalised word (`HTTP` in `HTTPServer`), a word, an acronym, a number.
_PIECES = re.compile(r"U+(?=Ul)|U?l+|U+|D+")
# A word is at most this long. A longer run of letters and digits (a hash, encoded data) is cut there, in
# documents and questions alike, so every database can hold it as a key.
MAX_WORD = 64
# Chunks whose reading is remembered. Text repeats its words, so nearly every chunk of a card is found here.
_REMEMBERED = 200_000


def _listed(name: str) -> frozenset[str]:
    text = resources.files(__package__).joinpath("stopwords", name).read_text(encoding="utf-8")
    return frozenset(word for line in text.splitlines() if (word := line.strip().lower()))


STOP_WORDS = _listed("english.stop") | _listed("requests.stop")

_stemmer = snowballstemmer.stemmer(LANGUAGE)
_stem_lock = Lock()  # the stemmer keeps the word it is working on
_chunks: dict[str, tuple[tuple[tuple[str, str], ...], str | None]] = {}


def stem(word: str) -> str:
    """A folded word as the index holds it."""
    if len(word) <= 2 or not word.isalpha():
        return word
    with _stem_lock:
        return _stemmer.stemWord(word)


def _fold(text: str) -> str:
    """One spelling for every Unicode form of a word. Case is kept: it says where an identifier parts."""
    if text.isascii():
        return text
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    return "".join(c for c in text if not unicodedata.combining(c))


def _parts(run: str) -> list[str]:
    """The parts of a run of letters and digits: where case changes and where letters meet digits. A run with
    a part of one character (`p53`, `A2345678`, `CYP2D6`, `iPhone`) is a code or a name, and stays whole. The
    `s` of a plural acronym (`LOAs`, `userIDs`) belongs to the acronym."""
    if run.isalpha() and (run.islower() or run.isupper()) or run.isdecimal():
        return [run]
    shape = "".join("D" if c.isdecimal() else "U" if c.isupper() else "l" for c in run)
    at = shape.find("UUl")
    while at >= 0:
        if run[at + 2] == "s" and shape[at + 3:at + 4] != "l":
            shape = shape[:at + 2] + "U" + shape[at + 3:]
        at = shape.find("UUl", at + 1)
    pieces = [run[found.start():found.end()] for found in _PIECES.finditer(shape)]
    return [run] if len(pieces) > 1 and any(len(piece) < 2 for piece in pieces) else pieces


def _read_chunk(chunk: str) -> tuple[tuple[tuple[str, str], ...], str | None]:
    """((word, stem) of each part, the chunk as one word when it has several parts)."""
    known = _chunks.get(chunk)
    if known is not None:
        return known
    parts = [part.casefold()[:MAX_WORD] for run in chunk.split("_") if run for part in _parts(run)]
    pairs = tuple((part, stem(part)) for part in parts)
    whole = "".join(parts)[:MAX_WORD] if len(parts) > 1 else None
    if len(_chunks) >= _REMEMBERED:
        _chunks.clear()
    _chunks[chunk] = pairs, whole
    return pairs, whole


def tokens(text: str) -> tuple[tuple[str, str], ...]:
    """The words of a text in reading order, each as (word, stem)."""
    text = _POSSESSIVE.sub("", _fold(text))
    return tuple(pair for chunk in _CHUNK.findall(text) for pair in _read_chunk(chunk)[0])


def indexed(text: str) -> str:
    """A document's text as the index holds it: its stems in reading order, and each identifier of several
    parts once more as one word. Letters, digits and spaces only, so every database splits it the same way."""
    text = _POSSESSIVE.sub("", _fold(text))
    out = []
    for chunk in _CHUNK.findall(text):
        pairs, whole = _read_chunk(chunk)
        out.extend(stemmed for _, stemmed in pairs)
        if whole is not None:
            out.append(whole)
    return " ".join(out)


def terms(text: str, *, stop: bool = True) -> frozenset[str]:
    """The stems of a text's words, as the index holds them. Stop words are left out unless `stop` is false."""
    return frozenset(stemmed for word, stemmed in tokens(text) if not (stop and word in STOP_WORDS))


def spelled(text: str) -> dict[str, str]:
    """Each stem of a text (`terms`) with the first word of the text that has it, in reading order: what to
    show a person in place of a stem, and the terms of a question in the order it gives them."""
    found: dict[str, str] = {}
    for word, stemmed in tokens(text):
        if word not in STOP_WORDS:
            found.setdefault(stemmed, word)
    return found


def asked(text: str) -> tuple[str, ...]:
    """The terms a question is searched by: its stems in reading order, each once, stop words left out."""
    return tuple(spelled(text))
