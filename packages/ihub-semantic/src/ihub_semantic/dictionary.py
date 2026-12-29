"""Populate the catalog from a data dictionary: a file that names domains, tables and columns and says what
each means.

A project that has such a file (a spreadsheet, the export of a modelling tool, a JSON document) starts from it
instead of building each dataset by hand. The app's readers turn the file into `Sheet`s of rows
(`catalog_api.dictionary_files`), and this module does the rest, whatever the format was:

1. `read` finds which column holds what by its header (`COLUMNS`) and makes one entry per domain, table, column,
   query example and relationship. A row with a problem is reported by sheet and row number, and the other rows
   are still read. What it cannot tell from the headers it asks for (`Dictionary.needs`), so nobody has to
   edit a file to fit a template.
2. `plan` matches each table and column by name in the saved source schema. Data types, primary keys and
   foreign keys come from the source and never from the file.
3. It builds a domain per domain, a dataset per table, a field per column in the chosen scope, a relationship
   per foreign key between two tables it brings in or per relationship row, and keeps a query example that has
   SQL as evidence, which is never run as an approved answer.
4. `check` says what would be created, what is left out and why, and writes nothing.
5. `apply` stages it as one change set and, when the person asked for that and may, publishes it at once.

What is published at once was accepted by nobody, so each definition is marked unreviewed with where it came
from (`store.unreviewed`). Importing again changes what is still unreviewed. A difference to a definition a
person reviewed or certified is staged as a proposal for review instead, and nothing is ever deleted.

The two scopes (`SCOPES`) are how much comes in. "dictionary" is the file's tables and columns, with the key
columns the source declares for those tables, which joins need. "everything" is every table and column of the
saved source schema, which is what the source sign-in in use can read: what the file does not describe is
named from the source and has no description.

A pick of tables goes the same way (`picked`). Someone who ticks tables in the Technical catalog has a
dictionary that names those tables in one domain the catalog has and says nothing of them. Each becomes a
dataset of all its columns, named from the source and joined by the keys the source declares. A table that has
a dataset in that domain is left as it is and listed (`skipped`), and what the person picked comes in whatever
was removed before, since they asked for it by name. It is an import of its own kind, "tables".

Scale (docs/scale.md, D-31): the saved schema is read by name, one table at a time. The source is sent at most
one statement, for names the saved schema lacks. A file's rows and what an import may leave in the catalog are
bounded (`CATALOG_DICTIONARY_MAX_ROWS`, `CATALOG_DICTIONARY_MAX_DATASETS`), and staging and publishing write in
statements of many rows (`store.stage`).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
import itertools
import re

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from . import config, imports, progress, refs, store
from .db import catalog_transaction
from .describe import describe_change
from .diff import diff, get_at
from .extract import discovered_field, humanize, key_relationship, slug
from .model import Model, field_column, is_raw
from .models import normalize
from .sources import SourceNotReady, SourceTimeout, SqlSource, active_source
from .studio.analysis import fingerprint
from .validation import validate_structure

TYPES = ("domain", "table", "column", "query", "relationship")
SCOPES = ("dictionary", "everything")
LABEL_CHARS, TEXT_CHARS, QUESTION_CHARS, SQL_CHARS = 200, 2000, 300, 20_000
SYNONYMS, EXAMPLES, KEY_COLUMNS = 12, 20, 8  # kept of one cell that lists several
ISSUES_KEPT = 200  # problems a report lists; the rest are counted
LISTED = 50  # skipped tables and columns a report names; the rest are counted
ASKED = 400  # names the one statement a check may send the source asks for, under the 500-parameter rule
PEEKED = 50  # rows read to tell a column of row types from a column of data types
REST_DOMAIN = "Other tables"  # where tables the dictionary does not describe go, unless the person names one

# What a file may say of each row, and the headers read as each. A header is compared without case, spaces
# or punctuation. `name` is the row's own technical name where a `type` says what the row is.
COLUMNS: dict[str, tuple[str, ...]] = {
    "type": ("type", "object type", "row type", "kind", "level", "object kind"),
    "domain": ("domain", "domain name", "subject area", "subject", "business area", "data domain",
               "business domain", "area"),
    "domain_description": ("domain description", "domain definition", "subject area description"),
    "table": ("table", "table name", "dataset", "dataset name", "entity", "entity name", "physical table",
              "physical table name", "table physical name", "source table", "view", "view name", "object name"),
    "table_label": ("table label", "table business name", "table display name", "table logical name", "table title",
                    "dataset label", "entity label"),
    "table_description": ("table description", "table definition", "table comment", "dataset description",
                          "entity description", "entity definition"),
    "column": ("column", "column name", "field", "field name", "attribute", "attribute name", "physical column",
               "physical column name", "column physical name", "physical name", "source column"),
    "name": ("name", "technical name", "object"),
    "label": ("label", "business name", "display name", "logical name", "friendly name", "title", "business term",
              "term", "business label", "column label", "field label", "attribute label", "column business name"),
    "description": ("description", "definition", "business description", "business definition", "business meaning",
                    "meaning", "desc", "comment", "comments", "column description", "column definition",
                    "field description", "attribute description", "attribute definition"),
    "synonyms": ("synonyms", "synonym", "aliases", "alias", "also known as", "aka", "other names", "alternate names"),
    "row_meaning": ("row meaning", "grain", "granularity", "one row is", "each row is", "row description"),
    "key": ("key", "primary key", "pk", "is key", "is pk", "is primary key", "key column"),
    "question": ("question", "questions", "example question", "example questions", "sample question",
                 "sample questions", "business question", "example", "examples"),
    "sql": ("sql", "query", "sql query", "example sql", "query text", "sql text", "statement"),
    "from_table": ("from table", "child table", "foreign key table", "fk table", "many table"),
    "from_columns": ("from column", "from columns", "child column", "child columns", "fk column", "fk columns",
                     "foreign key column", "foreign key columns", "foreign key"),
    "to_table": ("to table", "parent table", "referenced table", "references table", "ref table", "pk table",
                 "one table"),
    "to_columns": ("to column", "to columns", "parent column", "parent columns", "referenced column",
                   "referenced columns", "references column", "ref column", "ref columns", "pk column"),
    "cardinality": ("cardinality", "relationship type"),
}
_ALIASES = {alias: name for name, aliases in COLUMNS.items() for alias in aliases}
# What a `type` cell or a sheet's name may call each kind of row.
_ROW_TYPES = {"domain": "domain", "subject area": "domain", "table": "table", "dataset": "table", "entity": "table",
              "view": "table", "column": "column", "field": "column", "attribute": "column", "query": "query",
              "example": "query", "question": "query", "relationship": "relationship", "join": "relationship",
              "foreign key": "relationship"}
_SHEET_TYPES = {**_ROW_TYPES, **{name + "s": kind for name, kind in _ROW_TYPES.items()}, "entities": "table",
                "queries": "query"}
_CARDINALITY = {"many to one": "many_to_one", "n 1": "many_to_one", "m 1": "many_to_one", "many one": "many_to_one",
                "one to one": "one_to_one", "1 1": "one_to_one", "many to many": "many_to_many",
                "n n": "many_to_many", "m n": "many_to_many", "n m": "many_to_many", "one to many": "one_to_many",
                "1 n": "one_to_many", "1 m": "one_to_many"}
_PART = re.compile(r'\[([^\]]+)\]|"([^"]+)"|`([^`]+)`|([^.\s][^.]*)')  # one part of a dotted name


def reads_as(header) -> str | None:
    """What a header says by itself: one of `COLUMNS`, or None for one this import does not know."""
    return _ALIASES.get(_norm(header))


class Refused(ValueError):
    """The import cannot go ahead as asked. Nothing was written."""


class TooLarge(Refused):
    """The file is larger than an import reads."""


@dataclass
class Sheet:
    """One table of rows of a file: a worksheet, or a whole CSV or JSON file. `rows` is read once, in order, so
    a reader can hand over rows as it reads them."""
    name: str
    headers: Sequence[str]
    rows: Iterable[Sequence]
    first_row: int = 2  # the number, in the file, of the first of `rows`


@dataclass(slots=True)
class ColumnEntry:
    name: str
    label: str = ""
    description: str = ""
    synonyms: tuple[str, ...] = ()
    key: bool = False
    where: str = ""


@dataclass(slots=True)
class TableEntry:
    name: str  # as the file writes it, without its schema
    domain: str
    schema: str = ""
    label: str = ""
    description: str = ""
    row_meaning: str = ""
    synonyms: tuple[str, ...] = ()
    examples: list[str] = field(default_factory=list)
    columns: dict[str, ColumnEntry] = field(default_factory=dict)  # by casefolded column name
    where: str = ""


@dataclass(slots=True)
class DomainEntry:
    name: str
    title: str  # the label a new domain gets when the file gives none
    label: str = ""
    description: str = ""
    examples: list[str] = field(default_factory=list)
    where: str = ""


@dataclass(slots=True)
class QueryEntry:
    domain: str
    question: str
    sql: str
    label: str = ""
    description: str = ""
    where: str = ""


@dataclass(slots=True)
class LinkEntry:
    domain: str  # as written; empty means the domain of the table that holds the key
    from_table: str
    from_columns: list[str]
    to_table: str
    to_columns: list[str]
    cardinality: str = ""
    label: str = ""
    description: str = ""
    where: str = ""


class Issues:
    """Problems found, the first `ISSUES_KEPT` of them whole and all of them counted."""

    def __init__(self):
        self.items: list[dict] = []
        self.counts = {"error": 0, "warning": 0}

    def add(self, level: str, message: str, where: str = "") -> None:
        self.counts[level] += 1
        if len(self.items) < ISSUES_KEPT:
            self.items.append({"level": level, "where": where, "message": message})


class Listed:
    """Things left out, the first `LISTED` of them named and all of them counted."""

    def __init__(self):
        self.count, self.items = 0, []

    def add(self, **item) -> None:
        self.count += 1
        if len(self.items) < LISTED:
            self.items.append(item)

    def told(self) -> dict:
        return {"count": self.count, "items": self.items}


@dataclass
class Dictionary:
    """What a file says, whatever its layout was. `needs` is what could not be told from its headers and a
    person has to say: nothing is built while it is not empty. `kind` is what it was made from, as an import
    records it: a file ("dictionary"), or the tables someone picked by name ("tables", `picked`)."""
    title: str = ""
    kind: str = "dictionary"
    domains: dict[str, DomainEntry] = field(default_factory=dict)
    tables: dict[tuple[str, str], TableEntry] = field(default_factory=dict)  # by domain and casefolded table name
    queries: list[QueryEntry] = field(default_factory=list)
    links: list[LinkEntry] = field(default_factory=list)
    rows: int = 0
    sheets: list[dict] = field(default_factory=list)
    needs: list[dict] = field(default_factory=list)
    issues: Issues = field(default_factory=Issues)

    def domain(self, text: str) -> DomainEntry:
        key = slug(text)
        entry = self.domains.get(key)
        if entry is None:
            entry = self.domains[key] = DomainEntry(key, _title(text))
        return entry

    def table(self, domain: str, name: str, schema: str = "", where: str = "") -> TableEntry:
        entry = self.tables.get((domain, name.casefold()))
        if entry is None:
            entry = self.tables[domain, name.casefold()] = TableEntry(name, domain, schema, where=where)
        return entry


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text if text is not None else "").casefold()).strip()


def _text(value, limit: int = LABEL_CHARS) -> str:
    """A cell as one line of text."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # a spreadsheet's whole number
    return " ".join(str(value).split())[:limit]


