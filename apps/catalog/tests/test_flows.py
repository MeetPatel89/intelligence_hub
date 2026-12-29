"""End-to-end flows from the design doc, run against the seeded synthetic licensing data."""

from ihub_semantic import assistant, extract as extraction, store
from ihub_semantic.db import QueryRejected
from ihub_semantic.extract import apply_option, extract, tables_named
from ihub_semantic.models import normalize
from ihub_semantic.runtime import ask, execute_query, impact, run_examples
from ihub_semantic.semantic_query import RowsQuery
from ihub_semantic.sources import active_source
from ihub_semantic.validation import validate
from ihub_semantic.yaml_io import parse_documents, to_yaml

Q_OH_AH = "Get licenses for producer A9906586 in Ohio with accident and health"
REVIEWER = {"name": "r.kim", "role": "reviewer"}


def test_seeded_model_is_valid_and_examples_pass():
    model = store.published_model()
    errors = [i for i in validate(model) if i["level"] == "error"]
    assert errors == []
    warnings = [i["message"] for i in validate(model) if i["level"] == "warning"]
    assert any("S (" in w for w in warnings), "unmapped status S should be reported"
    assert all(r["passed"] for r in run_examples(model))


def test_bare_identifier_uses_domain_default():
    res = ask("Fetch me licenses for A2345678", store.published_model())
    assert res["query"]["filters"][0]["field"] == "holder_key"
    assert res["row_count"] == 3
    assert any("domain default" in n for n in res["notes"])


def test_related_value_keeps_matching_rows_and_correction_loop_records_it():
    model = store.published_model()
    right = ask(Q_OH_AH, model)
    assert right["query"]["related"][0] == {"relationship": "covers_product_line", "exists": True, "where": [
        {"field": "product_line", "op": "in", "values": ["AH"],
         "resolved_from": '"accident and health" → Accident & Health (AH)'}]}
    assert sorted(r[0] for r in right["rows"]) == ["L-100231", "L-100877"]

    # Showing the related rows instead keeps Ohio licenses without AH: the mistake a reader reports.
    wrong = ask(Q_OH_AH, model, overrides=[{"element": "relationship:covers_product_line", "use": "expand"}])
    assert wrong["row_count"] == 5 and wrong["query"]["include"][0]["relationship"] == "covers_product_line"
    rel_step = next(i for i, s in enumerate(wrong["steps"]) if s["kind"] == "relationship")
    corr = store.create_correction("m.chen", Q_OH_AH, wrong, rel_step, wrong["steps"][rel_step]["element"],
                                   "wrong_rows_included", "Licenses without AH appear", "Only licenses that have AH")
    out = assistant.chat([], {"kind": "correction", "id": corr["id"]}, None, REVIEWER, mode="fix")
    cs_id = out["change_set_id"]
    assert sorted(p["kind"] for p in out["proposals"]) == ["domain", "test"]

    draft, conflicts = store.draft_model(cs_id)
    assert not conflicts
    assert "covers product line" in draft.get("domain", "producer_licensing")["ai_context"]["instructions"]
    test = draft.get("test", f"ex_{corr['id'].lower().replace('-', '_')}")
    assert test["expects"]["row_count"] == 2
    assert test["expects"]["operations"][-1]["related"]["relationship"] == "covers_product_line"

    # The model already answers correctly, so the new test passes before and after: it guards the answer.
    report = impact(store.published_model(), draft)
    assert [r["id"] for r in report if r["new"]] == [test["name"]] and not any(r["changed"] and not r["new"]
                                                                              for r in report)
    assert next(r for r in report if r["new"])["after"]["passed"]

    for p in out["proposals"]:
        store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    version = store.publish_change_set(cs_id, "r.kim")
    store.sync_corrections_on_publish(cs_id)
    assert version == 2
    assert store.get_correction(corr["id"])["status"] == "resolved"
    assert all(r["passed"] for r in run_examples(store.published_model()))
    memory = store.list_decisions("domain:producer_licensing")
    assert any(d["type"] == "published" for d in memory)


