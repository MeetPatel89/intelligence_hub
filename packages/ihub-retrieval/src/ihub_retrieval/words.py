"""Words as the search index reads them.

SQLite FTS5 does the reading: its `unicode61` tokenizer splits text into words and folds case and diacritics, and
its `porter` tokenizer stems them. The index (`Corpus`) is built with `TOKENIZER`, and everything here asks the
same tokenizers, so a word compared outside the index is the word the index holds.

Stop words are data (`stopwords/`): the Snowball English list as PostgreSQL ships it, and the few words people
use to ask for something. They are left out of what is asked, never out of what is indexed.
"""

from collections import OrderedDict
from importlib import resources
import sqlite3
from threading import Lock

# What the index is built with. A query is read by it too.
TOKENIZER = "porter unicode61 remove_diacritics 2"
_WORDS = "unicode61 remove_diacritics 2"
# Texts whose words are remembered, and the longest text that is.
_KEPT, _KEPT_CHARS = 65536, 2000


def _listed(name: str) -> frozenset[str]:
    text = resources.files(__package__).joinpath("stopwords", name).read_text(encoding="utf-8")
    return frozenset(word for line in text.splitlines() if (word := line.strip().lower()))


STOP_WORDS = _listed("english.stop") | _listed("requests.stop")


class _Reader:
    """Two empty FTS5 tables, one per tokenizer. A text is inserted, its words read back and the insert undone."""

    def __init__(self):
        self.lock = Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        try:
            self.db.executescript(f"""
                CREATE VIRTUAL TABLE word USING fts5(text, tokenize='{_WORDS}');
                CREATE VIRTUAL TABLE stem USING fts5(text, tokenize='{TOKENIZER}');
                CREATE VIRTUAL TABLE word_at USING fts5vocab(word, 'instance');
                CREATE VIRTUAL TABLE stem_at USING fts5vocab(stem, 'instance');""")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                f"Search needs SQLite's FTS5 extension, which this Python's SQLite ({sqlite3.sqlite_version}) "
                "was built without. Use a Python from python.org or uv.") from exc

    def read(self, texts: list[str]) -> list[tuple[tuple[str, str], ...]]:
        rows = list(enumerate(texts, 1))
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany("INSERT INTO word(rowid, text) VALUES (?, ?)", rows)
                self.db.executemany("INSERT INTO stem(rowid, text) VALUES (?, ?)", rows)
                words = self.db.execute("SELECT doc, offset, term FROM word_at").fetchall()
                stems = {(doc, offset): term for doc, offset, term in
                         self.db.execute("SELECT doc, offset, term FROM stem_at")}
            finally:
                self.db.execute("ROLLBACK")
        found: list[list[tuple[str, str]]] = [[] for _ in texts]
        for doc, offset, word in sorted(words):
            found[doc - 1].append((word, stems[doc, offset]))
        return [tuple(pairs) for pairs in found]


_reader = _Reader()
_kept: "OrderedDict[str, tuple[tuple[str, str], ...]]" = OrderedDict()
_kept_lock = Lock()


def tokens_of(texts: list[str]) -> list[tuple[tuple[str, str], ...]]:
    """The words of each text in reading order, each as (word, stem). Recent texts are remembered."""
    found: dict[str, tuple[tuple[str, str], ...]] = {}
    with _kept_lock:
        for text in texts:
            if text in _kept:
                _kept.move_to_end(text)
                found[text] = _kept[text]
    unread = [text for text in dict.fromkeys(texts) if text not in found]
    if unread:
        for text, pairs in zip(unread, _reader.read(unread)):
            found[text] = pairs
        with _kept_lock:
            for text in unread:
                if len(text) <= _KEPT_CHARS:
                    _kept[text] = found[text]
            while len(_kept) > _KEPT:
                _kept.popitem(last=False)
    return [found[text] for text in texts]


def tokens(text: str) -> tuple[tuple[str, str], ...]:
    return tokens_of([text])[0]


def terms(text: str, *, stop: bool = True) -> frozenset[str]:
    """The stems of a text's words, as the index holds them. Stop words are left out unless `stop` is false."""
    return frozenset(stem for word, stem in tokens(text) if not (stop and word in STOP_WORDS))


def spelled(text: str) -> dict[str, str]:
    """Each stem of a text (`terms`) with the first word of the text that has it, in reading order: what to
    show a person in place of a stem."""
    found: dict[str, str] = {}
    for word, stem in tokens(text):
        if word not in STOP_WORDS:
            found.setdefault(stem, word)
    return found


def match(text: str) -> str:
    """The FTS5 query for a text: any of its words, stop words left out, a stem asked for once. Empty when no
    word is left. Words are written whole, since FTS5 stems what it is asked."""
    return " OR ".join(f'"{word}"' for word in spelled(text).values())
