"""A data dictionary becomes a catalog (`ihub_semantic.dictionary`).

What a file says is read whatever its layout, found in the source by name, and published as one change set
whose definitions are marked unreviewed. Importing again changes what is still unreviewed, leaves what people
reviewed or removed to them, and writes exactly what the check showed."""
from dataclasses import asdict
import sqlite3

import pytest

from ihub_semantic import config, dictionary, imports, store
from ihub_semantic.db import changed
from ihub_semantic.dictionary import Options, Sheet
from ihub_semantic.sources import SQLiteSource, SourceNotReady
from ihub_semantic.storage import fulltext

DEV = {"user": "j.doe", "role": "developer"}
# One row per column, the table said again on each: the commonest export of a modelling tool.
WIDE = ["Subject Area", "Table Name", "Table Description", "Column Name", "Business Name", "Definition", "Synonyms",
        "Type"]
ROWS = [
    ["Producer Licensing", "PRODUCERS", "People and agencies that sell policies", "PRODUCER_NAME", "Producer name",
     "Legal name of the producer", "agent name; agency name", "varchar"],
    ["Producer Licensing", "PRODUCERS", "", "HOME_STATE", "", "State the producer is based in", "", "char(2)"],
    ["Producer Licensing", "dbo.[PRODUCER_LICENSES]", "Licenses a producer holds", "LIC_JURIS_ID_C", "License state",
     "State that issued the license", "", "varchar"],
    ["Producer Licensing", "PRODUCER_LICENSES", "", "LICENSE_NUMBER", "License number", "", "", "varchar"],
    ["Producer Licensing", "PRODUCER_LICENSES", "", "NOT_A_COLUMN", "Ghost", "A column the source does not have", "", ""],
    ["Producer Licensing", "POLICY_ARCHIVE", "A table the source does not have", "POLICY_ID", "Policy", "", "", ""],
]


def licensing(rows=ROWS, title="licensing.csv", **how):
    return dictionary.read([Sheet("Sheet1", WIDE, [list(row) for row in rows])], title=title, **how)


def empty():
    """A catalog with nothing in it over the licensing source, as a new deployment has."""
    store.clear()
    fulltext.clear()
    changed(reset=True)


def bring(found=None, options=None, **how):
    return dictionary.apply(found or licensing(), options or Options(), **{**DEV, **how})


def publish(cs_id):
    for proposal in store.list_proposals(cs_id):
        if proposal["status"] == "pending":
            store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    return store.publish_change_set(cs_id, "r.kim")


def plain(found):
    """What was read, without where each thing was read from."""
    def bare(entry):
        return {key: bare(value) if isinstance(value, dict) else value
                for key, value in (asdict(entry) if not isinstance(entry, dict) else entry).items() if key != "where"}
    return {"domains": {name: bare(entry) for name, entry in found.domains.items()},
            "tables": {key: bare(entry) for key, entry in found.tables.items()},
            "queries": [bare(entry) for entry in found.queries], "links": [bare(entry) for entry in found.links]}


# ---------------------------------------------------------------- reading a file

def test_a_sheet_of_one_row_per_column_is_read_by_its_headers():
    found = licensing()
    assert found.needs == [] and found.issues.items == [] and found.rows == 6
    assert [(entry.name, entry.title, entry.label) for entry in found.domains.values()] == \
        [("producer_licensing", "Producer Licensing", "")]
    producers = found.tables["producer_licensing", "producers"]
    assert (producers.name, producers.description) == ("PRODUCERS", "People and agencies that sell policies")
    name = producers.columns["producer_name"]
    assert (name.name, name.label, name.description, name.synonyms, name.where) == \
        ("PRODUCER_NAME", "Producer name", "Legal name of the producer", ("agent name", "agency name"), "Sheet1, row 2")
    # A schema and brackets around a name are taken off; a column of data types is not a kind of row.
    licenses = found.tables["producer_licensing", "producer_licenses"]
    assert (licenses.name, licenses.schema, list(licenses.columns)) == \
        ("PRODUCER_LICENSES", "dbo", ["lic_juris_id_c", "license_number", "not_a_column"])
    assert found.sheets == [{"name": "Sheet1", "rows": 6, "type": None, "columns": [
        {"header": header, "reads": reads} for header, reads in zip(WIDE, [
            "domain", "table", "table_description", "column", "label", "description", "synonyms", None])]}]