def test_extraction_finds_conflict_with_published_relationship_and_holder_type():
    sql = """
    SELECT l.AGENT_AGENCY_LIC_ID_C, l.LIC_JURIS_ID_C
    FROM PRODUCER_LICENSES l
    JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
    LEFT JOIN RegEd_LOA_Codes_Licenses m
      ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C
    WHERE l.PRODUCER_USERID_C = 'A9906586' AND l.LIC_JURIS_ID_C = 'OH'
      AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY d
          WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001')
          THEN 'Agent' ELSE 'Agency' END
      AND m.ProductLine IN ('AH')
    """
    res = extract(sql, store.published_model(), "tsql", "licenses for A9906586 in OH with AH")
    assert not res["errors"]
    titles = [f["title"] for f in res["findings"]]
    assert any("not published yet" in t for t in titles)  # PRODUCER_LOA, RegEd table
    assert any("depends on 3 tables" in t for t in titles)
    assert any(f["kind"] == "warning" and "LEFT JOIN" in f["title"] for f in res["findings"])
    calc = next(f for f in res["findings"] if f["kind"] == "calculated")
    assert calc["severity"] == "conflict" and "Holder producer type" in calc["conflict"]
    assert {"literal": "A9906586", "field": "licenses.holder_key"} in res["parameters"]
    assert all(f["spans"] for f in res["findings"] if f["kind"] in ("filter", "calculated"))


LOA_JOIN = """SELECT loa.PROMPT_BUS_CODE, m.ProductLine
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C"""


def test_a_join_keyed_by_two_tables_offers_a_lookup_field_and_one_relationship():
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    for table in ("PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"):
        found = extract(f'SELECT * FROM "{table}"', store.get_model(cs))
        apply_option(cs, next(f for f in found["findings"] if f["options"])["options"][0], ["Onboarding"], "j.doe")
    model = store.get_model(cs)
    loa, codes = (next(d["name"] for d in model.datasets() if d["source"] == table and not d.get("filter") and len(d["fields"]) > 2)
                  for table in ("PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"))
    res = extract(LOA_JOIN, model, "tsql", "Product lines of each LOA", domain="producer_licensing")
    finding = next(f for f in res["findings"] if "takes its key from" in f["title"])
    assert finding["title"] == f"Join of {model.dataset(codes)['label']} takes its key from {model.dataset(loa)['label']} and Licenses"
    assert "Licenses is matched on its key (License ID)" in finding["evidence"][0]
    assert not any("depends on 3 tables" in f["title"] for f in res["findings"])
    option = finding["options"][0]
    assert option["needs_confirmation_by"] == "reviewer" and "Read Licenses › License state" in option["label"]
    # In the order they depend on each other: the step to the license, the lookup that follows it, the join.
    step, changed, added = option["proposals"]
    assert (step["kind"], step["base"]) == ("relationship", None)
    assert (step["after"]["from"], step["after"]["to"], step["after"]["cardinality"]) == (loa, "licenses", "many_to_one")
    field = changed["after"]["fields"][-1]
    assert (changed["kind"], changed["element_id"]) == ("dataset", loa) and field["label"] == "Licenses › License state"
    assert field["value_mapping"] == "us_states" and "expression" not in field
    assert field["lookup"] == {"via": [step["element_id"]], "field": "state"}
    relationship = added["after"]
    assert {relationship["from"], relationship["to"]} == {loa, codes}
    assert sorted(relationship["from_columns"] + relationship["to_columns"]) == sorted(
        ["prompt_bus_code", field["name"], "reged_loa_codes", "state"])
    # The assistant reads the same finding and stages its option: the step, a changed dataset and the relationship.
    ctx = assistant.Ctx(cs, {"name": "j.doe", "role": "developer"})
    ctx.domain = "producer_licensing"
    read = assistant.run_tool("parse_reference_query", {"sql": LOA_JOIN, "dialect": "tsql", "title": finding["title"]}, ctx)
    staged = assistant.run_tool("apply_extraction_option", {
        "finding_id": read["findings"][0]["id"], "option_index": 0}, ctx)
    assert len(staged["proposals"]) == 3
    draft = store.get_model(cs)
    assert not [i for i in validate(draft) if i["level"] == "error"]
    # Read again, the join matches what is now in the draft.
    again = extract(LOA_JOIN, draft, "tsql", "Product lines of each LOA", domain="producer_licensing")
    matched = next(f for f in again["findings"] if "takes its key from" in f["title"])
    assert matched["detail"].startswith("Matches published") and not matched["options"]
    # Without a declared key on either side, and no relationship that says a LOA has one license, the join stays
    # reviewed SQL, and the finding names the key to declare.
    unkeyed = model.copy()
    unkeyed.put("dataset", "licenses", {**model.dataset("licenses"), "primary_key": []})
    refused = next(f for f in extract(LOA_JOIN, unkeyed, "tsql", "", domain="producer_licensing")["findings"]
                   if "depends on 3 tables" in f["title"])
    assert "To model it, declare a key: License ID of Licenses, or" in refused["detail"] and not refused["options"]


