"""Flows added to close the gaps against the design doc: per-element certification with Stale/Failing,
three-way conflicts, answers that become proposals, SQL files, renames, the fuller workbench, the compare
view, domains, and the smaller memory/review features."""

import io
import zipfile

from fastapi.testclient import TestClient

from ihub_semantic import refs, rename, store
from ihub_semantic.extract import apply_option, extract
from catalog_api.app import app
from ihub_semantic.runtime import ask, run_examples
from ihub_semantic.validation import validate
from ihub_semantic.yaml_io import export_zip, parse_documents, read_upload, to_yaml

Q_OH_AH = "Get licenses for producer A9906586 in Ohio with accident and health"
COVERS = "relationship:covers_product_line"
DEV = {"X-User": "j.doe", "X-Role": "developer"}
OWNER = {"X-User": "a.patel", "X-Role": "business_owner"}
REVIEWER = {"X-User": "r.kim", "X-Role": "reviewer"}

V1 = """
SELECT l.AGENT_AGENCY_LIC_ID_C, l.LICENSE_NUMBER
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY d
       WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001') THEN 'Agent' ELSE 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586' AND l.LIC_JURIS_ID_C = 'OH' AND m.ProductLine IN ('AH')
"""
V3 = """
SELECT l.AGENT_AGENCY_LIC_ID_C, l.LICENSE_NUMBER
FROM PRODUCER_LICENSES l
JOIN PRODUCER_KEY d ON d.PRODUCER_USERID_C = l.PRODUCER_USERID_C
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.State = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE d.PRODUCER_IND_ID WHEN '1001' THEN 'Agent' ELSE 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586' AND l.LIC_JURIS_ID_C = 'OH' AND m.ProductLine IN ('AH')
"""


def publish(cs_id: str) -> int:
    for p in store.list_proposals(cs_id):
        if p["status"] == "pending":
            store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    return store.publish_change_set(cs_id, "r.kim")


def edit(kind: str, eid: str, mutate, title: str = "Edit") -> str:
    cs = store.create_change_set(title, "j.doe")
    body = store.published_model().get(kind, eid)
    after = mutate({**body})
    store.add_proposal(cs["id"], kind, eid, after=after, author="j.doe")
    return cs["id"]


# ---------------------------------------------------------------- certification

def test_certification_is_per_field_and_relationship_and_goes_stale():
    status = store.certification_status(store.published_model())
    assert status["dataset:licenses/fields/status"]["state"] == "certified"
    assert status[COVERS]["state"] == "uncertified"  # never certified
    assert status["dataset:licenses"]["parts"]["total"] == 7

    # a value mapping the field relies on changes -> the field's meaning certification is stale, not removed
    def add_suspended(v):
        v["values"] = v["values"] + [{"value": "S", "label": "Suspended"}]
        return v
    publish(edit("value_mapping", "license_status", add_suspended))
    status = store.certification_status(store.published_model())
    field = status["dataset:licenses/fields/status"]
    assert field["state"] == "stale"
    assert field["aspects"]["meaning"]["stale"] == ["Value mapping “License status”"]
    assert field["aspects"]["implementation"]["stale"] == []
    store.certify("dataset", "licenses/fields/status", "meaning", "a.patel", "business_owner")
    assert store.certification_status(store.published_model())["dataset:licenses/fields/status"]["state"] == "certified"


def test_publish_invalidates_only_the_changed_aspect_of_the_changed_part():
    def drop_unmatched(rel):
        rel["join_type"] = "inner"
        return rel
    publish(edit("relationship", "licenses_held_by", drop_unmatched))
    status = store.certification_status(store.published_model())
    rel = status["relationship:licenses_held_by"]["aspects"]
    assert rel["contract"] is None and rel["meaning"] and rel["implementation"]
    assert status["dataset:licenses/fields/state"]["state"] == "certified"  # untouched part keeps its badge

    def relabel_field(ds):
        ds["fields"] = [{**f, "label": "Jurisdiction"} if f["name"] == "state" else f for f in ds["fields"]]
        return ds
    publish(edit("dataset", "licenses", relabel_field))
    field = store.certification_status(store.published_model())["dataset:licenses/fields/state"]["aspects"]
    assert field["meaning"] is None and field["implementation"]