def test_a_sheet_for_each_kind_and_one_sheet_with_a_type_column_say_the_same():
    sql = "SELECT COUNT(*) FROM PRODUCERS"
    by_sheet = dictionary.read([
        Sheet("Domains", ["Name", "Label", "Description", "Example question"],
              [["producer_licensing", "Producer Licensing", "Who may sell what, and where", "Who is licensed in Ohio?"]]),
        Sheet("Tables", ["Domain", "Name", "Label", "Description", "Row meaning", "Synonyms"],
              [["producer_licensing", "PRODUCERS", "Producers", "People and agencies", "One producer", "agents, agencies"]]),
        Sheet("Columns", ["Domain", "Table", "Name", "Label", "Description", "Key"],
              [["producer_licensing", "PRODUCERS", "PRODUCER_USERID_C", "Producer ID", "Identifier", "yes"]]),
        Sheet("Relationships", ["Domain", "From table", "From column", "To table", "To column", "Cardinality"],
              [["producer_licensing", "PRODUCER_LICENSES", "PRODUCER_USERID_C", "PRODUCERS", "PRODUCER_USERID_C", "N:1"]]),
        Sheet("Queries", ["Domain", "Question", "SQL"], [["producer_licensing", "How many producers?", sql]])])
    headers = ["type", "domain", "table", "name", "label", "description", "row meaning", "synonyms", "key",
               "example question", "sql", "from table", "from column", "to table", "to column", "cardinality"]
    blank = dict.fromkeys(headers, "")

    def row(**cells):
        return list({**blank, **{key.replace("_", " "): value for key, value in cells.items()}}.values())
    one = dictionary.read([Sheet("Dictionary", headers, [
        row(type="domain", name="producer_licensing", label="Producer Licensing",
            description="Who may sell what, and where", example_question="Who is licensed in Ohio?"),
        row(type="table", domain="producer_licensing", name="PRODUCERS", label="Producers",
            description="People and agencies", row_meaning="One producer", synonyms="agents, agencies"),
        row(type="column", domain="producer_licensing", table="PRODUCERS", name="PRODUCER_USERID_C",
            label="Producer ID", description="Identifier", key="yes"),
        row(type="relationship", domain="producer_licensing", from_table="PRODUCER_LICENSES",
            from_column="PRODUCER_USERID_C", to_table="PRODUCERS", to_column="PRODUCER_USERID_C", cardinality="N:1"),
        row(type="query", domain="producer_licensing", example_question="How many producers?", sql=sql)])])
    assert by_sheet.needs == one.needs == [] and by_sheet.issues.items == one.issues.items == []
    assert plain(by_sheet) == plain(one)
    domain = by_sheet.domains["producer_licensing"]
    assert (domain.label, domain.examples) == ("Producer Licensing", ["Who is licensed in Ohio?"])
    table = by_sheet.tables["producer_licensing", "producers"]
    assert (table.label, table.row_meaning, table.synonyms) == ("Producers", "One producer", ("agents", "agencies"))
    assert table.columns["producer_userid_c"].key is True
    link = by_sheet.links[0]
    assert (link.from_table, link.from_columns, link.to_table, link.cardinality) == \
        ("PRODUCER_LICENSES", ["PRODUCER_USERID_C"], "PRODUCERS", "many_to_one")
    assert (by_sheet.queries[0].question, by_sheet.queries[0].sql) == ("How many producers?", sql)


def test_what_the_headers_do_not_say_is_asked_and_not_guessed():
    def export(**how):
        return dictionary.read([Sheet("Export", ["Obj", "Fld", "Notes"], [["PRODUCERS", "HOME_STATE", "State"]])],
                               title="export.csv", **how)
    found = export()
    assert [need["column"] for need in found.needs] == ["table"]
    report = dictionary.check(found)
    assert report["blocked"] and report["plan"] is None and report["needs"] == found.needs
    assert report["file"]["sheets"][0]["columns"] == [{"header": header, "reads": None}
                                                      for header in ("Obj", "Fld", "Notes")]
    reads = {"Export": {"Obj": "table", "Fld": "column", "Notes": "description"}}
    assert [(need["column"], need["rows"]) for need in export(mapping=reads).needs] == [("domain", 1)]
    told = export(mapping=reads, default_domain="Producer Licensing")
    assert told.needs == []
    assert told.tables["producer_licensing", "producers"].columns["home_state"].description == "State"
    # A name that could be a table or a column, with nothing to tell which.
    bare = dictionary.read([Sheet("Things", ["Domain", "Name", "Description"], [["Sales", "ORDERS", "Orders placed"]])])
    assert [need["column"] for need in bare.needs] == ["type"]


def test_a_row_with_a_problem_is_named_and_the_other_rows_are_read():
    found = dictionary.read([Sheet("Dictionary", ["Type", "Domain", "Table", "Name", "Label", "Description"], [
        ["domain", "Producer Licensing", "", "", "Licensing", "Who may sell what, and where"],
        ["table", "Producer Licensing", "", "PRODUCERS", "Producers", ""],
        ["column", "Producer Licensing", "", "HOME_STATE", "", "A column of no table"],
        ["colum", "Producer Licensing", "PRODUCERS", "HOME_STATE", "", ""],
        ["column", "Producer Licensing", "PRODUCERS", "HOME_STATE", "Home state", "Where the producer is based"],
        ["column", "Producer Licensing", "PRODUCERS", "HOME_STATE", "", "Something else"],
        ["", "", "", "", "", "A note about nothing"]])])
    assert found.needs == []
    assert found.issues.items == [
        {"level": "error", "where": "Dictionary, row 4", "message": "A column row needs its table and its column name."},
        {"level": "error", "where": "Dictionary, row 5",
         "message": "“colum” is not a kind of row. Use domain, table, column, query or relationship."},
        {"level": "warning", "where": "Dictionary, row 7",
         "message": "PRODUCERS.HOME_STATE is described twice. The description of Dictionary, row 6 is kept."},
        {"level": "warning", "where": "", "message": "1 row names no domain, table or column and is left out."}]
    assert found.domains["producer_licensing"].label == "Licensing"
    column = found.tables["producer_licensing", "producers"].columns["home_state"]
    assert (column.label, column.description) == ("Home state", "Where the producer is based")


