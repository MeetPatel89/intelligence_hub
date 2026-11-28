"""End-to-end flows from the design doc, run against the seeded synthetic licensing data."""

from ihub_semantic import assistant, store
from ihub_semantic.extract import extract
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
    assert res["plan"]["filters"][0]["field"] == "holder_key"
    assert res["row_count"] == 3
    assert any("domain default" in n for n in res["notes"])


def test_seeded_expand_mistake_and_correction_loop():
    model = store.published_model()
    wrong = ask(Q_OH_AH, model)
    assert wrong["plan"]["relations"][0]["use"] == "expand"
    assert wrong["row_count"] == 5  # all Ohio licenses, three with empty product line

    rel_step = next(i for i, s in enumerate(wrong["steps"]) if s["kind"] == "relationship")
    corr = store.create_correction("m.chen", Q_OH_AH, wrong, rel_step, wrong["steps"][rel_step]["element"],
                                   "wrong_rows_included", "Licenses without AH appear", "Only licenses that have AH")
    out = assistant.chat([], {"kind": "correction", "id": corr["id"]}, None, REVIEWER, mode="fix")
    cs_id = out["change_set_id"]
    assert len(out["proposals"]) == 2

    draft, conflicts = store.draft_model(cs_id)
    assert not conflicts
    fixed = ask(Q_OH_AH, draft)
    assert fixed["plan"]["relations"][0]["use"] == "qualify"
    assert fixed["row_count"] == 2
    keys = sorted(r[0] for r in fixed["rows"])
    assert keys == ["L-100231", "L-100877"]

    changed = [r for r in impact(store.published_model(), draft) if r["changed"]]
    assert [r["id"] for r in changed] == [f"ex_{corr['id'].lower().replace('-', '_')}"]

    for p in out["proposals"]:
        store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    version = store.publish_change_set(cs_id, "r.kim")
    store.sync_corrections_on_publish(cs_id)
    assert version == 2
    assert store.get_correction(corr["id"])["status"] == "resolved"
    assert all(r["passed"] for r in run_examples(store.published_model()))
    memory = store.list_decisions("dataset:licenses/relationships/covers_product_line")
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
    assert rel["title"].startswith("New relationship: Producers → Licenses")
    assert "reverse relationship" in rel["detail"] and "r.status = 'A'" in rel["detail"]
    assert rel["options"][0]["label"].startswith("Create as Expand")  # LEFT JOIN, one-to-many


def test_yaml_round_trip_creates_atomic_proposal():
    model = store.published_model()
    text = to_yaml("vocabulary", model.get("vocabulary", "license_status"))
    text = text.replace("- id: inactive", "- id: suspended\n  label: Suspended\n  literals:\n  - S\n- id: inactive")
    docs = parse_documents(text)
    cs = store.create_change_set("YAML", "j.doe")
    p = store.add_proposal(cs["id"], docs[0]["kind"], docs[0]["id"], after=docs[0]["body"], channel="yaml")
    assert p["descriptions"] == ['Value set "License status": add value "Suspended" (S)']
    draft, _ = store.draft_model(cs["id"])
    assert not [i for i in validate(draft) if "no mapping" in i["message"] and "status" in i["element"]]


def test_yaml_unknown_key_rejected():
    try:
        parse_documents("apiVersion: catalog/v1\nkind: Vocabulary\nid: x\nlabel: X\nvalus: []\n")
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