def test_health_reports_failing_elements():
    def break_identity(ds):
        ds["primary_key"] = ["state"]
        return ds
    cs_id = edit("dataset", "licenses", break_identity)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["failing"] == {}
        # Health runs no checks: the broken key shows once the checks have run.
        before = client.get(f"/api/health?cs={cs_id}").json()
        assert "dataset:licenses" not in before["failing"] and "dataset:licenses" in before["checks"]["pending_refs"]
        client.post("/api/checks/run", json={"cs_id": cs_id, "ref": "dataset:licenses"})
        failing = client.get(f"/api/health?cs={cs_id}").json()["failing"]
    assert any("not unique" in m for m in failing["dataset:licenses"])


# ---------------------------------------------------------------- conflicts

def test_upload_based_on_older_version_creates_side_by_side_conflict():
    base = store.published_model()
    text = to_yaml("dataset", base.dataset("licenses"))

    def reword(ds):
        ds["row_meaning"] = "One license record (current)"
        return ds
    publish(edit("dataset", "licenses", reword))

    # the file was written against v1: it changes the same attribute and, separately, the description
    text = text.replace("One published license record", "One license as filed (theirs)")
    text = text.replace("Producer licenses as recorded in the licensing system.", "Licenses from the file.")
    docs = parse_documents(text)
    cs = store.create_change_set("Upload", "j.doe")
    clean, conflicts = store.merge_proposal(cs["id"], "dataset", "licenses", after=docs[0]["body"],
                                            base=base.dataset("licenses"), use_base=True, channel="upload")
    assert clean["descriptions"] == ['Dataset "Licenses": description "Producer licenses as recorded in the '
                                     'licensing system." → "Licenses from the file."']
    assert len(conflicts) == 1 and conflicts[0]["status"] == "conflict"
    c = conflicts[0]["conflict"]
    assert (c["base"], c["theirs"], c["current"]) == (
        "One published license record", "One license as filed (theirs)", "One license record (current)")
    draft, _ = store.draft_model(cs["id"])
    assert draft.dataset("licenses")["row_meaning"] == "One license record (current)"  # conflict not applied
    try:
        store.publish_change_set(cs["id"], "r.kim")
    except ValueError as e:
        assert "conflict" in str(e)
    else:
        raise AssertionError("unresolved conflicts must block publishing")

    store.resolve_conflict(conflicts[0]["id"], "theirs", "r.kim")
    draft, left = store.draft_model(cs["id"])
    assert not left and draft.dataset("licenses")["row_meaning"] == "One license as filed (theirs)"


def test_conflict_can_be_resolved_by_keeping_current():
    base = store.published_model()

    def reword(ds):
        ds["row_meaning"] = "Current"
        return ds
    publish(edit("dataset", "licenses", reword))
    cs = store.create_change_set("Upload", "j.doe")
    _, conflicts = store.merge_proposal(cs["id"], "dataset", "licenses", use_base=True, base=base.dataset("licenses"),
                                        after={**base.dataset("licenses"), "row_meaning": "Theirs"})
    p = store.resolve_conflict(conflicts[0]["id"], "current", "r.kim")
    assert p["status"] == "rejected"
    assert store.draft_model(cs["id"])[0].dataset("licenses")["row_meaning"] == "Current"


# ---------------------------------------------------------------- answers become proposals