def test_a_file_is_read_up_to_a_number_of_rows(monkeypatch):
    monkeypatch.setattr(config, "DICTIONARY_MAX_ROWS", 100)
    rows = (["Sales", "ORDERS", f"C{n}"] for n in range(1000))
    with pytest.raises(dictionary.TooLarge, match="more than 100 rows"):
        dictionary.read([Sheet("Columns", ["domain", "table", "column"], rows)])


# ---------------------------------------------------------------- the check

def test_a_check_says_what_would_come_in_and_writes_nothing():
    empty()
    report = dictionary.check(licensing())
    assert report["blocked"] is None and report["needs"] == []
    assert report["found"] == {"domains": 1, "tables": 3, "columns": 6, "queries": 0, "relationships": 0}
    assert report["source"] == {"state": "ready", "tables": 7, "columns": 28}
    assert report["matched"] == {
        "tables": 2, "of": 3, "columns": 4, "columns_of": 6,
        "missing_tables": {"count": 1, "items": [
            {"table": "POLICY_ARCHIVE", "domain": "producer_licensing", "where": "Sheet1, row 7"}]},
        "missing_columns": {"count": 1, "items": [
            {"table": "PRODUCER_LICENSES", "column": "NOT_A_COLUMN", "where": "Sheet1, row 6"}]}}
    # Each choice with its own numbers: the described columns and the key columns, or every column of every table.
    assert report["scopes"]["dictionary"] == {"datasets": 2, "fields": 6, "undescribed": {"datasets": 0, "fields": 3},
                                               "catalog_datasets": 2, "over_limit": False}
    assert report["scopes"]["everything"] == {"datasets": 7, "fields": 28, "undescribed": {"datasets": 5, "fields": 25},
                                               "catalog_datasets": 7, "over_limit": False,
                                               "tables": {"described": 2, "undescribed": 5}}
    assert report["domains"] == [{"name": "producer_licensing", "label": "Producer Licensing", "new": True,
                                  "chosen": True, "tables": 3, "found": 2, "datasets": 2, "fields": 6}]
    plan = report["plan"]
    assert plan["create"] == {"domain": 1, "dataset": 2, "field": 6} and plan["update"] == {}
    assert plan["unreviewed"] == 9 and plan["held"]["count"] == plan["removed"]["count"] == 0
    assert plan["undescribed"] == {"datasets": 0, "fields": 3} and not plan["nothing"]
    assert report["issues"] == {"items": [], "errors": 0, "warnings": 0}
    # The other choice, asked for, is counted the same way it was announced.
    assert dictionary.check(licensing(), Options(scope="everything"))["plan"]["create"] == \
        {"domain": 2, "dataset": 7, "field": 28}
    assert store.published_version() == 0 and store.list_change_sets() == [] and imports.recent() == []


def test_while_the_schema_is_first_read_a_check_says_how_far_it_is():
    class Reading:
        def snapshot(self, wait_s=2.0):
            raise SourceNotReady({"done": 120, "total": 1198})
    report = dictionary.check(licensing(), source=Reading())
    assert report["source"] == {"state": "reading", "done": 120, "total": 1198}
    assert report["blocked"] == "The source schema is still being read (120 of 1,198 tables read). Try again shortly."
    assert report["found"]["tables"] == 3 and report["plan"] is None