def _names(value, limit: int) -> tuple[str, ...]:
    """The names one cell lists: split at semicolons, bars or lines when it has any, at commas otherwise."""
    text = str(value if value is not None else "")
    parts = re.split(r"[;|\n]", text) if re.search(r"[;|\n]", text) else text.split(",")
    return tuple(dict.fromkeys(name for name in (_text(part, 80) for part in parts) if name))[:limit]


def _flag(value) -> bool:
    return _norm(value) in ("y", "yes", "true", "1", "x", "pk", "key", "primary", "primary key")


def _object_name(value) -> tuple[str, str]:
    """A table or column name as a file writes it: (the name, the schema written before it or ""). Brackets
    and quotes around a part are taken off, and a dot inside them is part of the name."""
    text = " ".join(str(value if value is not None else "").split())
    parts = [part for found in _PART.findall(text) if (part := next(filter(None, found), "").strip())]
    if not parts:
        return "", ""
    return parts[-1][:LABEL_CHARS], parts[-2] if len(parts) > 1 else ""


def _title(text: str) -> str:
    """A name as a label: kept when it is written as one, made from an identifier otherwise."""
    text = " ".join(text.split())
    written = " " in text or (text != text.lower() and text != text.upper())
    return text[:LABEL_CHARS] if written else humanize(text).title()


def _add(kept: list[str], value: str, limit: int) -> None:
    if value and value not in kept and len(kept) < limit:
        kept.append(value)