def test_answering_a_question_creates_a_proposal():
    cs = store.create_change_set("Onboard appointments", "j.doe")
    res = extract('SELECT * FROM "PRODUCER_APPOINTMENTS"', store.published_model())
    opt = next(f for f in res["findings"] if f["options"])["options"][0]["proposals"][0]
    store.add_proposal(cs["id"], "dataset", opt["element_id"], after=opt["after"])
    ref = f"dataset:{opt['element_id']}"
    q1 = store.create_question(ref, "j.doe", "business_owner", "What does one row represent?",
                               change_set_id=cs["id"], action={"path": "row_meaning"})
    out = store.answer_question(q1["id"], "One appointment of a producer with a carrier in a state", "a.patel")
    assert out["change_set_id"] == cs["id"] and out["proposals"][0]["channel"] == "answer"
    q2 = store.create_question(f"{ref}/fields/status", "j.doe", "business_owner", "What do A and T mean?",
                               change_set_id=cs["id"], action={"type": "value_mapping"})
    out = store.answer_question(q2["id"], "A = Active, T = Terminated", "a.patel")
    assert [p["kind"] for p in out["proposals"]] == ["value_mapping", "dataset"]
    draft, _ = store.draft_model(cs["id"])
    ds = draft.dataset(opt["element_id"])
    assert ds["row_meaning"].startswith("One appointment")
    mapping = draft.field_mapping(ds["name"], "status")
    assert [(v["value"], v["label"]) for v in mapping["values"]] == [("A", "Active"), ("T", "Terminated")]
    assert not [i for i in validate(draft) if i["level"] == "error"]


# ---------------------------------------------------------------- SQL files and renames

def test_export_puts_sql_in_files_and_import_reads_them_back():
    model = store.published_model()
    data = export_zip(model)
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert "catalog/producer_licensing/sql/license_product_lines.product_line.ansi_sql.sql" in names
    assert "catalog/producer_licensing/sql/license_product_lines.filter.ansi_sql.sql" in names
    assert "catalog/producer_licensing/sql/licenses.holder_type.ansi_sql.sql" in names
    ds_yaml = zipfile.ZipFile(io.BytesIO(data)).read(
        "catalog/producer_licensing/datasets/license_product_lines.yaml").decode()
    assert "expression: ../sql/license_product_lines.product_line.ansi_sql.sql" in ds_yaml and "SELECT" not in ds_yaml

    files, sql_files = read_upload("catalog.zip", data)
    for name, text in files:
        for d in parse_documents(text, name, sql_files):
            assert d["body"] == model.get(d["kind"], d["id"]), name
    try:
        parse_documents(ds_yaml, "license_product_lines.yaml")
    except Exception as e:  # noqa: BLE001
        assert "was not uploaded" in str(e)
    else:
        raise AssertionError("a missing SQL file must be an error")


def test_id_changed_in_yaml_is_flagged_as_rename_and_can_update_references():
    text = to_yaml("dataset", store.published_model().dataset("licenses"))
    text = text.replace("- name: status\n", "- name: license_status\n")
    cs = store.create_change_set("YAML", "j.doe")
    store.add_proposal(cs["id"], "dataset", "licenses", after=parse_documents(text)[0]["body"], channel="yaml")
    draft, _ = store.draft_model(cs["id"])
    found = rename.detect(store.published_model(), draft)
    assert [(r["ref"], r["to"]) for r in found] == [("dataset:licenses/fields/status", "license_status")]
    assert "default columns of Licenses" in found[0]["dangling"]
    assert any(i["level"] == "error" for i in validate(draft))  # dangling default column

    with TestClient(app) as client:
        res = client.post("/api/rename", headers=DEV, json={
            "cs_id": cs["id"], "ref": found[0]["ref"], "new_id": "license_status"}).json()
        assert res["proposals"]
        review = client.get(f"/api/changesets/{cs['id']}").json()
    assert review["renames"] == []
    draft, _ = store.draft_model(cs["id"])
    assert "license_status" in draft.dataset("licenses")["settings"]["default_columns"]
    assert not [i for i in validate(draft) if i["level"] == "error"]


