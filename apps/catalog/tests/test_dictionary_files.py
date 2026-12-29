"""An uploaded data dictionary becomes sheets of rows, whatever it was saved as (`catalog_api.dictionary_files`)."""
from dataclasses import asdict
import io
import json

import pytest

from catalog_api import dictionary_files
from ihub_semantic import config, dictionary, store
from ihub_semantic.db import changed
from ihub_semantic.sources import SQLiteSource
from ihub_semantic.storage import fulltext
from samples.producer_licensing import dictionary_demo


def read(name, content, **how):
    with dictionary_files.opened(name, io.BytesIO(content)) as sheets:
        return dictionary.read(sheets, title=name, **how)


def plain(found):
    """What was read, without where each thing was read from."""
    def bare(entry):
        told = asdict(entry) if not isinstance(entry, dict) else entry
        return {key: bare(value) if isinstance(value, dict) else value for key, value in told.items() if key != "where"}
    return {"domains": {name: bare(entry) for name, entry in found.domains.items()},
            "tables": {key: bare(entry) for key, entry in found.tables.items()},
            "queries": [bare(entry) for entry in found.queries], "links": [bare(entry) for entry in found.links]}


CSV = (b"Subject Area;Table Name;Column Name;Business Name;Definition\r\n"
       b"Producer Licensing;PRODUCERS;PRODUCER_NAME;Producer name;Legal name; as licensed\r\n")


def test_each_template_reads_as_the_same_dictionary_and_matches_the_licensing_source():
    made = {kind: dictionary_files.template(kind) for kind in dictionary_files.FORMATS}
    assert {kind: (name, media.split(";")[0]) for kind, (name, media, _) in made.items()} == {
        "csv": ("data-dictionary-template.csv", "text/csv"), "json": ("data-dictionary-template.json", "application/json"),
        "xlsx": ("data-dictionary-template.xlsx", dictionary_files.FORMATS["xlsx"])}
    found = {kind: read(name, content) for kind, (name, _, content) in made.items()}
    for kind, one in found.items():
        assert one.needs == [] and one.issues.items == [], kind
    assert plain(found["csv"]) == plain(found["xlsx"]) == plain(found["json"])
    one = found["xlsx"]
    assert [sheet["name"] for sheet in one.sheets] == ["Domains", "Tables", "Columns", "Relationships", "Queries"]
    domain = one.domains["producer_licensing"]
    assert domain.description.startswith("Licenses held by producers") and len(domain.examples) == 1
    assert sorted(table.name for table in one.tables.values()) == ["PRODUCERS", "PRODUCER_LICENSES", "PRODUCER_LOA"]
    producers = one.tables["producer_licensing", "producers"]
    assert (producers.label, producers.row_meaning, producers.synonyms) == ("Producers", "One producer", ("agents", "agencies"))
    assert producers.columns["producer_userid_c"].key and not producers.columns["home_state"].key
    assert len(one.links) == 2 and len(one.queries) == 1 and one.queries[0].sql.startswith("SELECT LIC_JURIS_ID_C")
    # Everything it names is in the licensing source: the template is a dictionary that imports as it is.
    report = dictionary.check(one)
    assert report["matched"]["tables"] == report["matched"]["of"] == 3
    assert report["matched"]["columns"] == report["matched"]["columns_of"] == 10
    assert report["issues"]["errors"] == 0 and report["blocked"] is None