CHAIN_JOIN = """SELECT c.PROMPT_BUS_CODE, a.LICENSE_NUMBER, d.ProductLine
FROM dbo.PRODUCER_LICENSES a
JOIN {fourth} b ON a.PRODUCER_USERID_C = b.PRODUCER_USERID_C
JOIN PRODUCER_LOA c ON a.AGENT_AGENCY_LIC_ID_C = c.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses d ON c.PROMPT_BUS_CODE = d.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = d.[State]
 AND d.Producer_Type = CASE {cases} END"""
# Producers has one row per producer; Producer Key, in this data, can have two.
BY_PRODUCER = CHAIN_JOIN.format(fourth="PRODUCERS", cases="WHEN b.HOME_STATE = 'PA' THEN 'Agent' WHEN b.HOME_STATE = 'OH' THEN 'Agency'")
BY_PRODUCER_KEY = CHAIN_JOIN.format(
    fourth="PRODUCER_KEY", cases="WHEN b.PRODUCER_IND_ID = '1001' THEN 'Agent' WHEN b.PRODUCER_IND_ID = '1002' THEN 'Agency'")


def published_tables(cs, *tables):
    """Draft datasets for source tables, as the first findings of a query offer them. Returns their names."""
    for table in tables:
        found = extract(f'SELECT * FROM "{table}"', store.get_model(cs))
        apply_option(cs, next(f for f in found["findings"] if f["options"])["options"][0], ["Onboarding"], "j.doe")
    model = store.get_model(cs)
    return [next(d["name"] for d in model.datasets() if d["source"] == table and not d.get("filter") and len(d["fields"]) > 1)
            for table in tables]