def test_explicit_rename_updates_every_reference():
    with TestClient(app) as client:
        res = client.post("/api/rename", headers=DEV, json={
            "ref": "dataset:licenses/fields/holder_key", "new_id": "producer_key"}).json()
    draft, _ = store.draft_model(res["change_set_id"])
    ds = draft.dataset("licenses")
    assert draft.field("licenses", "producer_key") and not draft.field("licenses", "holder_key")
    held_by = draft.relationship("licenses_held_by")
    assert (held_by["from_columns"], held_by["to_columns"]) == (["producer_key"], ["holder_key"])
    assert draft.get("domain", "producer_licensing")["identifier_default"]["field"] == "licenses.producer_key"
    ex = draft.get("test", "ex_bare_identifier")
    assert ex["expects"]["operations"] == [{"filter": {"field": "producer_key", "op": "in", "values": ["A2345678"]}}]
    assert ds["settings"]["default_columns"][-1] == "producer_key"
    assert not [i for i in validate(draft) if i["level"] == "error"]
    assert all(r["passed"] for r in run_examples(draft))


# ---------------------------------------------------------------- workbench

def test_save_offers_only_a_draft_verified_query():
    """A dataset reads one table, so the query as a whole is saved as reviewed SQL."""
    res = extract(V1, store.published_model(), "tsql", "licenses with accident and health")
    save = next(f for f in res["findings"] if f["kind"] == "save")
    assert [o["label"] for o in save["options"]] == ["Save as a draft verified query"] and save["safe"]
    assert save["options"][0]["proposals"][0]["kind"] == "verified_query"
    assert not any(f["safe"] for f in res["findings"] if f["severity"] == "conflict")


def test_window_union_and_cte_are_reported():
    model = store.published_model()
    res = extract("""WITH latest AS (
        SELECT PRODUCER_USERID_C, LIC_JURIS_ID_C, AGENT_AGENCY_LIC_ID_C,
               ROW_NUMBER() OVER (PARTITION BY PRODUCER_USERID_C ORDER BY LIC_JURIS_ID_C) AS rn
        FROM PRODUCER_LICENSES)
      SELECT x.PRODUCER_USERID_C, x.AGENT_AGENCY_LIC_ID_C FROM latest x WHERE x.rn = 1""", model)
    assert not res["errors"]
    survivor = next(f for f in res["findings"] if f["kind"] == "survivor")
    assert "PRODUCER_USERID_C" in survivor["title"] and "tied" in survivor["evidence"][0]
    cte = next(f for f in res["findings"] if f["title"].startswith("CTE latest"))
    assert not cte["options"] and "verified query" in cte["detail"]

    res = extract("""SELECT PRODUCER_USERID_C, STATE FROM PRODUCER_APPOINTMENTS
                     UNION ALL SELECT PRODUCER_USERID_C, LIC_JURIS_ID_C FROM PRODUCER_LICENSES""", model)
    union = next(f for f in res["findings"] if f["title"].startswith("UNION of 2"))
    assert union["evidence"][0].startswith("Rows per branch") and "keeps duplicates" in union["detail"]


def test_prefiltered_derived_table_is_read_as_the_table_plus_filters():
    """Variant 4 of the licensing query: FROM (SELECT * FROM licenses WHERE producer/state) l."""
    v4 = V3.replace("FROM PRODUCER_LICENSES l", "FROM (SELECT * FROM PRODUCER_LICENSES WHERE "
                    "PRODUCER_USERID_C = 'A9906586' AND LIC_JURIS_ID_C = 'OH') l") \
           .replace("WHERE l.PRODUCER_USERID_C = 'A9906586' AND l.LIC_JURIS_ID_C = 'OH' AND", "WHERE")
    assert v4 != V3
    res = extract(v4, store.published_model(), "tsql")
    assert not res["errors"]
    titles = [f["title"] for f in res["findings"]]
    assert "Derived table l: PRODUCER_LICENSES filtered early" in titles
    assert any(t.startswith("Licenses › Holder profile key = A9906586") for t in titles)
    with TestClient(app) as client:
        out = client.post("/api/extract/compare", json={"queries": [
            {"name": "Variant 3", "sql": V3, "dialect": "tsql"}, {"name": "Variant 4", "sql": v4, "dialect": "tsql"}]}).json()
    assert out["base"]["dataset"] == "licenses" and not any(r["differs"] for r in out["rows"])
    assert not any(i["differs"] for i in out["instances"])


