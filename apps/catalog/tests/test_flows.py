"""End-to-end flows from the design doc, run against the seeded synthetic licensing data."""

from ihub_semantic import assistant, store
from ihub_semantic.extract import apply_option, extract
from ihub_semantic.runtime import ask, impact, run_examples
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


def test_a_join_keyed_by_two_tables_offers_a_looked_up_field_and_one_relationship():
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
    changed, added = option["proposals"]
    field = changed["after"]["fields"][-1]
    assert (changed["kind"], changed["element_id"]) == ("dataset", loa) and field["label"] == "Licenses › License state"
    assert field["value_mapping"] == "us_states" and field["expression"]["dialects"] == [{
        "dialect": "ANSI_SQL", "expression": '(SELECT x."LIC_JURIS_ID_C" FROM PRODUCER_LICENSES AS x '
                                             'WHERE x."AGENT_AGENCY_LIC_ID_C" = t."AGENT_AGENCY_LIC_ID_C")'}]
    relationship = added["after"]
    assert {relationship["from"], relationship["to"]} == {loa, codes}
    assert sorted(relationship["from_columns"] + relationship["to_columns"]) == sorted(
        ["prompt_bus_code", field["name"], "reged_loa_codes", "state"])
    # The assistant reads the same finding and stages its option: a changed dataset and one relationship.
    ctx = assistant.Ctx(cs, {"name": "j.doe", "role": "developer"})
    ctx.domain = "producer_licensing"
    read = assistant.run_tool("parse_reference_query", {"sql": LOA_JOIN, "dialect": "tsql", "title": finding["title"]}, ctx)
    staged = assistant.run_tool("apply_extraction_option", {
        "finding_id": read["findings"][0]["id"], "title": finding["title"], "option_index": 0}, ctx)
    assert len(staged["proposals"]) == 2
    draft = store.get_model(cs)
    assert not [i for i in validate(draft) if i["level"] == "error"]
    # Read again, the join matches what is now in the draft.
    again = extract(LOA_JOIN, draft, "tsql", "Product lines of each LOA", domain="producer_licensing")
    matched = next(f for f in again["findings"] if "takes its key from" in f["title"])
    assert matched["detail"].startswith("Matches published") and not matched["options"]
    # Without a declared key on either side the join stays reviewed SQL, and the finding names the key to declare.
    unkeyed = draft.copy()
    unkeyed.put("dataset", "licenses", {**draft.dataset("licenses"), "primary_key": []})
    refused = next(f for f in extract(LOA_JOIN, unkeyed, "tsql", "", domain="producer_licensing")["findings"]
                   if "depends on 3 tables" in f["title"])
    assert "To model it, declare a key: License ID of Licenses, or" in refused["detail"] and not refused["options"]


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