def test_a_join_keyed_through_a_chain_and_by_a_calculated_value_is_one_relationship():
    """The codebook is matched on the LOA's code, its license's state, and a type calculated from the license's
    producer: three tables, one of them two steps from the LOA."""
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    loa, codes = published_tables(cs, "PRODUCER_LOA", "RegEd_LOA_Codes_Licenses")
    model = store.get_model(cs)
    res = extract(BY_PRODUCER, model, "tsql", "Product lines of each LOA", domain="producer_licensing")
    finding = next(f for f in res["findings"] if "takes its key from" in f["title"])
    assert finding["title"] == (f"Join of {model.dataset(codes)['label']} takes its key from "
                                f"{model.dataset(loa)['label']}, Licenses and Producers")
    # The CASE is the calculated field of the join, not a value mapping or a calculation to add on its own, and
    # the query is not flagged as needing reviewed SQL.
    assert not any("depends on" in f["title"] or "CASE maps" in f["title"] or f["kind"] == "calculated" for f in res["findings"])
    assert next(f for f in res["findings"] if f["kind"] == "save")["severity"] == "info"
    assert finding["evidence"][:4] == [
        "Producers gains the calculated field “Producer type”: "
        "CASE WHEN HOME_STATE = 'PA' THEN 'Agent' WHEN HOME_STATE = 'OH' THEN 'Agency' END",
        "Licenses is matched on its key (License ID), so each Producer Loa row has one Licenses row: "
        "relationship “Producer Loa to Licenses” is added as many to one.",
        "“License held by producer” gives each Licenses row one Producers row.",
        "Each Producer Loa row therefore reads one value of Licenses › License state and Producers › Producer type."]
    option = finding["options"][0]
    # Staged in the order they depend on each other.
    calculated, step, home, join = option["proposals"]
    assert (calculated["kind"], calculated["element_id"]) == ("dataset", "producers")
    kind = calculated["after"]["fields"][-1]
    assert kind["name"] == "producer_type" and kind["label"] == "Producer type" and kind["expression"]["sql"] == (
        "CASE WHEN HOME_STATE = 'PA' THEN 'Agent' WHEN HOME_STATE = 'OH' THEN 'Agency' END")
    assert (step["kind"], step["after"]["from"], step["after"]["to"], step["after"]["cardinality"]) == (
        "relationship", loa, "licenses", "many_to_one")
    state, looked_up_type = home["after"]["fields"][-2:]
    assert (home["kind"], home["element_id"]) == ("dataset", loa)
    assert state["lookup"] == {"via": [step["element_id"]], "field": "state"}
    assert looked_up_type["lookup"] == {"via": [step["element_id"], "licenses_held_by"], "field": "producer_type"}
    assert looked_up_type["label"] == "Producers › Producer type"
    relationship = join["after"]
    assert (relationship["from"], relationship["to"]) == (loa, codes)
    # The conditions in the order the SQL lists them: the code, the state, the type.
    assert relationship["from_columns"] == ["prompt_bus_code", state["name"], looked_up_type["name"]]
    assert relationship["to_columns"] == ["reged_loa_codes", "state", "producer_type"]

    # The assistant stages that option, and the typed query then returns the rows of the SQL.
    ctx = assistant.Ctx(cs, {"name": "j.doe", "role": "developer"})
    ctx.domain = "producer_licensing"
    read = assistant.run_tool("parse_reference_query", {"sql": BY_PRODUCER, "dialect": "tsql", "title": finding["title"]}, ctx)
    staged = assistant.run_tool("apply_extraction_option", {
        "finding_id": read["findings"][0]["id"], "option_index": 0}, ctx)
    assert len(staged["proposals"]) == 4  # the calculated field, the step, the lookups, the relationship
    draft = store.get_model(cs)
    assert not [i for i in validate(draft) if i["level"] == "error"]
    typed = execute_query(RowsQuery(dataset=loa, columns=["prompt_bus_code"], limit=50_000, include=[
        {"relationship": step["element_id"], "columns": ["license_number"], "keep_unmatched": False},
        {"relationship": join["element_id"], "columns": ["productline"], "keep_unmatched": False}]), draft)
    written = active_source().query(BY_PRODUCER, max_rows=50_000, dialect="tsql")["rows"]
    assert written and sorted(map(tuple, typed["rows"])) == sorted(map(tuple, written))
    # Read again, the join matches what the draft now holds, and offers nothing.
    again = extract(BY_PRODUCER, draft, "tsql", "Product lines of each LOA", domain="producer_licensing")
    matched = next(f for f in again["findings"] if "takes its key from" in f["title"])
    assert matched["detail"].startswith("Matches published") and not matched["options"]