def test_above_what_a_catalog_is_built_for_the_file_asks_which_domains(monkeypatch):
    empty()
    monkeypatch.setattr(config, "DICTIONARY_MAX_DATASETS", 3)
    found = dictionary.read([Sheet("Tables", ["Domain", "Table", "Description"], [
        ["Producer Licensing", "PRODUCERS", "People and agencies that sell policies"],
        ["Producer Licensing", "PRODUCER_LICENSES", "Licenses a producer holds"],
        ["Contracting", "AGENT_CONTRACTS", "Contracts with producers"],
        ["Contracting", "PRODUCER_APPOINTMENTS", ""]])], title="tables.csv")
    report = dictionary.check(found)
    assert report["plan"] is None and report["limit"] == 3
    assert report["blocked"].startswith("This file would bring the catalog to 4 datasets. An import leaves at most 3")
    assert [(d["name"], d["found"], d["datasets"], d["fields"]) for d in report["domains"]] == \
        [("producer_licensing", 2, 2, 9), ("contracting", 2, 2, 10)]
    assert report["scopes"]["dictionary"]["over_limit"] and report["scopes"]["everything"]["catalog_datasets"] == 7
    with pytest.raises(dictionary.Refused, match="Choose which of its domains"):
        bring(found)
    # Everything the connection sees is shown with its numbers and held back, not cut short.
    whole = dictionary.check(found, Options(scope="everything"))
    assert whole["blocked"].startswith("Everything this connection can see would bring the catalog to 7 datasets")
    assert whole["scopes"]["everything"]["datasets"] == 7 and whole["plan"] is None
    chosen = Options(domains=("contracting",))
    report = dictionary.check(found, chosen)
    assert report["blocked"] is None and report["plan"]["create"] == {"domain": 1, "dataset": 2, "field": 10}
    assert [d["chosen"] for d in report["domains"]] == [False, True]
    bring(found, chosen)
    model = store.published_model()
    assert sorted(d["name"] for d in model.datasets()) == ["agent_contracts", "producer_appointments"]
    # A table none of whose columns the file describes comes whole, each field named from the source.
    contracts = model.dataset("agent_contracts")
    assert len(contracts["fields"]) == 5 and contracts["description"] == "Contracts with producers"
    marks = store.unreviewed("dataset", "agent_contracts")
    assert marks["dataset:agent_contracts"]["origin"] == "dictionary"
    assert {mark["origin"] for ref, mark in marks.items() if "/" in ref} == {"source"}
    assert store.published_version() == 1 and imports.recent()[0]["summary"]["domains"] == ["contracting"]


# ---------------------------------------------------------------- bringing it in

def test_publish_now_brings_the_file_in_with_every_definition_unreviewed():
    empty()
    out = bring(expected=dictionary.check(licensing())["token"])
    model = store.published_model()
    assert out["version"] == store.published_version() == 1 and not out["nothing"]
    assert model.get("domain", "producer_licensing")["label"] == "Producer Licensing"
    producers = model.dataset("producers")
    assert (producers["label"], producers["description"], producers["source"], producers["domain"]) == \
        ("Producers", "People and agencies that sell policies", "PRODUCERS", "producer_licensing")
    # Types and keys are the source's: the key column comes in though the file does not describe it.
    assert producers["primary_key"] == ["producer_userid_c"]
    assert [one["name"] for one in producers["fields"]] == ["producer_userid_c", "producer_name", "home_state"]
    name = model.field("producers", "producer_name")
    assert (name["label"], name["description"], name["datatype"]) == \
        ("Producer name", "Legal name of the producer", "String")
    assert name["ai_context"]["synonyms"] == ["agent name", "agency name"]
    assert model.field("producers", "home_state")["label"] == "Home state"  # no label in the file: from the name
    licenses = model.dataset("producer_licenses")
    assert [one["name"] for one in licenses["fields"]] == ["agent_agency_lic_id_c", "lic_juris_id_c", "license_number"]
    # Everything it published says it is unreviewed and where it came from.
    status = store.certification_status(model)
    assert len(status) == 9 and {s["state"] for s in status.values()} == {"unreviewed"}
    marks = store.unreviewed()
    assert {mark["import_id"] for mark in marks.values()} == {out["import"]["id"]}
    assert marks["dataset:producers/fields/producer_name"]["origin"] == "dictionary"
    assert marks["dataset:producers/fields/producer_userid_c"]["origin"] == "source"
    assert marks["dataset:producers"]["origin"] == marks["domain:producer_licensing"]["origin"] == "dictionary"
    # One change set, so its diff, its history and a revert work as for any other.
    change_set = store.get_change_set(out["change_set"])
    assert (change_set["status"], change_set["published_version"], change_set["waiver"]) == \
        ("published", 1, dictionary.QUICK_WAIVER)
    proposals = store.list_proposals(out["change_set"])
    assert [(p["kind"], p["element_id"], p["status"], p["channel"], p["decided_by"]) for p in proposals] == [
        ("domain", "producer_licensing", "accepted", "dictionary", "j.doe"),
        ("dataset", "producers", "accepted", "dictionary", "j.doe"),
        ("dataset", "producer_licenses", "accepted", "dictionary", "j.doe")]
    assert proposals[1]["summary"] == "Add dataset “Producers” over PRODUCERS with 3 fields"
    assert proposals[1]["evidence"] == ["licensing.csv: Sheet1, row 2"]
    record = imports.get(out["import"]["id"])
    assert (record["kind"], record["title"], record["created_by"], record["version"], record["change_set_id"]) == \
        ("dictionary", "licensing.csv", "j.doe", 1, out["change_set"])
    assert record["options"] == Options().told()
    assert record["summary"]["create"] == {"domain": 1, "dataset": 2, "field": 6}
    assert record["summary"]["matched"] == {"tables": 2, "of": 3, "columns": 4, "columns_of": 6}
    assert (record["summary"]["unreviewed"], record["summary"]["datasets"]) == (9, 2)