def test_run_previews_a_tsql_query():
    with TestClient(app) as client:
        out = client.post("/api/extract/run", json={"dialect": "tsql", "sql":
                          "SELECT TOP 3 l.[LICENSE_NUMBER] FROM dbo.PRODUCER_LICENSES l"}).json()
    assert len(out["rows"]) == 3 and "dbo" not in out["sql"]


# ---------------------------------------------------------------- compare view

def test_compare_finds_the_cases_where_variants_disagree_and_makes_tests():
    queries = [{"name": "Variant 1", "sql": V1, "dialect": "tsql", "question": Q_OH_AH},
               {"name": "Variant 3", "sql": V3, "dialect": "tsql"}]
    with TestClient(app) as client:
        out = client.post("/api/extract/compare", json={"queries": queries}).json()
        rows = {r["element"]: r for r in out["rows"]}
        assert rows["Classification rule"]["differs"]
        assert "Holder producer type" in rows["Classification rule"]["published"]
        assert rows["Match · PRODUCER_LOA"]["differs"] is False
        assert "License covers product line" in rows["Match · PRODUCER_LOA"]["published"]
        assert rows["Join type · PRODUCER_KEY"]["cells"] == ["—", "INNER JOIN"]

        inst = {i["id"]: i for i in out["instances"]}
        assert inst["A9906586|OH"]["original"] and not inst["A9906586|OH"]["cells"][0]["keys"] == {}
        no_key = inst["B1112223|TX"]  # missing key: variant 1 says Agency, variant 3 drops the producer
        assert list(no_key["cells"][0]["keys"]) == ["L-300002"] and no_key["cells"][1]["keys"] == {}
        assert no_key["question"] == "Get licenses for producer B1112223 in Texas with accident and health"
        both = inst["C4445556|CA"]  # both keys: variant 3 uses each key row, so one license repeats
        assert both["cells"][0]["keys"] == {"L-400002": 1}
        assert both["cells"][1]["keys"] == {"L-400001": 1, "L-400002": 2}
        assert "repeats" in rows["Rows per licenses record"]["cells"][1]  # joins repeat a license per LOA/key row

        picked = [{"question": i["question"], "label": i["label"], "keys": list(i["cells"][0]["keys"])}
                  for i in (no_key, both)]
        made = client.post("/api/extract/compare/tests", headers=REVIEWER, json={
            "question": Q_OH_AH, "intended": "Variant 1", "dataset": "licenses", "instances": picked}).json()
    assert len(made["proposals"]) == 2
    ex = made["proposals"][0]["after"]
    assert ex["expects"]["key_set"] == ["L-300002"] and ex["origin"] == "compare:Variant 1"
    assert any(d["type"] == "compare" for d in store.list_decisions("dataset:licenses"))


# ---------------------------------------------------------------- domains

def test_second_domain_has_its_own_datasets_defaults_and_examples():
    model = store.published_model()
    res = ask("Contracts for A2345678", model, "contracting")
    assert res["query"]["dataset"] == "contracts" and res["row_count"] == 2
    assert [r["id"] for r in run_examples(model, "contracting")] == ["ex_contracts_for_producer"]
    res = extract('SELECT * FROM "PRODUCER_APPOINTMENTS"', model, domain="contracting")
    assert res["findings"][0]["options"][0]["proposals"][0]["after"]["domain"] == "contracting"