def test_a_chain_through_a_dataset_with_several_rows_per_key_stays_reviewed_sql_and_says_what_to_declare():
    cs = store.create_change_set("Model LOAs", "j.doe")["id"]
    loa, codes, key = published_tables(cs, "PRODUCER_LOA", "RegEd_LOA_Codes_Licenses", "PRODUCER_KEY")
    model = store.get_model(cs)
    res = extract(BY_PRODUCER_KEY, model, "tsql", "", domain="producer_licensing")
    assert not any("takes its key from" in f["title"] for f in res["findings"])
    refused = next(f for f in res["findings"] if "depends on 4 tables" in f["title"])
    assert not refused["options"] and "save this query as a verified query" in refused["detail"]
    # Nothing says a license has one Producer Key row: that key, or the relationship, is what to confirm.
    assert "To model it, declare a key: Producer userid of Producer Key, or " in refused["detail"]
    assert next(f for f in res["findings"] if f["kind"] == "save")["severity"] == "warning"
    # Declared, the key is read against the data before a relationship rests on it: this data has two key rows
    # for a producer, so the join still stays in SQL, and the finding says what does not hold.
    keyed = model.copy()
    keyed.put("dataset", key, {**model.dataset(key), "primary_key": ["producer_userid_c"]})
    declared = extract(BY_PRODUCER_KEY, keyed, "tsql", "", domain="producer_licensing")["findings"]
    assert not any("takes its key from" in f["title"] for f in declared)
    assert ("A lookup reads one row, and the data does not bear out a declared key: Producer userid is declared a "
            "key of Producer Key, but up to 2 of its rows match one Licenses row in the rows read. Correct the key "
            "or the rows first. ") in next(f for f in declared if "depends on 4 tables" in f["title"])["detail"]
    # A relationship that already says a license has one key row is taken at its word: its own check tests it.
    keyed.put("relationship", "licenses_to_producer_key", normalize("relationship", {
        "name": "licenses_to_producer_key", "domain": "producer_licensing", "label": "Licenses to Producer Key",
        "from": "licenses", "to": key, "from_columns": ["holder_key"], "to_columns": ["producer_userid_c"],
        "cardinality": "many_to_one"}))
    offered = next(f for f in extract(BY_PRODUCER_KEY, keyed, "tsql", "", domain="producer_licensing")["findings"]
                   if "takes its key from" in f["title"])
    kinds = [(p["kind"], p["element_id"]) for p in offered["options"][0]["proposals"]]
    assert [k for k, _ in kinds] == ["dataset", "relationship", "dataset", "relationship"]
    assert kinds[0] == ("dataset", key) and kinds[2] == ("dataset", loa)
    # A producer the query may not find: SQL computes the CASE even then, which a lookup would not.
    optional = extract(BY_PRODUCER.replace("JOIN PRODUCERS", "LEFT JOIN PRODUCERS"), model, "tsql", "", domain="producer_licensing")
    kept = next(f for f in optional["findings"] if "depends on" in f["title"])
    assert not kept["options"] and ("calculated from Producers, which the query joins with LEFT JOIN: SQL computes it "
                                    "even for a row with no match there. Recommended: save this query") in kept["detail"]


def test_a_join_on_a_value_calculated_from_one_table_is_an_ordinary_relationship_on_a_calculated_field():
    sql = ("SELECT l.LICENSE_NUMBER, p.PRODUCER_NAME FROM PRODUCER_LICENSES l JOIN PRODUCERS p "
           "ON p.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND p.HOME_STATE = UPPER(l.LIC_JURIS_ID_C)")
    model = store.published_model()
    res = extract(sql, model, "tsql", "", domain="producer_licensing")
    finding = next(f for f in res["findings"] if f["kind"] == "relationship")
    assert finding["severity"] == "conflict" and "this query also requires home_state = home_state" in finding["conflict"]
    added, changed = finding["options"][0]["proposals"]
    field = added["after"]["fields"][-1]
    assert (added["kind"], added["element_id"]) == ("dataset", "licenses")
    assert (field["name"], field["label"], field["expression"]["sql"]) == ("home_state", "Home state", "UPPER(LIC_JURIS_ID_C)")
    assert field["description"] == "Home state, calculated from License state to match Producers › Home state."
    assert (changed["kind"], changed["element_id"]) == ("relationship", "licenses_held_by")
    assert sorted(zip(changed["after"]["from_columns"], changed["after"]["to_columns"])) == [
        ("holder_key", "holder_key"), ("home_state", "home_state")]