def test_everything_brings_every_table_and_names_the_rest_from_the_source():
    empty()
    out = bring(options=Options(scope="everything", rest_domain="Everything else"))
    model = store.published_model()
    assert {d["name"]: d["domain"] for d in model.datasets()} == {
        "producers": "producer_licensing", "producer_licenses": "producer_licensing",
        "agent_contracts": "everything_else", "producer_appointments": "everything_else",
        "producer_key": "everything_else", "producer_loa": "everything_else",
        "reged_loa_codes_licenses": "everything_else"}
    assert sum(len(d["fields"]) for d in model.datasets()) == 28
    assert model.get("domain", "everything_else")["label"] == "Everything else"
    assert len(model.dataset("producer_licenses")["fields"]) == 6
    loa = model.dataset("producer_loa")
    assert (loa["label"], loa["description"], loa["primary_key"]) == ("Producer Loa", "", ["loa_id"])
    marks = store.unreviewed()
    assert len(marks) == 2 + 7 + 28 and out["report"]["plan"]["unreviewed"] == len(marks)
    assert {mark["origin"] for ref, mark in marks.items() if ref.startswith("dataset:producer_loa")} == {"source"}
    assert marks["dataset:producer_licenses/fields/lic_juris_id_c"]["origin"] == "dictionary"
    assert marks["dataset:producer_licenses/fields/lic_status"]["origin"] == "source"


def test_review_first_leaves_proposals_for_people_and_marks_nothing():
    empty()
    review = Options(publish=False)
    out = bring(options=review, user="a.patel", role="business_owner")
    assert out["version"] is None and store.published_version() == 0 and store.unreviewed() == {}
    proposals = store.list_proposals(out["change_set"])
    assert [(p["kind"], p["status"], p["author"]) for p in proposals] == [
        ("domain", "pending", "a.patel"), ("dataset", "pending", "a.patel"), ("dataset", "pending", "a.patel")]
    # Importing again adds to the change set that is still open: nothing for the same file, the difference
    # for a newer one.
    again = bring(options=review, user="a.patel", role="business_owner")
    assert again["nothing"] and len(store.list_change_sets()) == 1
    newer = licensing([*ROWS, ["Producer Licensing", "PRODUCER_LICENSES", "", "LIC_STATUS", "Status", "", "", ""]])
    third = bring(newer, review, user="a.patel", role="business_owner")
    assert third["change_set"] == out["change_set"] and third["staged"] == 1 and len(store.list_change_sets()) == 1
    assert [one["name"] for one in store.get_model(out["change_set"]).dataset("producer_licenses")["fields"]] == \
        ["agent_agency_lic_id_c", "lic_juris_id_c", "license_number", "lic_status"]
    # People accept and publish it as they do any change set, and then it is reviewed.
    publish(out["change_set"])
    assert store.unreviewed() == {} and len(store.published_model().datasets()) == 2
    assert store.certification_status(store.published_model())["dataset:producers"]["state"] == "uncertified"


def test_publish_now_is_for_developers_and_reviewers_and_can_be_turned_off(monkeypatch):
    empty()
    with pytest.raises(store.PermissionDenied, match="Only a developer or a reviewer"):
        bring(user="a.patel", role="business_owner")
    monkeypatch.setattr(config, "QUICK_PUBLISH", False)
    assert dictionary.check(licensing())["quick_publish"] is False
    with pytest.raises(store.PermissionDenied, match="CATALOG_QUICK_PUBLISH"):
        bring()
    assert store.published_version() == 0 and store.list_change_sets() == [] and imports.recent() == []


def test_a_query_example_is_kept_as_evidence_and_a_question_as_an_example():
    empty()
    sql = "SELECT PRODUCER_USERID_C, COUNT(*) FROM PRODUCER_LICENSES GROUP BY PRODUCER_USERID_C"
    found = dictionary.read([Sheet("Columns", WIDE, ROWS), Sheet("Queries", ["Domain", "Question", "SQL", "Table"], [
        ["Producer Licensing", "How many licenses does each producer hold?", sql, ""],
        ["Producer Licensing", "Which producers are based in Ohio?", "", "PRODUCERS"],
        ["Producer Licensing", "Who holds a license in more than one state?", "", ""]])], title="licensing.xlsx")
    out = bring(found)
    model = store.published_model()
    (query,) = model.all("verified_query")
    assert (query["status"], query["question"], query["sql"], query["dialect"], query["domain"]) == \
        ("evidence", "How many licenses does each producer hold?", sql, "sqlite", "producer_licensing")
    assert query["verified_by"] is None and query["artifact"]
    assert store.unreviewed()[f"verified_query:{query['name']}"]["origin"] == "dictionary"
    assert model.dataset("producers")["ai_context"]["examples"] == ["Which producers are based in Ohio?"]
    assert model.get("domain", "producer_licensing")["ai_context"]["examples"] == \
        ["Who holds a license in more than one state?"]
    assert out["report"]["plan"]["queries"] == 1 and out["report"]["plan"]["create"]["verified_query"] == 1
    assert bring(found)["nothing"]


# ---------------------------------------------------------------- importing again