def test_technical_catalog_reports_publication_per_domain():
    home = store.published_model().dataset("licenses")["domain"]
    with TestClient(app) as client:
        def published(domain, cs=None):
            rows = client.get("/api/technical/tables", params={"cs": cs, "domain": domain}, headers=DEV).json()["tables"]
            return next(t["dataset"] for t in rows if t["name"] == "PRODUCER_LICENSES")

        assert published(home) == "licenses"
        assert published("contracting") is None  # another domain's binding does not leak in
        r = client.post("/api/technical/publish", headers=DEV,
                        json={"table": "PRODUCER_LICENSES", "domain": "contracting"}).json()
        cs_id, ds_id = r["change_set_id"], r["dataset_id"]
        assert ds_id != "licenses" and ds_id.startswith("producer_licenses")
        assert (published(home, cs_id), published("contracting", cs_id)) == ("licenses", ds_id)
        page = client.get("/api/technical/tables", params={"cs": cs_id, "domain": "contracting"}, headers=DEV).json()
        assert next(t for t in page["tables"] if t["name"] == "PRODUCER_LICENSES")["draft"]  # not published until merged
        assert page["draft_count"] == 1
        home = client.get("/api/technical/tables", params={"cs": cs_id, "domain": home}, headers=DEV).json()
        assert not next(t for t in home["tables"] if t["name"] == "PRODUCER_LICENSES")["draft"]
        assert home["draft_count"] == 0 and home["published_count"] >= 1
        detail = client.get("/api/technical/tables/PRODUCER_LICENSES", headers=DEV,
                            params={"cs": cs_id, "domain": "contracting"}).json()
        assert (detail["dataset"], detail["draft"]) == (ds_id, True)
        overview = client.get("/api/studio", params={"domain": "contracting", "cs_id": cs_id}, headers=DEV).json()
        assert overview["pending"]["dataset"] == 1
        assert client.get("/api/studio", params={"domain": "contracting"}, headers=DEV).json()["counts"] == {
            k: overview["counts"][k] for k in overview["counts"]}


LICENSING_KEYS = [
    {"name": "fk_license_holder", "table": "PRODUCER_LICENSES", "columns": ["PRODUCER_USERID_C"],
     "ref_table": "PRODUCERS", "ref_columns": ["PRODUCER_USERID_C"]},
    {"name": "", "table": "PRODUCER_LOA", "columns": ["AGENT_AGENCY_LIC_ID_C"],
     "ref_table": "PRODUCER_LICENSES", "ref_columns": ["AGENT_AGENCY_LIC_ID_C"]},
]


def licensing_keys(asked: list):
    """`source_foreign_keys` over LICENSING_KEYS, recording the tables each call asks about."""
    def keys(tables=None):
        asked.append(tables)
        wanted = {t.casefold() for t in tables or ()}
        return [k for k in LICENSING_KEYS if tables is None or {k["table"].casefold(), k["ref_table"].casefold()} & wanted]
    return keys