def test_the_licensing_sample_imports_as_it_is_into_the_tables_of_its_demo(tmp_path):
    source = SQLiteSource(dictionary_demo.prepare(tmp_path), "local", cache_dir=tmp_path / "schema")
    found = read(dictionary_demo.DICTIONARY.name, dictionary_demo.DICTIONARY.read_bytes())
    assert found.needs == [] and found.issues.items == []
    assert sorted(table.name for table in found.tables.values()) == sorted(dictionary_demo.TABLES)
    store.clear()  # an empty catalog, as the demo starts with
    fulltext.clear()
    changed(reset=True)
    report = dictionary.check(found, source=source)
    empty = {"count": 0, "items": []}
    assert report["matched"] == {"tables": 7, "of": 7, "columns": 51, "columns_of": 51, "missing_tables": empty,
                                 "missing_columns": empty}
    assert report["issues"] == {"items": [], "errors": 0, "warnings": 0} and report["blocked"] is None
    # The two choices of how much comes in: the columns the file describes, or all the tables have. The file
    # leaves two of its columns without a description, and says nothing of the other 41.
    assert {name: (one["datasets"], one["fields"], one["undescribed"]["fields"]) for name, one in report["scopes"].items()} == {
        "dictionary": (7, 51, 2), "everything": (7, 92, 43)}
    # The three keys the source declares and the three joins only the file knows; its SQL is kept, not run.
    assert report["plan"]["create"] == {"domain": 1, "dataset": 7, "field": 51, "relationship": 6, "verified_query": 2}
    # The mapping of codes joins on a state and a code and can match several rows: the file draws no line to it.
    assert report["plan"]["relationships"] == {"from_keys": 3, "from_file": 3, "unclear": 0, "without_field": 0,
                                               "datasets_without": 1}
    assert report["plan"]["unreviewed"] == 67
    # Brought in whole, the 41 columns the file leaves out are named from the source and marked as such.
    out = dictionary.apply(found, dictionary.Options(scope="everything"), user="j.doe", role="developer", source=source)
    marks = store.unreviewed()
    assert out["version"] == 1 and len(marks) == 108
    assert marks["dataset:producer_licenses/fields/lic_juris_id_c"]["origin"] == "dictionary"
    assert marks["dataset:producer_licenses/fields/modified_time"]["origin"] == "source"
    model = store.published_model()
    joins = {(one["from"], one["to"]): one for one in model.all("relationship")}
    assert {pair: one["cardinality"] for pair, one in joins.items()} == {
        ("producer_licenses", "producer_key"): "many_to_one", ("agent_contracts", "producer_key"): "many_to_one",
        ("agency_contracts", "producer_key"): "many_to_one", ("producer_key", "producer_ind"): "many_to_one",
        ("producer_loa", "producer_licenses"): "many_to_one", ("agent_contracts", "agency_contracts"): "many_to_one"}
    assert joins["producer_loa", "producer_licenses"]["label"] == "Line of authority of a license"
    licenses = model.get("dataset", "producer_licenses")
    assert (licenses["label"], licenses["primary_key"]) == ("Licenses", ["producer_userid_c", "agent_agency_lic_id_c"])
    assert len(licenses["fields"]) == 22 and licenses["fields"][1]["label"] == "Modified time"
    # An answer that names no column shows the first ones the file describes, not the table's audit columns.
    assert licenses["settings"]["default_columns"] == ["producer_userid_c", "agent_agency_lic_id_c", "lic_juris_id_c",
                                                       "license_type_c", "license_no_c"]
    state = next(one for one in licenses["fields"] if one["name"] == "lic_juris_id_c")
    assert (state["label"], state["ai_context"]["synonyms"]) == ("License state", ["jurisdiction", "state"])
    assert {one["status"] for one in model.all("verified_query")} == {"evidence"}


def test_a_csv_is_read_whatever_separates_and_encodes_it():
    found = read("export.csv", CSV)
    column = found.tables["producer_licensing", "producers"].columns["producer_name"]
    assert (column.label, column.description, column.where) == ("Producer name", "Legal name", "export, row 2")
    marked = read("export.csv", b"\xef\xbb\xbf" + CSV.replace(b";", b","))
    assert marked.tables["producer_licensing", "producers"].columns["producer_name"].description == "Legal name"
    tabbed = read("export.tsv", CSV.replace(b";", b"\t"))
    assert tabbed.tables["producer_licensing", "producers"].columns["producer_name"].label == "Producer name"
    # A spreadsheet's Windows encoding, and its UTF-16 export.
    latin = read("export.csv", "Domain,Table,Column,Description\r\nVentes,CLIENTS,NOM,Nom du client référencé\r\n".encode("cp1252"))
    assert latin.tables["ventes", "clients"].columns["nom"].description == "Nom du client référencé"
    wide = read("export.csv", "Domain,Table,Column,Description\r\nVentes,CLIENTS,NOM,Nom du client référencé\r\n".encode("utf-16"))
    assert wide.tables["ventes", "clients"].columns["nom"].description == "Nom du client référencé"


def test_a_title_above_the_headers_is_left_out_and_rows_keep_the_files_numbers():
    text = ("Data dictionary of the licensing system,,,\r\nExported 2026-12-01,,,\r\n,,,\r\n"
            "Domain,Table,Column,Description\r\n"
            "Producer Licensing,PRODUCERS,HOME_STATE,State of the producer\r\n"
            ",,,\r\n"
            "Producer Licensing,,HOME_STATE,A column of no table\r\n")
    found = read("licensing.csv", text.encode())
    assert [column["header"] for column in found.sheets[0]["columns"]] == ["Domain", "Table", "Column", "Description"]
    assert found.tables["producer_licensing", "producers"].columns["home_state"].where == "licensing, row 5"
    assert [(issue["level"], issue["where"]) for issue in found.issues.items] == [("error", "licensing, row 7")]