def test_importing_the_same_file_again_changes_nothing():
    empty()
    first = bring()
    report = dictionary.check(licensing())
    assert report["plan"]["nothing"] and report["plan"]["unchanged"] == 3 and report["plan"]["create"] == {}
    assert report["scopes"]["dictionary"]["datasets"] == report["scopes"]["dictionary"]["fields"] == 0
    second = bring()
    assert second["nothing"] and second["version"] is None and second["change_set"] is None
    assert store.published_version() == first["version"] and len(store.list_change_sets()) == 1


def test_importing_again_changes_what_is_unreviewed_and_leaves_what_people_reviewed_to_them():
    empty()
    bring()
    reviewed, unread = "dataset:producers/fields/producer_name", "dataset:producers/fields/home_state"
    store.mark_reviewed([reviewed], "a.patel")
    rows = [list(row) for row in ROWS]
    rows[0][5], rows[1][5] = "Name the producer is licensed under", "State of the producer's office"
    report = dictionary.check(licensing(rows))
    assert report["plan"]["update"] == {"field": 1} and report["plan"]["create"] == {}
    assert report["plan"]["held"] == {"count": 1, "items": [{
        "ref": reviewed, "label": "Producer name", "what": report["plan"]["held"]["items"][0]["what"]}]}
    assert "Name the producer is licensed under" in report["plan"]["held"]["items"][0]["what"]
    out = bring(licensing(rows))
    model = store.published_model()
    assert out["version"] == 2 and (out["staged"], out["held"]) == (1, 1)
    assert model.field("producers", "home_state")["description"] == "State of the producer's office"
    assert model.field("producers", "producer_name")["description"] == "Legal name of the producer"
    marks = store.unreviewed()
    assert reviewed not in marks and marks[unread]["import_id"] == out["import"]["id"]
    # The difference waits as a proposal in a change set of its own, for a person to accept or turn down.
    (held,) = store.list_proposals(out["held_change_set"])
    assert (held["status"], held["element_id"], held["refs"]) == ("pending", "producers", [reviewed])
    assert store.get_change_set(out["held_change_set"])["status"] == "open"
    assert imports.get(out["import"]["id"])["summary"]["held_change_set"] == out["held_change_set"]
    # Importing again proposes it once, not once more each time.
    again = bring(licensing(rows))
    assert again["nothing"] and again["held_change_set"] == out["held_change_set"] and again["version"] is None
    assert len(store.list_proposals(out["held_change_set"])) == 1 and len(store.list_change_sets()) == 3


def test_a_field_for_a_dataset_people_reviewed_waits_for_them():
    empty()
    bring()
    store.mark_reviewed(["dataset:producer_licenses"], "a.patel")
    newer = licensing([*ROWS, ["Producer Licensing", "PRODUCER_LICENSES", "", "LIC_STATUS", "Status", "", "", ""]])
    out = bring(newer)
    assert out["version"] is None and (out["staged"], out["held"]) == (0, 1)
    assert store.published_model().field("producer_licenses", "lic_status") is None
    (held,) = store.list_proposals(out["held_change_set"])
    assert held["refs"] == ["dataset:producer_licenses/fields/lic_status"] and held["status"] == "pending"


def test_a_catalog_people_built_is_left_as_they_wrote_it():
    # The seeded catalog has datasets over PRODUCERS and PRODUCER_LICENSES that people made and partly certified.
    before = store.published_model()
    report = dictionary.check(licensing())
    assert report["domains"][0]["new"] is False and report["plan"]["create"] == {} and report["plan"]["update"] == {}
    assert report["scopes"]["dictionary"]["datasets"] == 0 and report["plan"]["held"]["count"] > 0
    out = bring()
    assert out["version"] is None and out["staged"] == 0 and out["held"] > 0
    assert store.published_model().elements == before.elements and store.unreviewed() == {}
    held = store.list_proposals(out["held_change_set"])
    assert {p["status"] for p in held} == {"pending"} and {p["element_id"] for p in held} <= {"producers", "licenses"}


def test_what_a_person_removed_stays_out_until_it_is_asked_back():
    empty()
    bring()
    trimmed = store.create_change_set("Trim what we do not use", "r.kim")["id"]
    producers = store.published_model().dataset("producers")
    store.add_proposal(trimmed, "dataset", "producers", channel="ui", author="r.kim", after={
        **producers, "fields": [one for one in producers["fields"] if one["name"] != "home_state"]})
    store.add_proposal(trimmed, "dataset", "producer_licenses", after=None, channel="ui", author="r.kim")
    publish(trimmed)
    report = dictionary.check(licensing())
    assert report["plan"]["removed"] == {"count": 2, "items": [
        {"ref": "dataset:producers/fields/home_state", "label": "Producers › Home state"},
        {"ref": "dataset:producer_licenses", "label": "Producer Licenses"}]}
    assert report["plan"]["nothing"] and bring()["nothing"]
    assert store.published_model().dataset("producer_licenses") is None
    back = bring(options=Options(restore=True))
    model = store.published_model()
    assert back["report"]["plan"]["create"] == {"dataset": 1, "field": 4}
    assert model.dataset("producer_licenses") and model.field("producers", "home_state")
    marks = store.unreviewed()
    assert marks["dataset:producer_licenses"]["import_id"] == back["import"]["id"]
    assert marks["dataset:producers/fields/home_state"]["origin"] == "dictionary"