def test_publishing_tables_adds_the_relationships_their_foreign_keys_declare(monkeypatch):
    asked = []
    monkeypatch.setattr("catalog_api.app.source_foreign_keys", licensing_keys(asked))
    with TestClient(app) as client:
        def publish(table, cs=None):
            return client.post("/api/technical/publish", headers=DEV,
                               json={"table": table, "domain": "contracting", "cs_id": cs}).json()

        def relationships(cs):
            return client.get("/api/model", params={"cs": cs}, headers=DEV).json()["elements"]["relationship"]

        first = publish("PRODUCERS")
        cs_id, producers = first["change_set_id"], first["dataset_id"]
        assert first["relationships"] == []  # the licenses table is not a dataset of this domain yet
        second = publish("PRODUCER_LICENSES", cs_id)
        licenses = second["dataset_id"]
        rel_id, = second["relationships"]
        rel = relationships(cs_id)[rel_id]
        assert (rel["domain"], rel["from"], rel["to"], rel["cardinality"], rel["join_type"]) == (
            "contracting", licenses, producers, "many_to_one", "left_outer")
        assert (rel["from_columns"], rel["to_columns"]) == (["producer_userid_c"], ["producer_userid_c"])
        proposal = next(p for p in store.list_proposals(cs_id) if p["element_id"] == rel_id)
        assert proposal["evidence"] == ["Foreign key fk_license_holder: PRODUCER_LICENSES.PRODUCER_USERID_C → "
                                        "PRODUCERS.PRODUCER_USERID_C"]
        assert proposal["needs_confirmation_by"] is None
        # A person's deletion stands: later publishes seed only the new table's keys.
        assert client.post("/api/remove", headers=DEV,
                           json={"cs_id": cs_id, "kind": "relationship", "element_id": rel_id}).status_code == 200
        third = publish("PRODUCER_LOA", cs_id)
        rels = relationships(cs_id)
        assert rel_id not in rels and len(third["relationships"]) == 1
        assert rels[third["relationships"][0]]["to"] == licenses
    # The home domain already relates licenses to producers on these fields, so nothing is added there.
    assert store.published_model().relationships_between("licenses", "producers")
    assert asked == [{"PRODUCERS"}, {"PRODUCER_LICENSES"}, {"PRODUCER_LOA"}]  # never every key of the schema


def test_two_relationships_on_the_same_fields_fail_validation():
    model = store.published_model().copy()
    held = model.relationship("licenses_held_by")
    # Same match stated from the other side, with another name and cardinality.
    model.put("relationship", "producer_license", {**held, "name": "producer_license", "label": "Producer license",
              "from": held["to"], "to": held["from"], "from_columns": held["to_columns"],
              "to_columns": held["from_columns"], "cardinality": "one_to_one"})
    issues = [i for i in validate(model) if "same fields" in i["message"]]
    assert [(i["level"], i["element"]) for i in issues] == [("error", "relationship:producer_license")]
    assert "licenses_held_by" in issues[0]["message"]
    assert not [i for i in validate(store.published_model()) if "same fields" in i["message"]]


def test_dataset_added_by_extraction_brings_its_foreign_key_relationships(monkeypatch):
    asked = []
    monkeypatch.setattr("ihub_semantic.extract.source_foreign_keys", licensing_keys(asked))
    model = store.published_model()
    option = extract('SELECT * FROM "PRODUCERS"', model, domain="contracting")["findings"][0]["options"][0]
    out = apply_option(None, option, [], "j.doe")
    assert [p["kind"] for p in out["proposals"]] == ["dataset"]
    option = extract('SELECT * FROM "PRODUCER_LICENSES"', store.get_model(out["change_set_id"]),
                     domain="contracting")["findings"][0]["options"][0]
    out = apply_option(out["change_set_id"], option, [], "j.doe")
    assert [p["kind"] for p in out["proposals"]] == ["dataset", "relationship"]
    assert out["proposals"][1]["channel"] == "reference_query"
    assert asked == [{"PRODUCERS"}, {"PRODUCER_LICENSES"}]


# ---------------------------------------------------------------- memory and review

def test_session_override_changes_one_answer_and_is_not_saved():
    model = store.published_model()
    res = ask(Q_OH_AH, model, overrides=[{"element": COVERS, "use": "expand"}])
    assert res["row_count"] == 5 and any("Session override" in n for n in res["notes"])
    assert "session override" in next(s for s in res["steps"] if s["kind"] == "relationship")["text"]
    res = ask(Q_OH_AH, model, overrides=[{"element": COVERS, "use": "expand", "keep_unmatched": False}])
    assert res["row_count"] == 2 and any("drop rows with no match" in n for n in res["notes"])
    res = ask(Q_OH_AH, model, overrides=[{"element": COVERS, "use": "exclude"}])
    assert res["query"]["related"][0]["exists"] is False and res["row_count"] == 3
    assert ask(Q_OH_AH, model)["row_count"] == 2


