"""Read an uploaded data dictionary into sheets of rows, and write the filled template people start from.

`opened` turns a CSV, an Excel workbook or a JSON document into `ihub_semantic.dictionary.Sheet`s, whatever
its layout. Which column means what is worked out afterwards, by `dictionary.read`, so nobody edits a file to
fit a template: this module only finds each sheet's header row and hands over its rows.

A CSV and a workbook are read a row at a time from the upload, never held whole as rows, and
`dictionary.read` stops at `CATALOG_DICTIONARY_MAX_ROWS`. A JSON document is parsed whole, within `MAX_BYTES`.
A file is refused past `MAX_BYTES`, a workbook that would unpack to more than `MAX_UNPACKED`, and a row is
read up to `MAX_COLUMNS` cells (docs/scale.md, D-31).

`template` writes the same small dictionary of the licensing sample in each format: rows with a type column
(CSV), a sheet for each kind of row (Excel) and domains with their tables and columns nested (JSON). Each
reads back as the same content.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
import csv
import io
import itertools
import json
from pathlib import PurePath
import zipfile

from ihub_semantic.dictionary import Refused, Sheet, reads_as

MAX_BYTES = 20 * 1024 * 1024
MAX_UNPACKED = 200 * 1024 * 1024  # what a workbook may unpack to: a small file can hold a very large sheet
MAX_COLUMNS = 200
MAX_SHEETS = 40
HEADER_ROWS = 20  # leading rows of a sheet looked through for the one that holds its headers
SEPARATORS = ",;\t|"  # what may separate the cells of a delimited file; the first wins a tie
FORMATS = {"csv": "text/csv; charset=utf-8", "json": "application/json",
           "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
# What a JSON document may call the lists nested in a domain or a table.
_CHILDREN = {"tables": ("tables", "datasets", "entities"), "columns": ("columns", "fields", "attributes"),
             "queries": ("queries", "query_examples"), "relationships": ("relationships", "joins")}


def _cell(value) -> str:
    return "" if value is None else str(value).strip()


def _headed(name: str, rows: Iterator[Sequence]) -> Sheet | None:
    """The sheet these rows make, or None when they are all empty. Its headers are the first of its leading
    rows in which two cells are headers this import knows, else its first row that is not empty: a title or
    a note above the headers is left out, and the rows are numbered as the file numbers them."""
    lead = [list(row)[:MAX_COLUMNS] for row in itertools.islice(rows, HEADER_ROWS)]
    filled = [n for n, row in enumerate(lead) if any(_cell(cell) for cell in row)]
    if not filled:
        return None
    at = next((n for n in filled if sum(reads_as(cell) is not None for cell in lead[n]) >= 2), filled[0])
    headers = [_cell(cell) for cell in lead[at]]
    while headers and not headers[-1]:
        headers.pop()
    return Sheet(name, headers, itertools.chain(lead[at + 1:], rows), first_row=at + 2)


def _encoding(file) -> str:
    """How a delimited file's text is encoded: by its mark when it has one, else UTF-8 when its start reads
    as that, else the Windows encoding spreadsheets save in."""
    start = file.read(64 * 1024)
    file.seek(0)
    if start.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if start.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    try:
        start[:max(0, len(start) - 4)].decode("utf-8")
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8"


def _separator(start: str) -> str:
    """What separates a delimited file's cells: what makes the most cells of one of its leading rows headers
    this import knows, else what its first line has most of. A comma when nothing says otherwise."""
    lines = start.splitlines()[:HEADER_ROWS]

    def known(separator: str) -> int:
        try:
            return max((sum(reads_as(cell) is not None for cell in row)
                        for row in csv.reader(lines, delimiter=separator)), default=0)
        except csv.Error:
            return 0
    best = max(SEPARATORS, key=known)
    if known(best) < 2:
        first = next((line for line in lines if line.strip()), "")
        best = max(SEPARATORS, key=first.count)
    return best


def _delimited(name: str, text, tab: bool) -> Iterator[Sheet]:
    start = text.read(16 * 1024)
    text.seek(0)
    reader = csv.reader(text, delimiter="\t" if tab else _separator(start))

    def rows() -> Iterator[list]:
        try:
            for row in reader:
                yield row[:MAX_COLUMNS]
        except csv.Error as error:
            raise Refused(f"{name} cannot be read as a CSV file at line {reader.line_num}: {error}.") from None
    sheet = _headed(name, rows())
    if sheet is not None:
        yield sheet


def _workbook(file) -> Iterator[Sheet]:
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        with zipfile.ZipFile(file) as packed:
            unpacked = sum(member.file_size for member in packed.infolist())
    except zipfile.BadZipFile:
        raise Refused("This is not an Excel workbook. Save it as .xlsx or as CSV and upload that.") from None
    if unpacked > MAX_UNPACKED:
        raise Refused(f"The workbook unpacks to {unpacked / 2**20:,.0f} MB. Upload one that unpacks to at most "
                      f"{MAX_UNPACKED // 2**20} MB, or save the sheets as CSV files.")
    file.seek(0)
    try:
        book = openpyxl.load_workbook(file, read_only=True, data_only=True)
    except (InvalidFileException, KeyError, ValueError, OSError) as error:
        raise Refused(f"The workbook cannot be opened ({type(error).__name__}). Save it again as .xlsx, or as "
                      "CSV, and upload that.") from None
    try:
        for sheet in [one for one in book.worksheets if one.sheet_state == "visible"][:MAX_SHEETS]:
            found = _headed(sheet.title, sheet.iter_rows(values_only=True))
            if found is not None:
                found.rows = (row[:MAX_COLUMNS] for row in found.rows)
                yield found
    finally:
        book.close()


def _own(item: dict) -> dict:
    """What a JSON object says of itself: its values that are not objects, a list of names as one cell."""
    told = {}
    for key, value in item.items():
        if isinstance(value, list) and all(not isinstance(one, (dict, list)) for one in value):
            told[key] = "; ".join(str(one) for one in value if one is not None)
        elif not isinstance(value, (dict, list)):
            told[key] = value
    return told


def _nested(item: dict, kind: str) -> Iterator[dict]:
    for key in _CHILDREN[kind]:
        if isinstance(item.get(key), list):
            yield from (one for one in item[key] if isinstance(one, dict))


def _document(name: str, data) -> list[Sheet]:
    """The sheets a JSON document makes. A list of rows, or `{"rows": [...]}`, is one sheet whose headers are
    the rows' keys. An object with `domains` (each with `tables`, each with `columns`), or with `tables`, is a
    sheet for each kind of row, every row naming the domain and the table it was nested in."""
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        data = data["rows"]
    if isinstance(data, list):
        if not data or any(not isinstance(row, dict) for row in data):
            raise Refused("A JSON list must hold one object for each row.")
        kept = {name: [_own(row) for row in data]}
    elif isinstance(data, dict) and any(isinstance(data.get(key), list) for key in
                                        ("domains", *_CHILDREN["tables"], *_CHILDREN["queries"],
                                         *_CHILDREN["relationships"])):
        kept = {"domains": [], "tables": [], "columns": [], "queries": [], "relationships": []}

        def table(found: dict, **within) -> None:
            called = found.get("table") or found.get("name")
            kept["tables"].append({**within, **_own(found)})
            kept["columns"] += [{**within, "table": called, **_own(column)} for column in _nested(found, "columns")]
            kept["queries"] += [{**within, "table": called, **_own(query)} for query in _nested(found, "queries")]

        def rest(found: dict, **within) -> None:
            for one in _nested(found, "tables"):
                table(one, **within)
            kept["queries"] += [{**within, **_own(query)} for query in _nested(found, "queries")]
            kept["relationships"] += [{**within, **_own(link)} for link in _nested(found, "relationships")]
        for domain in data.get("domains") if isinstance(data.get("domains"), list) else []:
            if isinstance(domain, dict):
                kept["domains"].append(_own(domain))
                rest(domain, domain=domain.get("domain") or domain.get("name") or domain.get("label"))
        rest(data)
    else:
        raise Refused("Use a JSON list of rows, or an object with “domains” that hold “tables” that hold "
                      "“columns”. The template shows both.")
    sheets = []
    for title, rows in kept.items():
        headers = list(dict.fromkeys(key for row in rows for key in row))
        if rows:
            sheets.append(Sheet(title, headers, [[row.get(header) for header in headers] for row in rows], first_row=1))
    return sheets


@contextmanager
def opened(filename: str, file) -> Iterator[Iterable[Sheet]]:
    """The sheets of an uploaded file, read as they are asked for: `file` is a binary file that can seek, and
    stays open while they are read. Refuses a file that is too large, empty or of a kind this cannot read,
    saying what to upload instead."""
    size = file.seek(0, 2)
    file.seek(0)
    if size > MAX_BYTES:
        raise Refused(f"The file is {size / 2**20:,.0f} MB. Upload a data dictionary of at most "
                      f"{MAX_BYTES // 2**20} MB, or import it in parts.")
    if not size:
        raise Refused("The file is empty.")
    path = PurePath(filename or "")
    kind, name = path.suffix.lower().lstrip("."), path.stem or "file"
    if kind in ("csv", "tsv", "txt"):
        text = io.TextIOWrapper(file, encoding=_encoding(file), newline="", errors="replace")
        try:
            yield _delimited(name, text, tab=kind == "tsv")
        finally:
            text.detach()
    elif kind in ("xlsx", "xlsm"):
        yield _workbook(file)
    elif kind == "json":
        try:
            data = json.load(io.TextIOWrapper(io.BytesIO(file.read()), encoding="utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as error:
            raise Refused(f"The JSON file is not valid: {error}.") from None
        yield _document(name, data)
    elif kind == "xls":
        raise Refused("An .xls workbook is the older Excel format. Save it as .xlsx or as CSV and upload that.")
    else:
        raise Refused("Upload a CSV file, an Excel workbook (.xlsx) or a JSON file.")


# ---------------------------------------------------------------- the template

# A small dictionary of the licensing sample: three of its tables, most of their columns, how they join and
# two questions. What it leaves out (a table's other columns, a description) is what an import then names
# from the source, and what a model may be asked to write.
SAMPLE = {"domains": [{
    "name": "Producer Licensing",
    "description": "Licenses held by producers, what each license allows them to sell, and who holds them.",
    "example_question": "Which producers hold a license in more than one state?",
    "tables": [
        {"name": "PRODUCERS", "label": "Producers", "description": "People and agencies that sell policies for the carrier.",
         "row_meaning": "One producer", "synonyms": ["agents", "agencies"],
         "example_question": "Which producers are based in Ohio?",
         "columns": [
             {"name": "PRODUCER_USERID_C", "label": "Producer ID", "key": True, "synonyms": ["profile key"],
              "description": "Identifier of the producer across the carrier's systems."},
             {"name": "PRODUCER_NAME", "label": "Producer name", "description": "Legal name of the producer.",
              "synonyms": ["agent name", "agency name"]},
             {"name": "HOME_STATE", "label": "Home state",
              "description": "State the producer is based in, as a two-letter code."}]},
        {"name": "PRODUCER_LICENSES", "label": "Licenses",
         "description": "Licenses a producer holds, one for each state that issued one.",
         "row_meaning": "One license held by a producer in one state", "synonyms": ["producer licenses"],
         "columns": [
             {"name": "AGENT_AGENCY_LIC_ID_C", "label": "License ID", "key": True,
              "description": "Identifier of the license record."},
             {"name": "PRODUCER_USERID_C", "label": "Producer ID", "description": "Producer who holds the license."},
             {"name": "LIC_JURIS_ID_C", "label": "License state", "synonyms": ["jurisdiction"],
              "description": "State that issued the license, as a two-letter code."},
             {"name": "LICENSE_NUMBER", "label": "License number", "description": "Number the state issued the license under."},
             {"name": "LIC_STATUS", "label": "License status",
              "description": "Where the license stands: A is active, P pending, I inactive and T terminated."}]},
        {"name": "PRODUCER_LOA", "label": "Lines of authority",
         "description": "What each license allows its holder to sell.", "synonyms": ["LOA"],
         "columns": [
             {"name": "LOA_ID", "label": "Line of authority ID", "key": True},
             {"name": "AGENT_AGENCY_LIC_ID_C", "label": "License ID",
              "description": "License the line of authority belongs to."}]}],
    "relationships": [
        {"from_table": "PRODUCER_LICENSES", "from_column": "PRODUCER_USERID_C", "to_table": "PRODUCERS",
         "to_column": "PRODUCER_USERID_C", "label": "License held by producer"},
        {"from_table": "PRODUCER_LOA", "from_column": "AGENT_AGENCY_LIC_ID_C", "to_table": "PRODUCER_LICENSES",
         "to_column": "AGENT_AGENCY_LIC_ID_C", "label": "Line of authority of a license"}],
    "queries": [
        {"question": "How many active licenses are there in each state?",
         "sql": "SELECT LIC_JURIS_ID_C, COUNT(*) AS LICENSES FROM PRODUCER_LICENSES WHERE LIC_STATUS = 'A' "
                "GROUP BY LIC_JURIS_ID_C"}],
}]}
# One row of the template for each thing the sample says, by kind, under the headers a spreadsheet would use.
_SHEETS = {
    "Domains": ("domain", ["Domain", "Description", "Example question"]),
    "Tables": ("table", ["Domain", "Table", "Label", "Description", "Row meaning", "Synonyms", "Example question"]),
    "Columns": ("column", ["Domain", "Table", "Column", "Label", "Description", "Synonyms", "Key"]),
    "Relationships": ("relationship", ["Domain", "From table", "From column", "To table", "To column", "Label"]),
    "Queries": ("query", ["Domain", "Example question", "SQL"]),
}
_KEYS = {"Domain": "domain", "Table": "table", "Column": "column", "Label": "label", "Description": "description",
         "Row meaning": "row_meaning", "Synonyms": "synonyms", "Key": "key", "Example question": "example_question",
         "SQL": "sql", "From table": "from_table", "From column": "from_column", "To table": "to_table",
         "To column": "to_column"}


def _sample_rows() -> dict[str, list[dict]]:
    """The sample as rows, by the sheet each belongs to."""
    rows: dict[str, list[dict]] = {title: [] for title in _SHEETS}

    def told(item: dict, **more) -> dict:
        row = {**_own(item), **more}
        row.pop("name", None)
        row["key"] = "yes" if row.get("key") else ""
        return row
    for domain in SAMPLE["domains"]:
        name = domain["name"]
        rows["Domains"].append(told(domain, domain=name))
        for table in domain["tables"]:
            rows["Tables"].append(told(table, domain=name, table=table["name"]))
            rows["Columns"] += [told(column, domain=name, table=table["name"], column=column["name"])
                                for column in table["columns"]]
        rows["Relationships"] += [told(link, domain=name) for link in domain["relationships"]]
        rows["Queries"] += [told(query, domain=name, example_question=query["question"]) for query in domain["queries"]]
    return rows


def template(kind: str) -> tuple[str, str, bytes]:
    """The filled template in one format: (file name, media type, content)."""
    if kind not in FORMATS:
        raise ValueError(f"A template is one of: {', '.join(FORMATS)}")
    rows = _sample_rows()
    if kind == "json":
        content = json.dumps(SAMPLE, indent=2, ensure_ascii=False).encode("utf-8")
    elif kind == "csv":
        headers = ["Type", *dict.fromkeys(header for _, wanted in _SHEETS.values() for header in wanted)]
        out = io.StringIO(newline="")
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(headers)
        for title, (row_type, wanted) in _SHEETS.items():
            for row in rows[title]:
                writer.writerow([row_type] + [row.get(_KEYS[header], "") if header in wanted else "" for header in headers[1:]])
        content = out.getvalue().encode("utf-8-sig")  # with the mark Excel needs to read it as UTF-8
    else:
        from openpyxl import Workbook
        from openpyxl.styles import Font
        book = Workbook()
        book.remove(book.active)
        for title, (_, wanted) in _SHEETS.items():
            sheet = book.create_sheet(title)
            sheet.append(wanted)
            for row in rows[title]:
                sheet.append([row.get(_KEYS[header], "") for header in wanted])
            for cell in sheet[1]:
                cell.font = Font(bold=True)
            sheet.freeze_panes = "A2"
            for letter, header in zip("ABCDEFGHIJ", wanted):
                sheet.column_dimensions[letter].width = 60 if header in ("Description", "SQL", "Example question") else 24
        packed = io.BytesIO()
        book.save(packed)
        content = packed.getvalue()
    return f"data-dictionary-template.{kind}", FORMATS[kind], content