def test_text_a_model_wrote_stays_until_the_file_says_it():
    empty()
    bring()
    ref = "dataset:producer_licenses/fields/license_number"
    # A model describes the field the file left bare, as filling the gaps does.
    licenses = store.published_model().dataset("producer_licenses")
    described = {**licenses, "fields": [{**one, "description": "Number printed on the license"}
                                         if one["name"] == "license_number" else one for one in licenses["fields"]]}
    written = store.create_change_set("Describe", "j.doe")["id"]
    store.stage(written, [{"kind": "dataset", "id": "producer_licenses", "after": described}], channel="describe",
                author="model", accepted_by="j.doe")
    store.publish_change_set(written, "j.doe", marks={ref: {"origin": "ai", "written": ["description"]}})
    assert store.unreviewed()[ref]["origin"] == "ai"
    assert bring()["nothing"]  # the file says nothing of it: what the model wrote stays, and stays the model's
    assert store.unreviewed()[ref] == {**store.unreviewed()[ref], "origin": "ai", "written": ["description"]}
    rows = [list(row) for row in ROWS]
    rows[3][5] = "Number the state printed on the license"
    out = bring(licensing(rows))
    assert store.published_model().field("producer_licenses", "license_number")["description"] == rows[3][5]
    mark = store.unreviewed()[ref]
    assert (mark["origin"], mark["written"], mark["import_id"]) == ("dictionary", [], out["import"]["id"])


def test_what_was_checked_is_what_is_written():
    empty()
    token = dictionary.check(licensing())["token"]
    assert dictionary.check(licensing())["token"] == token
    bring(licensing(ROWS[:2]))  # someone brings part of it in meanwhile
    with pytest.raises(dictionary.Outdated, match="Nothing was written"):
        bring(expected=token)
    assert store.published_version() == 1 and len(imports.recent()) == 1
    out = bring(expected=dictionary.check(licensing())["token"])
    assert out["version"] == 2 and out["report"]["plan"]["create"] == {"dataset": 1, "field": 3}


# ---------------------------------------------------------------- keys the source declares

KEYED = """
CREATE TABLE REGIONS (REGION_ID INTEGER PRIMARY KEY, REGION_NAME TEXT);
CREATE TABLE CUSTOMERS (CUSTOMER_ID INTEGER PRIMARY KEY, CUSTOMER_NAME TEXT,
                        REGION_ID INTEGER REFERENCES REGIONS (REGION_ID), SEGMENT TEXT);
CREATE TABLE ORDERS (ORDER_ID INTEGER PRIMARY KEY, CUSTOMER_ID INTEGER REFERENCES CUSTOMERS (CUSTOMER_ID),
                     BILL_TO INTEGER REFERENCES CUSTOMERS (CUSTOMER_ID), ORDER_NOTE TEXT, PLACED_ON DATE);
CREATE TABLE SHIPMENTS (SHIPMENT_ID INTEGER PRIMARY KEY, ORDER_REF INTEGER, CARRIER TEXT, DEPOT TEXT);
CREATE TABLE DEPOTS (DEPOT_CODE TEXT, DEPOT_NAME TEXT);
"""
SALES = [Sheet("Columns", ["Domain", "Table", "Column", "Description"], [
    ["Sales", "ORDERS", "ORDER_NOTE", "What the customer asked for"],
    ["Sales", "CUSTOMERS", "CUSTOMER_NAME", "Name on the account"],
    ["Sales", "SHIPMENTS", "CARRIER", "Who carries it"],
    ["Sales", "DEPOTS", "DEPOT_NAME", "Name of the depot"]]),
    Sheet("Relationships", ["From table", "From column", "To table", "To column", "Label", "Description"], [
        ["SHIPMENTS", "ORDER_REF", "ORDERS", "ORDER_ID", "Shipment of an order", "Each shipment carries one order"],
        ["ORDERS", "CUSTOMER_ID", "CUSTOMERS", "CUSTOMER_ID", "Customer who placed the order", ""],
        ["SHIPMENTS", "DEPOT", "DEPOTS", "DEPOT_CODE", "", ""],
        ["SHIPMENTS", "CARRIER", "CARRIERS", "CODE", "", ""]])]


@pytest.fixture
def keyed(tmp_path):
    path = tmp_path / "sales.db"
    with sqlite3.connect(path) as c:
        c.executescript(KEYED)
    return SQLiteSource(path, "local", cache_dir=tmp_path)


def sales():
    return dictionary.read([Sheet(sheet.name, sheet.headers, [list(row) for row in sheet.rows]) for sheet in SALES],
                           title="sales.xlsx")