def test_tables_named_reads_a_query_without_the_source_and_leaves_out_its_ctes():
    assert tables_named(LOA_JOIN, "tsql") == ["PRODUCER_LICENSES", "PRODUCER_LOA", "RegEd_LOA_Codes_Licenses"]
    assert tables_named("SELECT * FROM dbo.PRODUCER_LICENSES a JOIN [PRODUCERS] p ON 1 = 1 JOIN dbo.PRODUCER_LICENSES b ON 1 = 1",
                        "tsql") == ["PRODUCER_LICENSES", "PRODUCERS"]
    assert tables_named("WITH x AS (SELECT * FROM T1) SELECT * FROM x JOIN t2 ON 1 = 1 JOIN T1 ON 1 = 1", "sqlite") == ["T1", "t2"]
    assert tables_named("help me with this", "tsql") == [] and tables_named("SELECT 1; SELECT 2", "tsql") == []


def test_a_finding_keeps_its_id_when_only_what_was_measured_changes(monkeypatch):
    sql = """SELECT l.AGENT_AGENCY_LIC_ID_C FROM PRODUCER_LICENSES l
             JOIN PRODUCERS p ON p.PRODUCER_USERID_C = l.PRODUCER_USERID_C"""
    measured = {f["title"]: f for f in extract(sql, store.published_model())["findings"]}

    def timed_out(*args, **kwargs):
        raise QueryRejected("The source did not answer in time")

    monkeypatch.setattr(extraction, "dataset_match_stats", timed_out)
    unmeasured = {f["title"]: f for f in extract(sql, store.published_model())["findings"]}
    assert "Could not profile the join" in unmeasured and "Could not profile the join" not in measured
    relationship = next(t for t, f in measured.items() if f["kind"] == "relationship")
    assert measured[relationship]["evidence"] and not unmeasured[relationship]["evidence"]

    def digest(finding):
        return finding["id"].partition("-")[2]

    # The warning takes a place in the list, so later findings are numbered one higher; what they are is the same.
    assert measured[relationship]["id"] != unmeasured[relationship]["id"]
    assert all(digest(f) == digest(unmeasured[title]) for title, f in measured.items())
    # What a finding would write is part of its ID: the same query asked for another purpose is another finding.
    other = {f["title"]: f for f in extract(sql, store.published_model(), question="Another purpose")["findings"]}
    assert all(digest(f) != digest(other[title]) for title, f in unmeasured.items() if title in other)


def test_a_query_read_again_does_not_measure_its_joins_again(monkeypatch):
    from ihub_semantic import technical
    measure, asked = technical._match_stats, []
    monkeypatch.setattr(technical, "_match_stats", lambda *args: asked.append(args) or measure(*args))
    sql = """SELECT l.AGENT_AGENCY_LIC_ID_C FROM PRODUCER_LICENSES l
             JOIN PRODUCERS p ON p.PRODUCER_USERID_C = l.PRODUCER_USERID_C"""

    def told(findings):
        return [e for f in findings for e in f["evidence"] if isinstance(e, str) and "and not again for this reading" in e]

    first = extract(sql, store.published_model())["findings"]
    measured = len(asked)
    assert measured and not told(first)
    # The same joins of the same datasets: the source's answer is taken, the evidence says since when, and each
    # finding is the one it was.
    again = extract(sql, store.published_model())["findings"]
    assert len(asked) == measured and told(again) and [f["id"] for f in again] == [f["id"] for f in first]
    # Measuring on request asks the source, and the reading after it takes that answer.
    technical.match_stats(*asked[0])
    assert len(asked) == measured + 1
    assert told(extract(sql, store.published_model())["findings"]) and len(asked) == measured + 1
    # With no time to keep an answer for, every reading measures.
    monkeypatch.setattr(technical.config, "MEASURE_MAX_AGE_S", 0)
    assert not told(extract(sql, store.published_model())["findings"]) and len(asked) == 2 * measured + 1