def test_requested_changes_block_publishing_until_waived():
    def reword(ds):
        ds["description"] = "Reworded"
        return ds
    cs_id = edit("dataset", "producers", reword)
    for p in store.list_proposals(cs_id):
        store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
    with TestClient(app) as client:
        client.post(f"/api/changesets/{cs_id}/review", headers=OWNER,
                    json={"decision": "request_changes", "note": "Wording is wrong"})
        blocked = client.post(f"/api/changesets/{cs_id}/publish", headers=REVIEWER, json={})
        assert blocked.status_code == 400 and blocked.json()["changes_requested"][0]["by"] == "a.patel"
        client.post(f"/api/changesets/{cs_id}/review", headers=OWNER, json={"decision": "approve"})
        assert client.post(f"/api/changesets/{cs_id}/publish", headers=REVIEWER, json={}).status_code == 200


def test_rejected_proposal_becomes_a_counterexample_and_old_decisions_are_flagged():
    def drop_synonym(vm):
        vm["values"] = [{**v, "synonyms": []} if v["value"] == "AH" else v for v in vm["values"]]
        return vm
    cs_id = edit("value_mapping", "product_line", drop_synonym)
    pid = store.list_proposals(cs_id)[0]["id"]
    store.decide_proposal(pid, "reject", "r.kim", "reviewer", "Detail reports need every license")
    with TestClient(app) as client:
        same = client.post(f"/api/proposals/{pid}/counterexample", headers=REVIEWER,
                           json={"question": "Licenses in Pennsylvania"}).json()
        assert same["differs"] is False
        made = client.post(f"/api/proposals/{pid}/counterexample", headers=REVIEWER, json={"question": Q_OH_AH}).json()
    assert made["differs"] and (made["now"], made["with_rejected_change"]) == (2, 5)
    assert made["proposal"]["after"]["origin"] == f"rejected:{pid}"

    decisions = store.list_decisions("value_mapping:product_line")
    assert not any(d["element_changed"] for d in decisions if d["type"] == "rejected")

    def add_synonym(vm):
        vm["values"] = [{**v, "synonyms": [*v["synonyms"], "health"]} if v["value"] == "AH" else v
                        for v in vm["values"]]
        return vm
    publish(edit("value_mapping", "product_line", add_synonym))
    decisions = store.list_decisions("value_mapping:product_line")
    assert all(d["element_changed"] for d in decisions if d["type"] == "rejected")


def test_reporter_sees_that_their_report_was_resolved():
    wrong = ask(Q_OH_AH, store.published_model(), overrides=[{"element": COVERS, "use": "expand"}])
    step = next(i for i, s in enumerate(wrong["steps"]) if s["kind"] == "relationship")
    with TestClient(app) as client:
        viewer = {"X-User": "m.chen", "X-Role": "viewer"}
        corr = client.post("/api/corrections", headers=viewer, json={
            "question": Q_OH_AH, "trace": wrong, "step_index": step, "category": "wrong_rows_included",
            "observed": "Licenses without AH appear", "expected": "Only licenses that have AH"}).json()
        fix = client.post(f"/api/corrections/{corr['id']}/fix", headers=REVIEWER, json={}).json()
        for p in fix["proposals"]:
            client.post(f"/api/proposals/{p['id']}/decide", headers=REVIEWER, json={"decision": "accept"})
        assert client.post(f"/api/changesets/{fix['change_set_id']}/publish", headers=REVIEWER, json={}).status_code == 200
        mine = next(c for c in client.get("/api/corrections").json()["items"] if c["id"] == corr["id"])
        assert mine["status"] == "resolved" and mine["resolved_version"] == 2 and not mine["acknowledged"]
        assert client.post(f"/api/corrections/{corr['id']}/ack", headers=viewer).json()["acknowledged"]
    assert refs.parse(COVERS) == ("relationship", "covers_product_line", None, None)