def test_declared_keys_and_the_files_relationships_join_what_comes_in(keyed):
    empty()
    out = bring(sales(), source=keyed)
    model = store.published_model()
    # The columns a join needs come in with the described ones: a key to a table that stays out does not.
    assert {d["name"]: [one["name"] for one in d["fields"]] for d in model.datasets()} == {
        "orders": ["order_id", "customer_id", "bill_to", "order_note"],
        "customers": ["customer_id", "customer_name"],
        "shipments": ["shipment_id", "order_ref", "carrier", "depot"],
        "depots": ["depot_code", "depot_name"]}
    joins = {one["name"]: one for one in model.all("relationship")}
    assert {name: (one["from"], one["to"], one["from_columns"], one["to_columns"], one["cardinality"])
            for name, one in joins.items()} == {
        "orders_customer_id_to_customers": ("orders", "customers", ["customer_id"], ["customer_id"], "many_to_one"),
        "orders_bill_to_to_customers": ("orders", "customers", ["bill_to"], ["customer_id"], "many_to_one"),
        "shipments_to_orders": ("shipments", "orders", ["order_ref"], ["order_id"], "many_to_one"),
        "shipments_to_depots": ("shipments", "depots", ["depot"], ["depot_code"], "many_to_many")}
    # What the file says of a relationship the source declares is written on that one.
    assert joins["orders_customer_id_to_customers"]["label"] == "Customer who placed the order"
    assert joins["orders_bill_to_to_customers"]["label"] == "Orders to Customers (Bill to)"
    assert (joins["shipments_to_orders"]["label"], joins["shipments_to_orders"]["description"]) == \
        ("Shipment of an order", "Each shipment carries one order")
    marks = store.unreviewed()
    assert marks["relationship:orders_bill_to_to_customers"]["origin"] == "source"
    assert marks["relationship:orders_customer_id_to_customers"]["origin"] == "dictionary"
    assert marks["dataset:orders/fields/customer_id"]["origin"] == "source"
    plan = out["report"]["plan"]
    assert plan["relationships"] == {"from_keys": 2, "from_file": 2, "unclear": 0, "without_field": 0,
                                     "datasets_without": 0}
    assert plan["create"] == {"domain": 1, "dataset": 4, "field": 12, "relationship": 4}
    assert [(issue["level"], issue["where"]) for issue in out["report"]["issues"]["items"]] == [
        ("warning", "Relationships, row 4"), ("warning", "Relationships, row 5")]
    assert "many-to-many until someone says otherwise" in out["report"]["issues"]["items"][0]["message"]
    assert out["report"]["issues"]["items"][1]["message"] == \
        "The relationship between SHIPMENTS and CARRIERS is left out: one of them has no dataset, or has several " \
        "in other domains."
    # A relationship someone removes is not made again by the next import.
    removed = store.create_change_set("Not a join we use", "r.kim")["id"]
    store.add_proposal(removed, "relationship", "orders_bill_to_to_customers", after=None, channel="ui", author="r.kim")
    publish(removed)
    assert bring(sales(), source=keyed)["nothing"]
    assert store.published_model().relationship("orders_bill_to_to_customers") is None


def test_a_key_joins_datasets_of_two_domains_when_it_is_clear_which(keyed):
    empty()
    out = bring(sales(), Options(scope="everything"), source=keyed)
    model = store.published_model()
    assert model.dataset("regions")["domain"] == "other_tables" and len(model.datasets()) == 5
    assert [one["name"] for one in model.dataset("customers")["fields"]] == \
        ["customer_id", "customer_name", "region_id", "segment"]
    # The relationship is of the domain of the dataset that holds the key.
    join = model.relationship("customers_to_regions")
    assert (join["domain"], join["from"], join["to"], join["cardinality"]) == \
        ("sales", "customers", "regions", "many_to_one")
    assert out["report"]["plan"]["relationships"]["from_keys"] == 3
    # A second dataset over REGIONS in another domain: which of the two a key means is no longer clear.
    regions = model.dataset("regions")
    again = store.create_change_set("Regions for finance", "r.kim")["id"]
    store.add_proposal(again, "domain", "finance", after={"name": "finance", "label": "Finance"}, channel="ui",
                       author="r.kim")
    store.add_proposal(again, "dataset", "finance_regions", channel="ui", author="r.kim",
                       after={**regions, "name": "finance_regions", "domain": "finance"})
    store.add_proposal(again, "dataset", "customers", after=None, channel="ui", author="r.kim")
    store.add_proposal(again, "relationship", "customers_to_regions", after=None, channel="ui", author="r.kim")
    for name in ("orders_customer_id_to_customers", "orders_bill_to_to_customers"):
        store.add_proposal(again, "relationship", name, after=None, channel="ui", author="r.kim")
    publish(again)
    report = dictionary.check(sales(), Options(scope="everything", restore=True), source=keyed)
    assert report["plan"]["create"] == {"dataset": 1, "field": 4, "relationship": 2}
    assert report["plan"]["relationships"]["unclear"] == 1