def _unique(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def _infer(row: Mapping) -> str | None:
    """What a row describes when nothing says: the most specific thing it names. A name beside a table is a
    column of it. A name alone could be a table or a domain, and that is asked."""
    if "sql" in row:
        return "query"
    if "from_table" in row and "to_table" in row:
        return "relationship"
    if "column" in row or ("table" in row and "name" in row):
        return "column"
    if "table" in row:
        return "table"
    if "question" in row:
        return "query"
    if "domain" in row and "name" not in row:
        return "domain"
    return None


def _reads(headers: Sequence, given: Mapping[str, str], head: list[Sequence]) -> list[str | None]:
    """What each column of a sheet is read as: what a person chose for its header (`given`, "" for nothing),
    else what the header says. A "type" column whose cells are not kinds of row holds data types, which are
    read from the source."""
    out, taken = [], set()
    for position, header in enumerate(headers):
        chosen = given.get(str(header))
        if chosen is None:
            chosen = _ALIASES.get(_norm(header))
            if chosen == "type":
                cells = [_norm(row[position]) for row in head if position < len(row) and row[position] not in (None, "")]
                if sum(cell in _ROW_TYPES for cell in cells) * 2 < max(len(cells), 1):
                    chosen = None  # "varchar", "int": the column's data type
        elif chosen not in COLUMNS:
            chosen = None
        if chosen in taken:
            chosen = None
        if chosen:
            taken.add(chosen)
        out.append(chosen)
    return out


class _Reader:
    def __init__(self, found: Dictionary, default_domain: str | None):
        self.found, self.default = found, _text(default_domain)
        self.unplaced = self.untyped = self.unnamed = 0
        # Rows about a table that name no domain. They are placed once every row is read: in the domains whose
        # rows do name the table, else in the default domain.
        self.later: list[tuple[str, str, object, str]] = []

    def sheet(self, sheet: Sheet, given: Mapping[str, str]) -> None:
        rows = iter(sheet.rows)
        head = list(itertools.islice(rows, PEEKED))
        reads = _reads(sheet.headers, given, head)
        kind = _SHEET_TYPES.get(_norm(sheet.name))
        count = 0
        for number, raw in enumerate(itertools.chain(head, rows), sheet.first_row):
            count += 1
            self.found.rows += 1
            if self.found.rows > config.DICTIONARY_MAX_ROWS:
                raise TooLarge(f"The file has more than {config.DICTIONARY_MAX_ROWS:,} rows. Import it in parts, a "
                               "few domains at a time, or raise CATALOG_DICTIONARY_MAX_ROWS.")
            row = {}
            for position, name in enumerate(reads):
                if name and position < len(raw):
                    value = raw[position]
                    if value is not None and str(value).strip():
                        row[name] = value
            if row:
                self.row(row, kind, f"{sheet.name}, row {number}")
        self.found.sheets.append({"name": sheet.name, "rows": count, "type": kind,
                                  "columns": [{"header": str(header), "reads": read}
                                              for header, read in zip(sheet.headers, reads)]})

    def row(self, row: dict, kind: str | None, where: str) -> None:
        if "type" in row:
            kind = _ROW_TYPES.get(_norm(row["type"]))
            if kind is None:
                self.found.issues.add("error", f"“{_text(row['type'], 40)}” is not a kind of row. Use domain, table, "
                                               "column, query or relationship.", where)
                return
        kind = kind or _infer(row)
        if kind is None:
            if "name" in row:
                self.untyped += 1
            else:
                self.unnamed += 1
            return
        getattr(self, "_" + kind)(row, where)

    def _place(self, row: dict) -> str | None:
        """The domain a row belongs to: the one it names, else the default."""
        text = _text(row.get("domain")) or self.default
        if not text:
            self.unplaced += 1
            return None
        entry = self.found.domain(text)
        if row.get("domain_description") and not entry.description:
            entry.description = _text(row["domain_description"], TEXT_CHARS)
        return entry.name

    def _about(self, name: str, schema: str, row: dict, where: str, then) -> None:
        """Call `then` with the table a row is about, in the domain it names, or later in the domains it is in."""
        if _text(row.get("domain")):
            then(self.found.table(self._place(row), name, schema, where))
        else:
            self.later.append((name, schema, then, where))

    def _domain(self, row: dict, where: str) -> None:
        text = _text(row.get("domain") or row.get("name"))
        if not text:
            self.found.issues.add("error", "A domain row needs the domain's name.", where)
            return
        entry = self.found.domain(text)
        entry.where = entry.where or where
        entry.label = entry.label or _text(row.get("label"))
        entry.description = entry.description or _text(row.get("domain_description") or row.get("description"),
                                                       TEXT_CHARS)
        _add(entry.examples, _text(row.get("question"), QUESTION_CHARS), EXAMPLES)

    def _table(self, row: dict, where: str) -> None:
        name, schema = _object_name(row.get("table") or row.get("name"))
        if not name:
            self.found.issues.add("error", "A table row needs the table's name.", where)
            return
        told = {"label": _text(row.get("table_label") or row.get("label")),
                "description": _text(row.get("table_description") or row.get("description"), TEXT_CHARS),
                "row_meaning": _text(row.get("row_meaning"), TEXT_CHARS),
                "synonyms": _names(row.get("synonyms"), SYNONYMS), "example": _text(row.get("question"), QUESTION_CHARS)}
        self._about(name, schema, row, where, lambda entry: _describe_table(entry, told))

    def _column(self, row: dict, where: str) -> None:
        name, _ = _object_name(row.get("column") or row.get("name"))
        table, schema = _object_name(row.get("table"))
        if not name or not table:
            self.found.issues.add("error", "A column row needs its table and its column name.", where)
            return
        told = ColumnEntry(name, _text(row.get("label")), _text(row.get("description"), TEXT_CHARS),
                           _names(row.get("synonyms"), SYNONYMS), _flag(row.get("key")), where)
        about = {"label": _text(row.get("table_label")), "description": _text(row.get("table_description"), TEXT_CHARS),
                 "row_meaning": _text(row.get("row_meaning"), TEXT_CHARS), "synonyms": (), "example": ""}
        issues = self.found.issues

        def then(entry: TableEntry) -> None:
            _describe_table(entry, about)
            kept = entry.columns.get(name.casefold())
            if kept is None:
                entry.columns[name.casefold()] = replace(told)
                return
            if told.description and kept.description and told.description != kept.description:
                issues.add("warning", f"{entry.name}.{name} is described twice. The description of {kept.where} "
                                      "is kept.", where)
            kept.label, kept.description = kept.label or told.label, kept.description or told.description
            kept.synonyms, kept.key = kept.synonyms or told.synonyms, kept.key or told.key
        self._about(table, schema, row, where, then)

    def _query(self, row: dict, where: str) -> None:
        question = _text(row.get("question") or row.get("label") or row.get("name"), QUESTION_CHARS)
        sql = str(row.get("sql") or "").strip()
        if not question:
            self.found.issues.add("error", "A query example needs the question it answers.", where)
            return
        if not sql:  # a question people ask, with no SQL: an example for the table it names, or for its domain
            table, schema = _object_name(row.get("table"))
            if table:
                self._about(table, schema, row, where, lambda entry: _add(entry.examples, question, EXAMPLES))
            elif (domain := self._place(row)) is not None:
                _add(self.found.domains[domain].examples, question, EXAMPLES)
            return
        if len(sql) > SQL_CHARS:
            self.found.issues.add("error", f"The SQL is longer than {SQL_CHARS:,} characters.", where)
            return
        if (domain := self._place(row)) is not None:
            label = _text(row.get("label") or row.get("name")) if row.get("question") else ""
            self.found.queries.append(QueryEntry(domain, question, sql, label,
                                                 _text(row.get("description"), TEXT_CHARS), where))

    def _relationship(self, row: dict, where: str) -> None:
        sides = [(_object_name(row.get(f"{side}_table"))[0],
                  [_object_name(column)[0] for column in _names(row.get(f"{side}_columns"), KEY_COLUMNS)])
                 for side in ("from", "to")]
        (frm, from_columns), (to, to_columns) = sides
        if not (frm and to and from_columns and to_columns):
            self.found.issues.add("error", "A relationship row needs both tables and the columns that match.", where)
            return
        if len(from_columns) != len(to_columns):
            self.found.issues.add("error", f"A relationship row names {len(from_columns)} columns on one side and "
                                           f"{len(to_columns)} on the other.", where)
            return
        cardinality = _CARDINALITY.get(_norm(row.get("cardinality")), "")
        if cardinality == "one_to_many":  # the same match read from the other side
            frm, from_columns, to, to_columns, cardinality = to, to_columns, frm, from_columns, "many_to_one"
        self.found.links.append(LinkEntry(_text(row.get("domain")), frm, from_columns, to, to_columns, cardinality,
                                          _text(row.get("label") or row.get("name")),
                                          _text(row.get("description"), TEXT_CHARS), where))

    def finish(self) -> None:
        found = self.found
        homes: dict[str, list[str]] = {}
        for domain, key in found.tables:
            homes.setdefault(key, []).append(domain)
        for name, schema, then, where in self.later:
            domains = homes.get(name.casefold())
            if not domains and self.default:
                domains = homes[name.casefold()] = [found.domain(self.default).name]
            if not domains:
                self.unplaced += 1
                continue
            for domain in domains:
                then(found.table(domain, name, schema, where))
        self.later = []
        if self.unnamed:
            found.issues.add("warning", f"{self.unnamed:,} row{'s name' if self.unnamed != 1 else ' names'} no "
                                        "domain, table or column and "
                                        f"{'are' if self.unnamed != 1 else 'is'} left out.")
        read = {column["reads"] for sheet in found.sheets for column in sheet["columns"]}
        if not found.rows:
            found.needs.append({"column": "table", "rows": 0, "message": "The file has no rows."})
        elif not read & {"table", "column", "name", "domain", "sql", "from_table"}:
            found.needs.append({"column": "table", "rows": found.rows, "message": (
                "No column of the file was read as a table name. Say which column holds the table names.")})
        if self.untyped:
            found.needs.append({"column": "type", "rows": self.untyped, "message": (
                f"{self.untyped:,} row{'s have' if self.untyped != 1 else ' has'} a name and nothing that says "
                "whether it is a table or a column. Say which column holds the kind of row, or which columns hold "
                "the table and the column names.")})
        if self.unplaced:
            found.needs.append({"column": "domain", "rows": self.unplaced, "message": (
                f"{self.unplaced:,} row{'s name' if self.unplaced != 1 else ' names'} no domain. Say which column "
                "holds the domain, or name one domain for all of them.")})


def _describe_table(entry: TableEntry, told: Mapping) -> None:
    """Add what a row says of its table. What an earlier row said is kept."""
    entry.label = entry.label or told["label"]
    entry.description = entry.description or told["description"]
    entry.row_meaning = entry.row_meaning or told["row_meaning"]
    entry.synonyms = entry.synonyms or told["synonyms"]
    _add(entry.examples, told["example"], EXAMPLES)


def read(sheets: Iterable[Sheet], *, title: str = "", mapping: Mapping[str, Mapping[str, str]] | None = None,
         default_domain: str | None = None) -> Dictionary:
    """What a file says, from its sheets of rows. `mapping` is what a person chose a sheet's headers to be read
    as, {sheet name: {header: one of `COLUMNS`, or "" to leave it out}}, where the headers alone did not say.
    `default_domain` is the domain of rows that name none."""
    found = Dictionary(title=title)
    reader = _Reader(found, default_domain)
    for sheet in sheets:
        reader.sheet(sheet, (mapping or {}).get(sheet.name) or {})
    reader.finish()
    return found


# ---------------------------------------------------------------- from what a file says to what the catalog gets

QUICK_ROLES = ("developer", "reviewer")  # who may publish an import at once
QUERIES = 200  # query examples with SQL one import keeps
TEXT = ("label", "description", "row_meaning", "synonyms")  # the text a file gives, or else a model may write


class Outdated(Refused):
    """The catalog or the source changed after the check a person saw: what would be written is no longer it."""


@dataclass(frozen=True)
class Options:
    """What the person importing chose."""
    scope: str = "dictionary"  # how much comes in: one of `SCOPES`
    domains: tuple[str, ...] | None = None  # with "dictionary": the file's domains to bring in, None for all
    rest_domain: str = REST_DOMAIN  # with "everything": the domain of the tables the file does not describe
    publish: bool = True  # publish at once, each definition marked unreviewed; False leaves proposals to review
    restore: bool = False  # bring back what the file describes and someone removed from the catalog
    fill: bool = False  # afterwards, have a model write the text that is missing (`ihub_semantic.gapfill`)

    def __post_init__(self):
        if self.scope not in SCOPES:
            raise ValueError(f"How much comes in is one of: {', '.join(SCOPES)}")
        if not _text(self.rest_domain):
            raise ValueError("Name the domain for the tables the file does not describe.")

    def told(self) -> dict:
        return {"scope": self.scope, "domains": sorted(self.domains) if self.domains is not None else None,
                "rest_domain": _text(self.rest_domain), "publish": self.publish, "restore": self.restore,
                "fill": self.fill}


@dataclass
class Plan:
    """What an import would do, worked out without writing anything. `report` is what a person is shown."""
    report: dict
    items: list[dict] = field(default_factory=list)  # proposals to stage, and with "Publish now" to publish
    held: list[dict] = field(default_factory=list)  # differences to definitions people reviewed, left to review
    marks: dict[str, dict] = field(default_factory=dict)  # where each definition published at once came from
    datasets: list[dict] = field(default_factory=list)  # the datasets the import covers, as it would leave them
    domains: list[str] = field(default_factory=list)  # the catalog's names of the domains it covers
    change_set: str | None = None  # the open change set a "Review first" import adds to
    held_change_set: str | None = None  # the open change set an earlier import left its differences in
    revision: str = ""  # of the model the plan was worked out against
    token: str = ""  # names what would be written: the same token, the same writes

    @property
    def blocked(self) -> str | None:
        return self.report.get("blocked")


def _describe(body: dict, label: str = "", description: str = "", synonyms: Sequence[str] = (),
              examples: Sequence[str] = (), row_meaning: str = "", written: Iterable[str] = ()) -> frozenset[str]:
    """Write what a file says of an object into its body, and return which of `TEXT` the file gives. Text the
    file does not give stays as it is. Names and questions are added to those the object has, unless a model
    wrote those (`written`): the file's then replace them."""
    given = set()
    for key, value in (("label", label), ("description", description), ("row_meaning", row_meaning)):
        if value:
            body[key] = value
            given.add(key)
    if synonyms or examples:
        context = dict(body.get("ai_context") or {})
        for key, values in (("synonyms", synonyms), ("examples", examples)):
            have = [] if key in written and values else list(context.get(key) or [])
            known = {value.casefold() for value in have}
            context[key] = have + [value for value in values if value.casefold() not in known]
        body["ai_context"] = {"instructions": "", **context}
        if synonyms:
            given.add("synonyms")
    return frozenset(given)


def _reading(dataset: dict) -> dict[str, dict]:
    """A dataset's fields by the casefolded source column each reads unchanged: the first field of a column."""
    found: dict[str, dict] = {}
    for one in dataset["fields"]:
        column = field_column(one)
        if column:
            found.setdefault(column.casefold(), one)
    return found


def _fields_of(dataset: dict, columns: Sequence[str]) -> list[dict] | None:
    """The fields that read each column unchanged, in order, or None when a column has no such field."""
    reading = _reading(dataset)
    found = [reading.get(column.casefold()) for column in columns]
    return None if any(one is None for one in found) else found


def _joined(placed: Mapping[str, Iterable[str]], holder: str, referred: str) -> list[tuple[str, str]]:
    """The domains of the datasets a key between two tables joins, as (the holder's, the referred table's). A
    dataset of the holder is joined with the one over the referred table in its own domain, else with the only
    dataset there is over that table. With several of them in other domains nothing says which is meant, and
    the key is left out."""
    there = list(placed.get(referred) or ())
    found = []
    for home in placed.get(holder) or ():
        if home in there:
            found.append((home, home))
        elif len(there) == 1:
            found.append((home, there[0]))
    return found


def _keyed(dataset: dict, fields: Sequence[dict]) -> bool:
    """Whether the fields hold the dataset's whole primary key, so each combination of them is one row."""
    return bool(dataset["primary_key"]) and set(dataset["primary_key"]) <= {one["name"] for one in fields}


class _Work:
    """One reading of a dictionary against the saved source schema and a model."""

    def __init__(self, found: Dictionary, options: Options, source: SqlSource, model: Model,
                 marks: Mapping[str, Mapping]):
        self.found, self.options, self.source, self.model, self.marks = found, options, source, model, marks
        self.everything = options.scope == "everything"
        self.picked = found.kind == "tables"
        # What a person picked by name they asked for, whatever was removed from the catalog before.
        self.restore = options.restore or self.picked
        self.issues = Issues()
        self.issues.items, self.issues.counts = list(found.issues.items), dict(found.issues.counts)
        # The catalog's name for each of the file's domains: the domain of that name, else the one labelled
        # as the file calls it, else a new one.
        labelled: dict[str, str] = {}
        for domain in model.all("domain"):
            labelled.setdefault(domain["label"].casefold(), domain["name"])
        self.homes = {entry.name: entry.name if model.get("domain", entry.name) else
                      labelled.get((entry.label or entry.title).casefold(), entry.name)
                      for entry in found.domains.values()}
        rest = slug(_text(options.rest_domain))
        self.rest = rest if model.get("domain", rest) else labelled.get(_text(options.rest_domain).casefold(), rest)
        # The raw datasets the model has over this connection's tables, by domain and casefolded table.
        self.bound: dict[tuple[str, str], dict] = {}
        self.anywhere: set[str] = set()
        for dataset in model.datasets():
            if dataset.get("connection") == config.CONNECTION:
                key = dataset["source"].split(".")[-1].casefold()
                self.anywhere.add(key)
                if is_raw(dataset):
                    self.bound.setdefault((dataset["domain"], key), dataset)
        self.names = {dataset["name"] for dataset in model.datasets()}
        self.tables: dict[str, str] = {}  # casefolded name of a table of the file → as the source writes it
        self.desired: dict[tuple[str, str], dict] = {}  # (domain, casefolded table) → the dataset as it would be
        self.created: set[str] = set()  # names of the datasets the import makes
        self.told: dict[str, tuple[str, frozenset[str]]] = {}  # ref → where it comes from, the text the file gives
        self.elements: list[tuple[str, dict, str, list[str]]] = []  # (kind, body, summary, evidence) to stage
        self.missing_tables, self.missing_columns, self.left_out = Listed(), Listed(), Listed()
        self.skipped = Listed()  # of a pick: the tables that have a dataset in the domain already
        self.report: dict = {}

    # ------------------------------------------------------------ what is there

    def selected(self, domain: str) -> bool:
        return self.everything or self.options.domains is None or domain in self.options.domains

    def match(self) -> None:
        """Find the file's tables in the saved schema, by name. The source is asked only about names the saved
        schema lacks, in one statement, and not at all when there are more than `ASKED` of them."""
        self.source.snapshot()  # checked against the source when a check is due; SourceNotReady while first read
        saved = self.source.saved()
        named: dict[str, str] = {}
        for entry in self.found.tables.values():
            named.setdefault(entry.name.casefold(), entry.name)
        lacking = sorted(name for key, name in named.items() if saved.entry(name) is None)
        if lacking and len(lacking) <= ASKED:
            try:
                self.source.lookup(set(lacking), views=True)  # what it finds is saved
            except (SourceTimeout, SQLAlchemyError) as error:
                self.issues.add("warning", f"The source could not be asked about {len(lacking):,} "
                                           f"table{'s' if len(lacking) != 1 else ''} the saved schema does not have "
                                           f"({type(error).__name__}). They are taken as not there.")
        elif lacking:
            self.issues.add("warning", f"{len(lacking):,} tables of the file are not in the saved source schema. If "
                                       "they were created lately, read the schema again on the Technical catalog "
                                       "page and check the file once more.")
        for key, name in named.items():
            entry = saved.entry(name)
            if entry is not None:
                self.tables[key] = entry.name
        schemas = {entry.schema.casefold() for entry in self.found.tables.values() if entry.schema}
        reads = (getattr(self.source, "schema", None) or "").casefold()
        if reads and schemas - {reads}:
            self.issues.add("warning", f"The file names tables in {', '.join(sorted(schemas - {reads}))}. This "
                                       f"connection reads {reads}, and tables are matched by name there.")

    def keys(self, constraints: list[dict]) -> dict[tuple[str, str], set[str]]:
        """The columns a join needs, per domain and table: those of each declared foreign key, and of each
        relationship row of the file, whose two tables both have a dataset once the file is in (`_joined`)."""
        placed: dict[str, set[str]] = {}
        for (domain, key) in self.bound:
            placed.setdefault(key, set()).add(domain)
        for (domain, key) in self.found.tables:
            if key in self.tables:
                placed.setdefault(key, set()).add(self.homes[domain])
        needed: dict[tuple[str, str], set[str]] = {}
        for fk in constraints:
            holder, referred = fk["table"].casefold(), fk["ref_table"].casefold()
            if holder == referred:
                continue
            for home, other in _joined(placed, holder, referred):
                needed.setdefault((home, holder), set()).update(c.casefold() for c in fk["columns"])
                needed.setdefault((other, referred), set()).update(c.casefold() for c in fk["ref_columns"])
        for link in self.found.links:
            holder, referred = link.from_table.casefold(), link.to_table.casefold()
            for home, other in _joined(placed, holder, referred):
                needed.setdefault((home, holder), set()).update(c.casefold() for c in link.from_columns)
                needed.setdefault((other, referred), set()).update(c.casefold() for c in link.to_columns)
        return needed

    # ------------------------------------------------------------ what it becomes

    def dataset(self, home: str, table: dict, entry: TableEntry | None, existing: dict | None,
                keys: set[str]) -> dict:
        """The dataset over a table as the import leaves it: the one the catalog has, with what the file says
        written in and the fields it lacks added, or a new one. Nothing is taken out of a dataset."""
        columns = table["columns"]
        described = entry.columns if entry is not None else {}
        # A table none of whose columns the file describes comes whole: a dataset needs fields to be of use.
        whole = self.everything or not any(column["name"].casefold() in described for column in columns)
        if existing is None:
            name = slug(table["name"])
            if name in self.names:  # named as `extract.discovered_dataset` names a second dataset of a table
                name = _unique(f"{name}_{fingerprint([home, config.CONNECTION, table['name']])[:12]}", self.names)
            self.names.add(name)
            self.created.add(name)
            body = {"name": name, "domain": home, "label": humanize(table["name"]).title(), "description": "",
                    "row_meaning": "", "connection": config.CONNECTION, "source": table["name"], "primary_key": [],
                    "fields": [], "settings": {"default_columns": []}}
        else:
            body = {**existing, "fields": [dict(one) for one in existing["fields"]]}
        base = f"dataset:{body['name']}"
        reading = _reading(body)
        taken = {one["name"] for one in body["fields"]}
        for column in columns:
            key = column["name"].casefold()
            told = described.get(key)
            if key not in reading:
                if not (whole or told is not None or column.get("pk") or key in keys):
                    continue
                made = discovered_field(column)
                made["name"] = _unique(made["name"], taken)
                body["fields"].append(made)
                reading[key] = made
            elif told is None:
                continue
            one = reading[key]
            ref = f"{base}/fields/{one['name']}"
            given = frozenset()
            if told is not None:
                given = _describe(one, told.label, told.description, told.synonyms,
                                  written=(self.marks.get(ref) or {}).get("written") or ())
            self.told[ref] = ("dictionary" if told is not None else "source", given)
        if not body["primary_key"]:
            declared = [column["name"].casefold() for column in columns if column.get("pk")]
            flagged = [key for key, told in described.items() if told.key]
            for key_columns in (declared, flagged):
                if key_columns and all(key in reading for key in key_columns):
                    body["primary_key"] = [reading[key]["name"] for key in key_columns]
                    break
        if existing is None:
            # What an answer shows where a question names no column. The columns the file describes come
            # first: a table often starts with a surrogate key and audit columns that nobody asks about.
            first = sorted(body["fields"], key=lambda one: (field_column(one) or "").casefold() not in described)
            body["settings"] = {"default_columns": [one["name"] for one in first[:5]]}
        given = frozenset()
        if entry is not None:
            given = _describe(body, entry.label, entry.description, entry.synonyms, entry.examples, entry.row_meaning,
                              written=(self.marks.get(base) or {}).get("written") or ())
        # A pick gives a table's name and no more: what is made of it is the source's alone.
        self.told[base] = ("dictionary" if entry is not None and not self.picked else "source", given)
        return body

    def domain(self, home: str, entry: DomainEntry | None, label: str) -> None:
        """Make a domain, or write what the file says of it into the one the catalog has."""
        existing = self.model.get("domain", home)
        body = dict(existing) if existing else {"name": home, "label": label, "description": ""}
        given = frozenset()
        if entry is not None:
            given = _describe(body, entry.label, entry.description, examples=entry.examples)
        self.told[f"domain:{home}"] = ("dictionary", given)
        where = [f"{self.found.title}: {entry.where}"] if entry is not None and entry.where else []
        self.elements.append(("domain", body, f"Add domain “{body['label']}” from the data dictionary", where))

    def relationships(self, constraints: list[dict]) -> dict:
        """A relationship per declared foreign key between two datasets (`_joined`), when the import makes at
        least one of them, and one per relationship row of the file. A relationship is of the domain of the
        dataset that holds the key. Returns what was made and what was left out, counted."""
        working = Model({kind: dict(items) for kind, items in self.model.elements.items()})  # shares the bodies
        at = dict(self.bound)
        for (home, key), body in self.desired.items():
            at[home, key] = body
            working.put("dataset", body["name"], body)
        placed: dict[str, list[str]] = {}
        for (home, key) in at:
            placed.setdefault(key, []).append(home)
        taken = {one["name"] for one in self.model.all("relationship")}
        made: dict[str, tuple[dict, list[str]]] = {}  # name → (body, evidence), of the relationships made here
        counts = {"keys": 0, "file": 0, "unclear": 0, "fieldless": 0}
        resolved = []
        for fk in constraints:
            holder, referred = fk["table"].casefold(), fk["ref_table"].casefold()
            if holder == referred or holder not in placed or referred not in placed:
                continue
            joined = _joined(placed, holder, referred)
            if not joined:
                counts["unclear"] += 1  # several datasets over the referred table, none in the holder's domain
            for home, other in joined:
                frm, to = at[home, holder], at[other, referred]
                if frm["name"] not in self.created and to["name"] not in self.created:
                    continue  # both were there before: the relationships between them are people's to keep
                from_fields, to_fields = _fields_of(frm, fk["columns"]), _fields_of(to, fk["ref_columns"])
                if from_fields is None or to_fields is None:
                    counts["fieldless"] += 1
                    continue
                resolved.append((fk, frm, to, from_fields, to_fields, home))
        between: dict[tuple[str, str], int] = {}
        for _, frm, to, _, _, _ in resolved:
            between[frm["name"], to["name"]] = between.get((frm["name"], to["name"]), 0) + 1
        for fk, frm, to, from_fields, to_fields, home in resolved:
            pairs = [(a["name"], b["name"]) for a, b in zip(from_fields, to_fields)]
            if working.relationship_joining(frm["name"], to["name"], pairs):
                continue
            found = key_relationship(fk, frm, to, from_fields, to_fields, domain=home, taken=taken,
                                     several=between[frm["name"], to["name"]] > 1)
            body = found["body"]
            working.put("relationship", body["name"], body)
            made[body["name"]] = (body, found["evidence"])
            self.told[f"relationship:{body['name']}"] = ("source", frozenset())
            counts["keys"] += 1
        for link in self.found.links:
            holder, referred = link.from_table.casefold(), link.to_table.casefold()
            where = f"{self.found.title}: {link.where}"
            if holder == referred:
                self.issues.add("warning", "A relationship needs two different tables.", link.where)
                continue
            wanted = self.homes.get(slug(link.domain), slug(link.domain)) if link.domain else None
            joined = [pair for pair in _joined(placed, holder, referred) if wanted in (None, pair[0])]
            if not joined:
                self.issues.add("warning", f"The relationship between {link.from_table} and {link.to_table} is "
                                           "left out: one of them has no dataset, or has several in other "
                                           "domains.", link.where)
                continue
            for home, other in joined:
                frm, to = at[home, holder], at[other, referred]
                from_fields, to_fields = _fields_of(frm, link.from_columns), _fields_of(to, link.to_columns)
                if from_fields is None or to_fields is None:
                    self.issues.add("warning", f"A column of the relationship between {link.from_table} and "
                                               f"{link.to_table} is no field of its dataset, so it is left out.",
                                    link.where)
                    continue
                cardinality = link.cardinality
                if not cardinality:
                    if _keyed(to, to_fields):
                        cardinality = "one_to_one" if _keyed(frm, from_fields) else "many_to_one"
                    elif _keyed(frm, from_fields):  # the same match, from the side that holds many rows
                        frm, to, from_fields, to_fields = to, frm, to_fields, from_fields
                        cardinality = "many_to_one"
                    else:
                        cardinality = "many_to_many"
                        self.issues.add("warning", f"Neither side of the relationship between {link.from_table} "
                                                   f"and {link.to_table} is a key the source declares, so it is "
                                                   "many-to-many until someone says otherwise.", link.where)
                pairs = [(a["name"], b["name"]) for a, b in zip(from_fields, to_fields)]
                there = working.relationship_joining(frm["name"], to["name"], pairs)
                if there is not None and there["name"] not in made:
                    body = dict(there)  # the catalog has it: only what the file says of it is written in
                    ref = f"relationship:{body['name']}"
                    given = _describe(body, link.label, link.description)
                    self.told[ref] = ("dictionary", given)
                    self.elements.append(("relationship", body, "", [where]))
                    continue
                if there is not None:
                    body, evidence = made[there["name"]]  # the source declares it too: the file says what it means
                    evidence.append(where)
                else:
                    fk = {"name": "", "table": frm["source"], "columns": [field_column(one) for one in from_fields],
                          "ref_table": to["source"], "ref_columns": [field_column(one) for one in to_fields]}
                    body = key_relationship(fk, frm, to, from_fields, to_fields, domain=home, taken=taken)["body"]
                    working.put("relationship", body["name"], body)
                    made[body["name"]] = (body, [where])
                    counts["file"] += 1
                body["cardinality"] = cardinality if link.cardinality or there is None else body["cardinality"]
                given = _describe(body, link.label, link.description)
                self.told[f"relationship:{body['name']}"] = ("dictionary", given)
        for body, evidence in made.values():
            source = "the source's foreign key" if self.told[f"relationship:{body['name']}"][0] == "source" else \
                "the data dictionary"
            self.elements.append(("relationship", body, f"Add relationship “{body['label']}” from {source}", evidence))
        joined = {name for one in working.all("relationship") for name in (one["from"], one["to"])}
        counts["alone"] = len(self.created - joined)
        return counts

    def queries(self, domains: set[str]) -> int:
        """Keep each query example that has SQL as evidence: a verified query nothing runs, for a person to
        read and to take into Knowledge Studio."""
        kept = self.found.queries[:QUERIES]
        if len(self.found.queries) > QUERIES:
            self.issues.add("warning", f"The file has {len(self.found.queries):,} query examples with SQL. The "
                                       f"first {QUERIES} are kept.")
        known = {(one["domain"], one["artifact"]): one for one in self.model.all("verified_query") if one.get("artifact")}
        taken = {one["name"] for one in self.model.all("verified_query")}
        dialect = self.source.dialect
        count = 0
        for entry in kept:
            home = self.homes.get(entry.domain, entry.domain)
            if home not in domains:
                continue
            artifact = fingerprint([config.CONNECTION, dialect, entry.sql])  # as Knowledge Studio names an input
            existing = known.get((home, artifact))
            if existing is not None:
                body = dict(existing)
                body["question"] = entry.question
            else:
                name = _unique(f"{slug(entry.question)[:48].strip('_')}_{artifact[:6]}", taken)
                body = {"name": name, "domain": home, "label": "", "question": entry.question, "description": "",
                        "connection": config.CONNECTION, "dialect": dialect, "sql": entry.sql, "status": "evidence",
                        "artifact": artifact}
                known[home, artifact] = body
            given = _describe(body, entry.label, entry.description)
            self.told[f"verified_query:{body['name']}"] = ("dictionary", given)
            self.elements.append(("verified_query", body, f"Keep the query example “{_text(entry.question, 80)}” "
                                                           "as evidence", [f"{self.found.title}: {entry.where}"]))
            count += 1
        return count

    # ------------------------------------------------------------ the whole reading

    def comes(self, column: dict, described: Mapping, whole: bool, keys: set[str], everything: bool) -> bool:
        """Whether a column of a table the file names becomes a field: every column with "everything" and of a
        table none of whose columns the file describes, else the columns it describes and the key columns."""
        key = column["name"].casefold()
        return everything or whole or key in described or bool(column.get("pk")) or key in keys

    def mark(self, ref: str) -> dict:
        """Where a definition published at once comes from. What a model wrote of it and the file does not
        give is still the model's."""
        origin, given = self.told.get(ref, ("dictionary", frozenset()))
        was = self.marks.get(ref) or {}
        written = sorted(set(was.get("written") or ()) - given)
        if was.get("origin") == "dictionary":
            origin = "dictionary"
        # What a file gave once stays the file's: an import takes no text out.
        return {"origin": "ai" if written else origin, "written": written,
                "given": sorted(set(was.get("given") or ()) | given)}

    def end(self, blocked: str | None = None, **made) -> Plan:
        self.report["blocked"] = blocked
        self.report["issues"] = {"items": self.issues.items, "errors": self.issues.counts["error"],
                                 "warnings": self.issues.counts["warning"]}
        return Plan(self.report, **made)

    def run(self) -> Plan:
        found, options, model = self.found, self.options, self.model
        limit = config.DICTIONARY_MAX_DATASETS
        report = self.report = {
            "kind": found.kind,
            "file": {"title": found.title, "rows": found.rows, "sheets": found.sheets}, "needs": found.needs,
            "found": {"domains": len(found.domains), "tables": len(found.tables),
                      "columns": sum(len(entry.columns) for entry in found.tables.values()),
                      "queries": len(found.queries), "relationships": len(found.links)},
            "options": options.told(), "limit": limit, "quick_publish": config.QUICK_PUBLISH, "source": None,
            "matched": None, "skipped": self.skipped.told(), "domains": [], "scopes": None, "plan": None,
            "token": "", "blocked": None}
        if found.needs:
            return self.end("Say what the file's columns hold, then check it again.")
        unknown = [name for name in options.domains or () if name not in found.domains]
        if unknown:
            return self.end(f"The file has no domain {', '.join(unknown[:5])}. Its domains are "
                            f"{', '.join(sorted(found.domains)[:20])}.")
        if self.picked:
            if not found.tables:
                return self.end("Pick at least one table.")
            lacking = [home for home in self.homes.values() if model.get("domain", home) is None]
            if lacking:  # a pick makes datasets, never a domain
                return self.end(f"The catalog has no published domain {lacking[0]}. Publish the domain first, or "
                                "choose “Review first” to add the tables to the change set that makes it."
                                if options.publish else f"The catalog has no domain {lacking[0]}.")
        try:
            with progress.step(f"Finding {len(found.tables):,} tables in the source schema"):
                self.match()
        except SourceNotReady as waiting:
            report["source"] = {"state": "reading", "done": waiting.progress.get("done") or 0,
                                "total": waiting.progress.get("total") or 0}
            return self.end(str(waiting))
        saved = self.source.saved()
        counted = saved.counts()
        report["source"] = {"state": "ready", "tables": counted["tables"], "columns": counted["columns"]}

        def chosen(domain: str) -> bool:
            return options.domains is None or domain in options.domains

        entries = list(found.tables.values())
        matched = [entry for entry in entries if entry.name.casefold() in self.tables]
        for entry in entries:
            if entry.name.casefold() not in self.tables:
                self.missing_tables.add(table=entry.name, domain=entry.domain, where=entry.where)
        described = {entry.name.casefold() for entry in matched}
        rest = [] if self.picked else [name for name in self.source.snapshot().names
                                       if name.casefold() not in described and name.casefold() not in self.anywhere]
        fresh = [entry for entry in matched if (self.homes[entry.domain], entry.name.casefold()) not in self.bound]
        catalog = len(model.datasets())
        after = {"dictionary": catalog + sum(chosen(entry.domain) for entry in fresh),
                 "everything": catalog + len(fresh) + len(rest)}
        building = after[options.scope] <= limit
        constraints = []
        if matched or (self.everything and building and rest):
            constraints = self.source.foreign_keys(None if self.everything and building
                                                   else {self.tables[key] for key in described})
        needed = self.keys(constraints)

        per = {name: {"tables": 0, "found": 0, "datasets": 0, "fields": 0} for name in found.domains}
        totals = {scope: {"datasets": 0, "fields": 0, "undescribed": {"datasets": 0, "fields": 0}} for scope in SCOPES}
        columns_found = 0
        entry_of: dict[tuple[str, str], TableEntry] = {}
        for entry in entries:
            per[entry.domain]["tables"] += 1
        with progress.step(f"Reading {len(matched):,} tables of the saved schema"):
            for entry in matched:  # one table parsed at a time
                key, home = entry.name.casefold(), self.homes[entry.domain]
                existing = self.bound.get((home, key))
                if self.picked and existing is not None:
                    # A pick makes datasets. One that is there is changed by people, or by a file that describes it.
                    self.skipped.add(table=self.tables[key], dataset=existing["name"], label=existing["label"])
                    continue
                table = saved.get(self.tables[key])
                have = set(_reading(existing)) if existing else set()
                known = {column["name"].casefold() for column in table["columns"]}
                for column_key, told in entry.columns.items():
                    if column_key in known:
                        columns_found += 1
                    else:
                        self.missing_columns.add(table=entry.name, column=told.name, where=told.where)
                whole = known.isdisjoint(entry.columns)
                keys = needed.get((home, key), set())
                per[entry.domain]["found"] += 1
                for scope in SCOPES:
                    new = [column for column in table["columns"] if column["name"].casefold() not in have
                           and self.comes(column, entry.columns, whole, keys, scope == "everything")]
                    bare = sum(1 for column in new if not getattr(entry.columns.get(column["name"].casefold()),
                                                                  "description", ""))
                    if scope == "dictionary":
                        per[entry.domain]["fields"] += len(new)
                        per[entry.domain]["datasets"] += existing is None
                        if not chosen(entry.domain):
                            continue
                    total = totals[scope]
                    total["fields"] += len(new)
                    total["undescribed"]["fields"] += bare
                    if existing is None:
                        total["datasets"] += 1
                        total["undescribed"]["datasets"] += not entry.description
                if building and self.selected(entry.domain):
                    self.desired[home, key] = self.dataset(home, table, entry, existing, keys)
                    entry_of[home, key] = entry
            if self.everything and building:
                for name in rest:
                    table = saved.get(name)
                    if table is not None:
                        self.desired[self.rest, name.casefold()] = self.dataset(self.rest, table, None, None, set())
        rest_columns = sum(entry.columns for name in rest if (entry := saved.entry(name)) is not None)
        totals["everything"]["datasets"] += len(rest)
        totals["everything"]["fields"] += rest_columns
        totals["everything"]["undescribed"]["datasets"] += len(rest)
        totals["everything"]["undescribed"]["fields"] += rest_columns
        report["matched"] = {"tables": len(matched), "of": len(entries), "columns": columns_found,
                             "columns_of": report["found"]["columns"],
                             "missing_tables": self.missing_tables.told(),
                             "missing_columns": self.missing_columns.told()}
        report["skipped"] = self.skipped.told()
        report["domains"] = [{"name": entry.name, "label": entry.label or entry.title,
                              "new": model.get("domain", self.homes[entry.name]) is None,
                              "chosen": chosen(entry.name), **per[entry.name]} for entry in found.domains.values()]
        report["scopes"] = {scope: {**totals[scope], "catalog_datasets": after[scope], "over_limit": after[scope] > limit}
                            for scope in SCOPES}
        report["scopes"]["everything"]["tables"] = {"described": len(described), "undescribed": len(rest)}
        if not building:
            if self.picked:
                return self.end(
                    f"These tables would bring the catalog to {after['dictionary']:,} datasets. A catalog here holds "
                    f"at most {limit:,} (CATALOG_DICTIONARY_MAX_DATASETS, which an operator may raise to 2,000). "
                    "Pick fewer tables.")
            if self.everything:
                return self.end(
                    f"Everything this connection can see would bring the catalog to {after['everything']:,} datasets. "
                    f"An import leaves at most {limit:,} (CATALOG_DICTIONARY_MAX_DATASETS, which an operator may "
                    "raise to 2,000). Bring in only what the dictionary describes.")
            return self.end(
                f"This file would bring the catalog to {after['dictionary']:,} datasets. An import leaves at most "
                f"{limit:,} (CATALOG_DICTIONARY_MAX_DATASETS, which an operator may raise to 2,000). Choose which "
                "of its domains to bring in.")

        # Domains: one per domain of the file that has a row of its own, or a dataset or a query coming in.
        asked = {self.homes.get(entry.domain, entry.domain) for entry in found.queries[:QUERIES]
                 if self.selected(entry.domain)}
        covered = {home for home, _ in self.desired}
        seen: set[str] = set()
        for entry in () if self.picked else found.domains.values():
            home = self.homes[entry.name]
            if self.selected(entry.name) and home not in seen and (entry.where or home in covered or home in asked):
                seen.add(home)
                self.domain(home, entry, entry.label or entry.title)
        if self.rest in covered and self.rest not in seen and not self.picked:
            self.domain(self.rest, None, _title(_text(options.rest_domain)))

        # What someone removed from the catalog, or turned down, stays out unless the person importing asks.
        gone = set()
        if not self.restore:
            candidates = [f"domain:{body['name']}" for _, body, _, _ in self.elements
                          if model.get("domain", body["name"]) is None]
            for (home, key), body in self.desired.items():
                existing = self.bound.get((home, key))
                if existing is None:
                    candidates.append(f"dataset:{body['name']}")
                else:
                    had = {one["name"] for one in existing["fields"]}
                    candidates += [f"dataset:{body['name']}/fields/{one['name']}" for one in body["fields"]
                                   if one["name"] not in had]
            gone = store.decided_about(candidates)
        lost = {ref.split(":", 1)[1] for ref in gone if ref.startswith("domain:")}
        for _, body, _, _ in self.elements:
            if body["name"] in lost:
                self.left_out.add(ref=f"domain:{body['name']}", label=body["label"])
        self.elements = [one for one in self.elements if one[1]["name"] not in lost]
        for (home, key), body in list(self.desired.items()):
            ref = f"dataset:{body['name']}"
            if home in lost or ref in gone:
                del self.desired[home, key]
                self.created.discard(body["name"])
                self.left_out.add(ref=ref, label=body["label"])
                continue
            dropped = [one for one in body["fields"] if f"{ref}/fields/{one['name']}" in gone]
            if dropped:
                names = {one["name"] for one in dropped}
                body["fields"] = [one for one in body["fields"] if one["name"] not in names]
                if names & set(body["primary_key"]):
                    body["primary_key"] = self.bound[home, key]["primary_key"]
                for one in dropped:
                    self.left_out.add(ref=f"{ref}/fields/{one['name']}", label=f"{body['label']} › {one['label']}")
        for (home, key), body in self.desired.items():
            entry = entry_of.get((home, key))
            self.elements.append(("dataset", body, f"Add dataset “{body['label']}” over {body['source']} with "
                                                   f"{len(body['fields']):,} fields",
                                  [f"{found.title}: {entry.where}"] if entry is not None and entry.where else
                                  [f"Table {body['source']} of the source"]))
        with progress.step("Working out relationships"):
            joins = self.relationships(constraints)
        present = {domain["name"] for domain in model.all("domain")} | {body["name"] for kind, body, _, _ in
                                                                         self.elements if kind == "domain"}
        kept_queries = self.queries(present)
        if not self.restore:
            again = store.decided_about([f"{kind}:{body['name']}" for kind, body, _, _ in self.elements
                                         if kind in ("relationship", "verified_query")
                                         and model.get(kind, body["name"]) is None])
            for kind, body, _, _ in self.elements:
                if f"{kind}:{body['name']}" in again:
                    self.left_out.add(ref=f"{kind}:{body['name']}", label=body.get("label") or body.get("question"))
            self.elements = [one for one in self.elements if f"{one[0]}:{one[1]['name']}" not in again]
        return self.split(joins, kept_queries)

    def split(self, joins: dict, kept_queries: int) -> Plan:
        """Turn what the catalog should hold into proposals: those to write at once, and the differences to
        definitions a person reviewed, which wait for a person."""
        options, model = self.options, self.model
        items, held, marks = [], [], {}
        created: dict[str, int] = {}
        changed: set[str] = set()
        waiting = Listed()
        unchanged, bare = 0, {"datasets": 0, "fields": 0}
        for kind, body, summary, evidence in self.elements:
            eid = body["name"]
            try:
                body = normalize(kind, body)
            except ValidationError as error:
                self.issues.add("error", f"{kind} {eid} could not be built: {str(error).splitlines()[0]}")
                continue
            current = model.get(kind, eid)
            if current is None:
                item = {"kind": kind, "id": eid, "after": body, "summary": summary, "evidence": evidence}
                apart = kind == "relationship" and options.publish and not any(
                    name in self.created or f"dataset:{name}" in self.marks for name in (body["from"], body["to"]))
                if apart:  # between two datasets people reviewed: theirs to accept
                    held.append(item)
                    waiting.add(ref=f"{kind}:{eid}", label=body["label"], what=summary)
                    continue
                items.append(item)
                created[kind] = created.get(kind, 0) + 1
                if kind == "dataset":
                    created["field"] = created.get("field", 0) + len(body["fields"])
                    bare["datasets"] += not body["description"]
                    bare["fields"] += sum(1 for one in body["fields"] if not one["description"])
                if options.publish:
                    for ref in refs.element_refs(kind, eid, body):
                        marks[ref] = self.mark(ref)
                continue
            changes = diff(current, body)
            if not changes:
                unchanged += 1
                continue
            now, later = [], []
            for change in changes:
                ref, _, _ = refs.change_targets(kind, eid, change["path"])
                path = change["path"]
                added = kind == "dataset" and len(path) == 2 and path[0] == "fields" and change["before"] is None
                # A field is added at once to a dataset nobody has reviewed yet; any other change goes by the
                # definition it changes.
                open_ = f"{kind}:{eid}" in self.marks if added else ref in self.marks
                if options.publish and not open_:
                    later.append(change)
                    waiting.add(ref=ref, label=(refs.body_of(model, ref) or change["after"] or {}).get("label") or eid,
                                what=describe_change(kind, current, body, change))
                    continue
                now.append(change)
                if added:
                    created["field"] = created.get("field", 0) + 1
                    bare["fields"] += not change["after"].get("description")
                else:
                    changed.add(ref)
                if options.publish:
                    marks[ref] = self.mark(ref)
            if now:
                items.append({"kind": kind, "id": eid, "changes": now, "evidence": evidence})
            if later:
                held.append({"kind": kind, "id": eid, "changes": later, "evidence": evidence})
        made = [(item["kind"], item["id"]) for item in items + held if "after" in item]
        if made:  # nothing an import makes may be broken: what it would publish is checked as a model of its own
            small = Model({"domain": dict(model.elements["domain"])})
            for item in items + held:
                if "after" in item:
                    small.put(item["kind"], item["id"], item["after"])
            for one in small.all("relationship"):
                for name in (one["from"], one["to"]):
                    if small.dataset(name) is None and (there := self.at(name)) is not None:
                        small.put("dataset", name, there)
            fresh = {f"{kind}:{eid}" for kind, eid in made}
            broken = [issue for issue in validate_structure(small, physical=False)
                      if issue["level"] == "error" and issue["element"].split("/")[0] in fresh]
            for issue in broken:
                self.issues.add("error", f"{issue['element']}: {issue['message']}")
            if broken:
                return self.end(f"{len(broken):,} of the definitions this import would make are not valid, so "
                                "nothing can be imported. The problems are listed.")
        updated: dict[str, int] = {}
        for ref in changed:
            kind = "field" if "/fields/" in ref else ref.split(":", 1)[0]
            updated[kind] = updated.get(kind, 0) + 1
        scope = self.report["scopes"][options.scope]
        scope.update(datasets=created.get("dataset", 0), fields=created.get("field", 0), undescribed=bare)
        self.report["plan"] = {
            "create": created, "update": updated, "unchanged": unchanged, "held": waiting.told(),
            "removed": self.left_out.told(), "undescribed": bare, "queries": kept_queries,
            "relationships": {"from_keys": joins["keys"], "from_file": joins["file"],
                              "unclear": joins["unclear"], "without_field": joins["fieldless"],
                              "datasets_without": joins["alone"]},
            "unreviewed": len(marks), "nothing": not items and not held}
        token = refs.digest([options.told(), [[item["kind"], item["id"], item.get("after"), item.get("changes")]
                                              for item in items + held]])
        self.report["token"] = token
        return self.end(None, items=items, held=held, marks=marks, datasets=list(self.desired.values()),
                        domains=sorted({home for home, _ in self.desired}), token=token)

    def at(self, name: str) -> dict | None:
        """A dataset by name: as the import would leave it, else as the model has it."""
        return next((body for body in self.desired.values() if body["name"] == name), None) or self.model.dataset(name)


def picked(tables: Iterable[str], domain: str) -> Dictionary:
    """The tables someone picked by name, as a dictionary: each named once in `domain`, a domain of the catalog
    by its name, with no text. `plan` and `apply` make a new dataset of every column of each, and leave alone
    and list a table that has a dataset in that domain."""
    found = Dictionary(kind="tables")
    home = _text(domain)
    found.domains[home] = DomainEntry(home, home)
    for name in tables:
        if name := _text(name):
            found.table(home, name)
    names = [entry.name for entry in found.tables.values()]
    found.rows = len(names)
    if len(names) <= 3:
        title = " and ".join(part for part in (", ".join(names[:-1]), names[-1] if names else "") if part)
    else:
        title = f"{names[0]}, {names[1]} and {len(names) - 2:,} more tables"
    found.title = title[:LABEL_CHARS]
    return found


def _waiting(title: str, *, held: bool) -> str | None:
    """The change set an earlier import of this file left open, which another import adds to instead of opening
    one more: its proposals when it was left for review, or with `held` its differences to definitions people
    had reviewed."""
    for record in imports.recent(imports.RECENT, kind="dictionary"):
        if record["title"] != title:
            continue
        cs_id = record["summary"].get("held_change_set") if held else \
            (None if record["options"].get("publish") else record["change_set_id"])
        if cs_id and (store.get_change_set(cs_id) or {}).get("status") == "open":
            return cs_id
    return None


def plan(found: Dictionary, options: Options | None = None, *, source: SqlSource | None = None,
         change_set: str | None = None) -> Plan:
    """Work out what importing a dictionary would do, and write nothing. With "Publish now" it is worked out
    against the published catalog; with "Review first" against the change set an earlier import of the file
    left open, when there is one. A pick of tables left for review is worked out against `change_set`, the
    open change set the person is working in, and added to it."""
    options = options or Options()
    if found.kind == "tables":
        options = replace(options, scope="dictionary", domains=None)
        waiting = None if options.publish else change_set
        if waiting is not None and (store.get_change_set(waiting) or {}).get("status") != "open":
            raise Refused(f"Change set {waiting} is not open, so nothing can be added to it.")
    else:
        waiting = None if options.publish else _waiting(found.title, held=False)
    model, revision = store.model_at(waiting)
    # A pick only makes datasets, and nothing is marked of what does not exist yet: no mark is read for it.
    marks = {} if found.kind == "tables" else store.unreviewed()
    made = _Work(found, options, source or active_source(), model, marks).run()
    made.change_set, made.revision = waiting, revision
    if made.held:
        made.held_change_set = _waiting(found.title, held=True)
    return made


def check(found: Dictionary, options: Options | None = None, *, source: SqlSource | None = None,
          change_set: str | None = None) -> dict:
    """What an import would do, for a person to read before anything is written: what the file holds, what of
    it the source has, how much each scope brings in against what the catalog is built for, what would be made,
    changed, left for review or left out, and why. `blocked` says why it cannot go ahead as chosen."""
    return plan(found, options, source=source, change_set=change_set).report


QUICK_WAIVER = "Published at once from a data dictionary. Source data checks were not run."
PICK_WAIVER = "Published at once from tables picked in the Technical catalog. Source data checks were not run."
CHANNELS = {"dictionary": "dictionary", "tables": "technical"}  # the channel of the proposals each kind stages


def _onto(draft: Model, items: list[dict]) -> list[dict]:
    """Proposals that say the same for a draft that may hold some of them already: each change starts from
    what the draft has, and one the draft has no place for is left out."""
    out = []
    for item in items:
        if "after" in item:
            out.append(item)
            continue
        body = draft.get(item["kind"], item["id"])
        changes = []
        for change in item["changes"] if body is not None else ():
            path = change["path"]
            if any(isinstance(step, dict) and get_at(body, path[:n + 1]) is None for n, step in enumerate(path[:-1])):
                continue
            there = get_at(body, path)
            if there != change["after"]:
                changes.append({"path": path, "before": there, "after": change["after"]})
        if changes:
            out.append({**item, "changes": changes})
    return out


def apply(found: Dictionary, options: Options, *, user: str, role: str, expected: str | None = None,
          source: SqlSource | None = None, change_set: str | None = None) -> dict:
    """Import a dictionary: stage what `check` reported as one change set, and with "Publish now" publish it at
    once, each definition marked unreviewed with where it came from. `change_set` is as for `plan`.

    `expected` is the `token` of the check the person saw. When the catalog or the source changed since, so
    that something else would be written, nothing is (`Outdated`). The plan is worked out before the catalog's
    write lock is taken and compared under it, and everything is written in one transaction or not at all.
    Returns the import record, the change sets and the version published."""
    tables = found.kind == "tables"
    if options.publish and not config.QUICK_PUBLISH:
        raise store.PermissionDenied(f"Publishing {'tables' if tables else 'an import'} at once is turned off here "
                                     "(CATALOG_QUICK_PUBLISH). Choose “Review first”.")
    if options.publish and role not in QUICK_ROLES:
        raise store.PermissionDenied(f"Only a developer or a reviewer publishes {'tables' if tables else 'an import'} "
                                     "at once. Choose “Review first”, or ask one of them.")
    for _ in range(3):
        made = plan(found, options, source=source, change_set=change_set)
        if made.blocked:
            raise Refused(made.blocked)
        if expected is not None and made.token != expected:
            if tables:
                raise Outdated("The catalog or the source changed after these tables were checked, so publishing "
                               "them would not do what the check showed. Nothing was written. Check them again.")
            raise Outdated("The catalog or the source changed after the file was checked, so the import would not "
                           "do what the check showed. Nothing was written. Check the file again.")
        with catalog_transaction():
            if store.draft_revision(made.change_set) != made.revision:
                continue  # someone wrote in between: work it out again
            with progress.step("Writing the catalog"):
                return _write(made, found, options, user, role)
    raise Refused("The catalog kept changing while the import was prepared. Nothing was written. Try again.")


def _write(made: Plan, found: Dictionary, options: Options, user: str, role: str) -> dict:
    tables = found.kind == "tables"
    title = found.title or "data dictionary"
    named = f"Onboard {title}" if tables else f"Data dictionary: {title}"
    by = "Picked in the Technical catalog" if tables else "Imported"
    # What was chosen: of a pick, the domain, how many tables, and the two choices its dialog offers.
    chosen = {"domain": next(iter(found.domains), ""), "tables": len(found.tables), "publish": options.publish,
              "fill": options.fill} if tables else options.told()
    record = imports.create(found.kind, found.title, user, chosen)
    channel = CHANNELS[found.kind]
    out = {"change_set": None, "version": None, "staged": 0, "held_change_set": None, "held": 0}

    def staged(cs_id: str | None, name: str, why: str, items: list[dict], **how) -> tuple[str | None, int]:
        """Stage onto a change set, opening it when there is none. One that would stay empty is not kept."""
        opened = cs_id is None
        if opened:
            cs_id = store.create_change_set(name, user, why)["id"]
        count = store.stage(cs_id, items, channel=channel, author=user, **how)
        if opened and not count:
            store.abandon_change_set(cs_id, user, role, "Nothing to publish" if tables else "Nothing to import")
            return None, 0
        return cs_id, count

    if options.publish:
        if made.items:
            out["change_set"], out["staged"] = staged(
                None, named, f"{by} by {user} and published without a review of each definition", made.items,
                accepted_by=user)
            if out["staged"]:
                out["version"] = store.publish_change_set(out["change_set"], user, PICK_WAIVER if tables else QUICK_WAIVER,
                                                          marks=made.marks, import_id=record["id"])
        if made.held:
            held = made.held if made.held_change_set is None else _onto(store.get_model(made.held_change_set), made.held)
            out["held_change_set"], out["held"] = staged(
                made.held_change_set, f"{named} (differences to reviewed definitions)",
                f"What {title} says differently from definitions people have reviewed", held)
    elif made.items:
        out["change_set"], out["staged"] = staged(made.change_set, named, f"{by} by {user} for review", made.items)
    report = made.report
    summary = {**{key: report["plan"][key] for key in ("create", "update", "unchanged", "undescribed", "queries",
                                                        "relationships", "unreviewed")},
               "held": out["held"], "held_change_set": out["held_change_set"],
               "removed": report["plan"]["removed"]["count"], "domains": made.domains, "datasets": len(made.datasets),
               "file": {"rows": found.rows}, "matched": {key: report["matched"][key] for key in
                                                         ("tables", "of", "columns", "columns_of")},
               "issues": {key: report["issues"][key] for key in ("errors", "warnings")}}
    if tables:  # the datasets it made, which a model's work on it covers, and the tables it left as they were
        summary.update(made=[dataset["name"] for dataset in made.datasets], skipped=report["skipped"]["count"])
    record = imports.update(record["id"], change_set_id=out["change_set"], version=out["version"], summary=summary)
    return {**out, "import": record, "report": report, "nothing": not (out["staged"] or out["held"])}