def test_json_is_read_as_rows_or_as_domains_with_their_tables_and_columns():
    rows = [{"type": "table", "domain": "Sales", "name": "ORDERS", "definition": "Orders placed", "aliases": ["purchases", "sales orders"]},
            {"type": "column", "domain": "Sales", "table": "ORDERS", "name": "ORDER_ID", "business_name": "Order ID", "pk": True}]
    flat = read("sales.json", json.dumps(rows).encode())
    wrapped = read("sales.json", json.dumps({"rows": rows}).encode())
    nested = read("sales.json", json.dumps({"domains": [{"name": "Sales", "tables": [
        {"name": "ORDERS", "definition": "Orders placed", "aliases": ["purchases", "sales orders"],
         "columns": [{"name": "ORDER_ID", "business_name": "Order ID", "pk": True}]}]}]}).encode())
    assert plain(flat) == plain(wrapped) == plain(nested)
    orders = flat.tables["sales", "orders"]
    assert (orders.description, orders.synonyms) == ("Orders placed", ("purchases", "sales orders"))
    assert (orders.columns["order_id"].label, orders.columns["order_id"].key) == ("Order ID", True)
    # Tables may stand without a domain around them, each naming its own.
    bare = read("sales.json", json.dumps({"tables": [{"domain": "Sales", "table": "ORDERS", "fields": [
        {"name": "ORDER_ID", "label": "Order ID"}]}]}).encode())
    assert bare.tables["sales", "orders"].columns["order_id"].label == "Order ID"
    with pytest.raises(dictionary.Refused, match="not valid"):
        read("sales.json", b'{"domains": [')
    with pytest.raises(dictionary.Refused, match="object with “domains”"):
        read("sales.json", b'{"version": 2}')
    with pytest.raises(dictionary.Refused, match="one object for each row"):
        read("sales.json", b'[1, 2]')


def test_a_workbook_is_read_a_sheet_at_a_time_and_its_notes_are_left_out():
    from openpyxl import Workbook
    book = Workbook()
    notes = book.active
    notes.title = "Read me"
    notes.append(["How to fill in this workbook"])
    notes.append(["Describe each table, then each column."])
    columns = book.create_sheet("Columns")
    columns.append(["Licensing data dictionary"])
    columns.append([])
    columns.append(["Domain", "Table Name", "Column Name", "Definition", "PK"])
    columns.append(["Producer Licensing", "PRODUCERS", "PRODUCER_USERID_C", "Identifier of the producer", "Y"])
    columns.append(["Producer Licensing", "PRODUCERS", "HOME_STATE", "State of the producer", None])
    columns.append([None, None, None, None, None])
    columns.append(["Producer Licensing", "PRODUCERS", 20261201, 42, None])
    hidden = book.create_sheet("Old columns")
    hidden.append(["Domain", "Table Name", "Column Name"])
    hidden.append(["Producer Licensing", "RETIRED", "GONE"])
    hidden.sheet_state = "hidden"
    packed = io.BytesIO()
    book.save(packed)
    found = read("licensing.xlsx", packed.getvalue())
    assert [(sheet["name"], sheet["rows"], sheet["type"]) for sheet in found.sheets] == [("Read me", 1, None), ("Columns", 4, "column")]
    producers = found.tables["producer_licensing", "producers"]
    assert list(producers.columns) == ["producer_userid_c", "home_state", "20261201"] and len(found.tables) == 1
    assert producers.columns["producer_userid_c"].key and producers.columns["home_state"].where == "Columns, row 5"
    assert producers.columns["20261201"].description == "42"  # a cell that holds a number is read as its text
    assert found.needs == [] and found.issues.items == []


def test_a_file_that_cannot_be_read_says_what_to_upload_instead(monkeypatch):
    for name, content, said in [
            ("dictionary.xls", b"\xd0\xcf\x11\xe0", "older Excel format"), ("dictionary.pdf", b"%PDF", "Upload a CSV file"),
            ("dictionary.csv", b"", "is empty"), ("dictionary.xlsx", b"not a workbook at all", "not an Excel workbook")]:
        with pytest.raises(dictionary.Refused, match=said):
            read(name, content)
    monkeypatch.setattr(dictionary_files, "MAX_BYTES", 1024)
    with pytest.raises(dictionary.Refused, match="at most 0 MB"):
        read("dictionary.csv", b"x" * 2000)
    monkeypatch.undo()
    _, _, workbook = dictionary_files.template("xlsx")
    monkeypatch.setattr(dictionary_files, "MAX_UNPACKED", 1024)
    with pytest.raises(dictionary.Refused, match="unpacks to"):
        read("dictionary.xlsx", workbook)


def test_a_long_file_stops_at_the_row_limit_without_being_read_to_its_end(monkeypatch):
    monkeypatch.setattr(config, "DICTIONARY_MAX_ROWS", 100)
    lines = [b"Domain,Table,Column"] + [b"Sales,ORDERS,C%d" % n for n in range(50_000)]
    file = io.BytesIO(b"\r\n".join(lines))
    with dictionary_files.opened("long.csv", file) as sheets, pytest.raises(dictionary.TooLarge, match="more than 100 rows"):
        dictionary.read(sheets, title="long.csv")
    assert file.tell() < len(file.getvalue()) // 4
    wide = b"Domain,Table,Column," + b",".join(b"X%d" % n for n in range(500)) + b"\r\nSales,ORDERS,C1," + b"," * 499
    with dictionary_files.opened("wide.csv", io.BytesIO(wide)) as sheets:
        (sheet,) = list(sheets)
        assert len(sheet.headers) == dictionary_files.MAX_COLUMNS and len(next(iter(sheet.rows))) == dictionary_files.MAX_COLUMNS