def test_extraction_recognises_published_relationship_and_new_one():
    sql = """SELECT l.AGENT_AGENCY_LIC_ID_C FROM PRODUCER_LICENSES l
             JOIN PRODUCERS p ON p.PRODUCER_USERID_C = l.PRODUCER_USERID_C"""
    res = extract(sql, store.published_model())
    rel = next(f for f in res["findings"] if f["kind"] == "relationship")
    assert "Matches published" in rel["detail"]

    sql = """SELECT p.PRODUCER_NAME FROM PRODUCERS p
             LEFT JOIN PRODUCER_LICENSES l ON l.PRODUCER_USERID_C = p.PRODUCER_USERID_C AND l.LIC_STATUS = 'A'"""
    res = extract(sql, store.published_model())
    rel = next(f for f in res["findings"] if f["kind"] == "relationship")
    # A condition on one table cannot be part of an equi-join relationship: it stays reviewed SQL.
    assert rel["title"] == "Producers → Licenses on holder_key = holder_key"
    assert "LIC_STATUS = 'A'" in rel["detail"] and "verified query" in rel["detail"] and not rel["options"]

    sql = """SELECT p.PRODUCER_NAME, a.STATE FROM PRODUCERS p
             LEFT JOIN PRODUCER_APPOINTMENTS a ON a.PRODUCER_USERID_C = p.PRODUCER_USERID_C"""
    model = store.published_model()
    res = extract(sql, model)
    publish = next(f for f in res["findings"] if f["options"] and f["kind"] == "dataset")
    cs = store.create_change_set("Appointments", "j.doe")
    prop = publish["options"][0]["proposals"][0]
    store.add_proposal(cs["id"], prop["kind"], prop["element_id"], after=prop["after"])
    res = extract(sql, store.get_model(cs["id"]))
    rel = next(f for f in res["findings"] if f["kind"] == "relationship")
    assert rel["title"].startswith("New relationship: Producers → Producer Appointments")
    created = rel["options"][0]["proposals"][0]["after"]
    # One producer has many appointments, so Ossie's many side (`from`) is the appointments dataset.
    assert (created["from"], created["to"], created["cardinality"]) == ("producer_appointments", "producers",
                                                                         "many_to_one")
    assert created["join_type"] == "left_outer" and rel["options"][0]["label"].endswith("suggested")


def test_yaml_round_trip_creates_atomic_proposal():
    model = store.published_model()
    text = to_yaml("value_mapping", model.get("value_mapping", "license_status"))
    assert text.startswith("apiVersion: catalog/v2\nkind: ValueMapping\nname: license_status\n")
    text = text.replace("- value: I\n", "- value: S\n  label: Suspended\n- value: I\n")
    docs = parse_documents(text)
    cs = store.create_change_set("YAML", "j.doe")
    p = store.add_proposal(cs["id"], docs[0]["kind"], docs[0]["id"], after=docs[0]["body"], channel="yaml")
    assert p["descriptions"] == ['Value mapping "License status": add value "Suspended" (S)']
    draft, _ = store.draft_model(cs["id"])
    assert not [i for i in validate(draft) if "no mapping" in i["message"] and "status" in i["element"]]


def test_yaml_unknown_key_rejected():
    for text in ("apiVersion: catalog/v2\nkind: ValueMapping\nname: x\ndomain: d\nlabel: X\nvalus: []\n",
                 "apiVersion: catalog/v1\nkind: Vocabulary\nid: x\nlabel: X\nvalus: []\n"):
        try:
            parse_documents(text)
        except Exception as e:  # noqa: BLE001
            assert "valus" in str(e)
        else:
            raise AssertionError("unknown key should be rejected")


def test_assistant_interview_on_new_dataset_routes_business_questions():
    cs = store.create_change_set("Onboard appointments", "j.doe")
    res = extract('SELECT * FROM "PRODUCER_APPOINTMENTS"', store.published_model())
    opt = next(f for f in res["findings"] if f["options"])["options"][0]["proposals"][0]
    store.add_proposal(cs["id"], "dataset", opt["element_id"], after=opt["after"])
    out = assistant.chat([{"role": "user", "content": "interview"}],
                         {"kind": "dataset", "id": opt["element_id"]}, cs["id"], {"name": "j.doe", "role": "developer"})
    assert "Row meaning" in out["reply"]
    assert any(q["ask_role"] == "business_owner" for q in out["questions"])
    assert any("relationship" in p["summary"].lower() or "Relationship" in p["summary"] for p in out["proposals"])
