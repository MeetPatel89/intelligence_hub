"""Authoring from HTTP and consumption from the existing answering entry point."""
import json
from copy import deepcopy

import sqlalchemy as sa
from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, store
from ihub_semantic.db import catalog_conn
from ihub_semantic.storage.tables import studio_releases
from ihub_semantic.studio import persistence, provenance, workflow

http = TestClient(app)
REVIEWER = {"X-User": "steward", "X-Role": "reviewer"}
OWNER = {"X-User": "owner", "X-Role": "business_owner"}
VIEWER = {"X-User": "reader", "X-Role": "viewer"}
Q = {"connection": "demo", "dialect": "tsql", "question": "List the Georgia license numbers",
     "sql": "SELECT a.LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = 'GA'"}


def post(url, body, headers=None, status=200):
    r = http.post(url, json=body, headers=headers or {})
    assert r.status_code == status, r.text
    return r.json()


def create(queries=None, key="workflow-test", **opts):
    return post("/api/studio/sessions", {"title": "Licensing", "domain": "producer_licensing", "request_key": key,
                "queries": [Q] if queries is None else queries, **opts}, status=201)


def detail(s):
    return http.get("/api/studio/sessions/" + s["id"]).json()


def action(s, kind, headers=None, status=200):
    return post("/api/studio/sessions/" + s["id"] + "/" + kind, {"revision": s["revision"]}, headers, status)


def analyze(s):
    action(s, "analyze", status=202)
    s = detail(s)
    assert s["state"] == "awaiting_review", s
    return s


def resolve(s, select=None):
    for d in s["decisions"]:
        choice = select(d) if select else next(iter(d["options"]))
        s = post(f"/api/studio/sessions/{s['id']}/decisions/{d['id']}", {"revision": s["revision"], "choice": choice}, OWNER)
    return s


def ready(s):
    action(s, "validate", status=202)
    s = detail(s)
    assert s["state"] == "ready", (s["error"], s["report"])
    return s


def test_scoped_publication_and_incremental_reuse():
    s = create([Q, Q])
    assert create([Q, Q])["id"] == s["id"]
    s = analyze(s)
    assert s["analyzed"] == 1 and s["open"] == 2
    assert http.get("/api/studio/sessions/" + s["id"], headers=VIEWER).status_code == 403
    assert http.get("/api/studio/sessions/missing").status_code == 404
    action(s, "validate", status=400)
    post(f"/api/changesets/{s['cs_id']}/publish", {"waiver": "test"}, REVIEWER, 403)
    d = s["decisions"][0]
    post(f"/api/studio/sessions/{s['id']}/decisions/{d['id']}", {"revision": s["revision"], "choice": "input"}, status=403)
    s = resolve(s, lambda d: "input" if "input" in d["options"] else "confirm")
    s = ready(s)
    assert s["report"]["queries"][0]["equivalence"] == "passed"
    action(s, "approve", OWNER, 403)
    s = action(s, "approve", REVIEWER)
    # An edit after approval invalidates it, even if the chosen option happens to be identical.
    d = s["decisions"][-1]
    s = post(f"/api/studio/sessions/{s['id']}/decisions/{d['id']}", {"revision": s["revision"], "choice": "confirm"}, OWNER)
    action(s, "publish", REVIEWER, 409)
    s = action(ready(s), "approve", REVIEWER)
    published = action(s, "publish", REVIEWER)
    assert action(s, "publish", REVIEWER)["change_set"]["published_version"] == published["change_set"]["published_version"]
    q = next(iter(store.published_model().all("verified_query")))
    # The reviewed SQL keeps every condition; the approved input becomes a placeholder with its reviewed value.
    assert q["sql"] == Q["sql"].replace("'GA'", ":state") and q["status"] == "verified"
    assert q["parameters"] == [{"name": "state", "datatype": "String", "default": "GA",
                                "field": "licenses.state", "description": ""}]
    assert q["semantic_query"]["filters"] == [{"field": "state", "op": "eq", "values": ["GA"]}]
    missing = post("/api/ask", {"domain": "producer_licensing", "question": Q["question"]})
    param = missing["inputs"][0]["name"]
    answer = post("/api/ask", {"domain": "producer_licensing", "question": Q["question"], "parameters": {param: "GA"}})
    assert answer["planner"] == "published_recipe" and answer["params"] == ["GA"]
    assert "error" in post("/api/ask", {"domain": "producer_licensing", "question": Q["question"] + " by license type"})
    s2 = analyze(create(key="next"))
    assert s2["open"] == 0 and all(f["action"] == "reuse" for f in s2["findings"])
    s2 = action(action(ready(s2), "approve", REVIEWER), "publish", REVIEWER)
    assert s2["change_set"]["published_version"] == published["change_set"]["published_version"]
    rollback = post("/api/versions/1/revert", {})
    for p in store.list_proposals(rollback["id"]):
        store.decide_proposal(p["id"], "accept", "steward", "reviewer")
    post(f"/api/changesets/{rollback['id']}/publish", {}, REVIEWER)
    assert not store.published_model().all("verified_query")


def test_retired_query_remains_evidence_and_its_historical_diff_remains_reviewable():
    s = action(action(ready(resolve(analyze(create()))), "approve", REVIEWER), "publish", REVIEWER)
    query = next(iter(store.published_model().all("verified_query")))
    ref = "verified_query:" + query["name"]
    params = {"session_id": s["id"], "ref": ref}
    original = http.get("/api/studio/object", params=params).json()
    assert original["before"] is None and original["descriptions"][0].startswith("Add Verified query")

    cs = store.create_change_set("Retire legacy reporting", "steward")["id"]
    p = store.add_proposal(cs, "verified_query", query["name"], after={**query, "status": "retired"},
                           channel="manual", author="steward")
    store.decide_proposal(p["id"], "accept", "steward", "reviewer")
    post(f"/api/changesets/{cs}/publish", {}, REVIEWER)
    task = {"domain": query["domain"], "question": query["question"]}
    assert "retired" in post("/api/ask", task)["error"]
    again = analyze(create(key="retired-import"))
    assert again["open"] == 0
    again = ready(again)
    assert again["report"]["queries"][0]["mode"] == "evidence_only"
    action(action(again, "approve", REVIEWER), "publish", REVIEWER)
    assert "retired" in post("/api/ask", task)["error"]
    historical = http.get("/api/studio/object", params=params).json()
    assert historical["changes"] == original["changes"]
    assert historical["body"]["semantic_query"]["type"] == "rows"


def test_concurrent_import_requires_reconciliation():
    s = analyze(create())
    s = action(ready(resolve(s)), "approve", REVIEWER)
    cs = store.create_change_set("Another publication", "author")["id"]
    contracting = store.published_model().get("domain", "contracting")
    p = store.add_proposal(cs, "domain", "contracting", after={**contracting, "description": "Note"})
    store.decide_proposal(p["id"], "accept", "steward", "reviewer")
    store.publish_change_set(cs, "steward")
    action(s, "publish", REVIEWER, 409)
    s = analyze(s)
    assert s["base_version"] == 2 and s["approval"] is None
    added = dict(Q, sql=Q["sql"].replace("'GA'", "'OH'"), question="List Ohio license numbers")
    s = post(f"/api/studio/sessions/{s['id']}/queries", {"revision": s["revision"], "queries": [added]})
    s = analyze(s)
    assert any("differing" in d["title"] for d in s["decisions"])
    assert s["analyzed"] == 2


def test_schema_checked_inference_and_review():
    obs = {"observations": [{"label": "License", "candidate": "concept", "meaning": "A licensing record.",
            "ast_nodes": [0], "assets": ["producer_licenses"], "uncertainty": "Reporting use needs confirmation."}]}
    obs["observations"].append({**obs["observations"][0], "label": "Unknown property", "target": "unverified.field"})
    model = FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(obs)))])
    s = create(infer=True, documentation="Untrusted example notes")
    with ai.use(ai.Services(chat=model)):
        token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
        workflow.work(s["id"], token, "analyze", "author")
    s = detail(s)
    assert any(d["title"] == "License" for d in s["decisions"]), s
    inferred = persistence.items(s["id"])[0]["inference"]
    assert inferred["status"] == "inferred_partial" and len(inferred["observations"]) == 1
    assert inferred["observations"][0]["assets"] == ["PRODUCER_LICENSES"]
    assert "Unknown target contract" in inferred["diagnostic"]
    assert not model.requests[0].tools and not store.published_model().all("concept")
    s = action(action(ready(resolve(s)), "approve", REVIEWER), "publish", REVIEWER)
    assert store.published_model().all("concept")[0]["bindings"] == ["dataset:licenses"]


def test_pause_and_unsupported_evidence():
    s = create([dict(Q, sql="DELETE FROM PRODUCER_LICENSES")])
    token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
    s = action(detail(s), "control/pause")
    workflow.work(s["id"], token, "analyze", "author")
    assert detail(s)["state"] == "paused"
    s = analyze(s)
    assert s["queries"][0]["issues"]
    assert persistence.items(s["id"])[0]["sql"] == "DELETE FROM PRODUCER_LICENSES"
    report = ready(s)["report"]["queries"][0]
    assert report["mode"] == "evidence_only" and report["reference"] == "not_run"


def test_input_files_and_gateway(monkeypatch):
    r = http.post("/api/studio/preview", files={"file": ("pairs.csv", 'question,sql,label\n"Where, exactly?",SELECT 1,Where')})
    assert r.json()[0]["question"] == "Where, exactly?"
    post("/api/studio/sessions", {"title": "Test", "domain": "producer_licensing", "request_key": "x",
                                  "queries": [dict(Q, connection="another-tenant")]}, status=422)
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "test-boundary")
    assert http.get("/api/studio", headers=REVIEWER).status_code == 403
    headers = dict(REVIEWER, **{"X-Catalog-Gateway-Key": "test-boundary"})
    assert http.get("/api/studio", headers=headers).status_code == 200
    assert http.post("/api/admin/reset", headers=headers).status_code == 403


def test_sql_backed_inputs_and_business_expectations():
    q = dict(Q, sql="SELECT COUNT(*) AS total FROM dbo.PRODUCER_LICENSES a WHERE a.LIC_JURIS_ID_C = 'GA'")
    from ihub_semantic.db import run_source_query
    expected = run_source_query(q["sql"], dialect="tsql")
    q["expected"] = {"columns": expected["columns"], "rows": expected["rows"]}
    s = analyze(create([q]))
    s = ready(resolve(s, lambda d: "input" if "input" in d["options"] else "confirm"))
    r = s["report"]["queries"][0]
    assert (r["mode"], r["equivalence"], r["business_test"]) == ("verified_sql_backed", "passed", "passed")
    action(action(s, "approve", REVIEWER), "publish", REVIEWER)
    query = next(iter(store.published_model().all("verified_query")))
    name = query["parameters"][0]["name"]
    answer = post("/api/ask", {"question": Q["question"], "parameters": {name: "OH"}})
    assert answer["params"] == ["OH"] and answer["rows"] == run_source_query(
        "SELECT COUNT(*) FROM PRODUCER_LICENSES WHERE LIC_JURIS_ID_C=?", ["OH"])["rows"]
    # The reviewed SQL is unchanged apart from the approved placeholder, and is not modelled.
    assert query["sql"] == q["sql"].replace("'GA'", ":" + name) and query["result_columns"] == ["total"]
    assert query["semantic_query"] is None and query["parameters"][0]["default"] == "GA"


def test_business_mismatch_blocks_release():
    q = dict(Q, expected={"columns": ["LICENSE_NUMBER"], "rows": [["Not a fixture license"]]})
    s = resolve(analyze(create([q])))
    action(s, "validate", status=202)
    s = detail(s)
    assert s["state"] == "repair_required"
    assert s["report"]["queries"][0]["equivalence"] == "passed" and s["report"]["queries"][0]["business_test"] == "failed"
    action(s, "approve", REVIEWER, 409)


def test_changed_schema_and_stale_worker_cannot_publish():
    import sqlite3
    from ihub_semantic.config import SOURCE_DB
    s = action(ready(resolve(analyze(create()))), "approve", REVIEWER)
    with sqlite3.connect(SOURCE_DB) as conn:
        conn.execute("ALTER TABLE PRODUCER_LICENSES ADD COLUMN fixture_drift TEXT")
    action(s, "publish", REVIEWER, 409)
    s = detail(s)
    assert s["state"] == "repair_required" and s["approval"] is None
    action(s, "publish", REVIEWER, 409)


def test_invalid_model_output_is_retained_as_failed_inference():
    bad = {"observations": [{"label": "Made up binding", "meaning": "Unverified", "candidate": "concept",
                             "ast_nodes": [999999], "assets": ["unregistered"], "uncertainty": ""}]}
    model = FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(bad)))])
    s = create(infer=True)
    with ai.use(ai.Services(chat=model)):
        token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
        workflow.work(s["id"], token, "analyze", "author")
    assert detail(s)["queries"][0]["inference_status"] == "inference_failed"
    assert not any(d["title"] == "Made up binding" for d in detail(s)["decisions"])


def test_concurrent_publications_and_replayable_events():
    from concurrent.futures import ThreadPoolExecutor
    a = action(ready(resolve(analyze(create(key="a")))), "approve", REVIEWER)
    b = action(ready(resolve(analyze(create(key="b")))), "approve", REVIEWER)
    def publish(s):
        return http.post(f"/api/studio/sessions/{s['id']}/publish", json={"revision": s["revision"]}, headers=REVIEWER)
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(publish, [a, b]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    url = f"/api/studio/sessions/{winner['id']}/events"
    events = http.get(url).json()
    assert len({e["seq"] for e in events}) == len(events)
    stream = http.get(url + "/stream", headers={"Last-Event-ID": str(events[-2]["seq"])})
    assert stream.text.count("event: progress") == 1 and "published" in stream.text


def test_cross_query_business_meanings_require_explicit_unification():
    second = {**Q, "question": "List producers", "sql": "SELECT PRODUCER_NAME FROM dbo.PRODUCERS"}
    def interpretation(request):
        asset = "PRODUCER_LICENSES" if "List the Georgia" in json.loads(request.messages[1].text)["questions"][0] else "PRODUCERS"
        obs = {"observations": [{"label": "Registration", "meaning": "A record in " + asset, "candidate": "concept",
                                "assets": [asset], "ast_nodes": [0], "uncertainty": "Scope needs owner review."}]}
        return ChatResponse(Message.from_text("assistant", json.dumps(obs)))
    s = create([Q, second], infer=True)
    with ai.use(ai.Services(chat=FakeChatModel(interpretation))):
        token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
        workflow.work(s["id"], token, "analyze", "author")
    s = detail(s)
    shared = next(d for d in s["decisions"] if d["title"].startswith("Do these uses"))
    assert len(shared["queries"]) == len(shared["affected"]) == 2
    s = post(f"/api/studio/sessions/{s['id']}/decisions/{shared['id']}",
             {"revision": s["revision"], "choice": "correct", "note": "A registration in these two reports."}, OWNER)
    assert len(store.get_model(s["cs_id"]).all("concept")) == 1
    assert store.get_model(s["cs_id"]).all("concept")[0]["bindings"] == ["dataset:licenses", "dataset:producers"]


def test_holdouts_exercise_runtime_routing_without_entering_inference():
    held_out = Q["question"] + " by issuer classification"
    s = create([{**Q, "holdouts": [{"question": held_out, "expect": "clarify"}]}], infer=True)
    model = FakeChatModel([ChatResponse(Message.from_text("assistant", '{"observations":[]}'))])
    with ai.use(ai.Services(chat=model)):
        token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
        workflow.work(s["id"], token, "analyze", "author")
    assert held_out not in model.requests[0].messages[1].text
    r = ready(resolve(detail(s)))["report"]["queries"][0]
    assert r["holdouts"] == [{"question": held_out, "expect": "clarify", "outcome": "clarify", "passed": True}]


def test_selective_staging_preserves_manual_edits_and_reviews():
    cs = store.create_change_set("License edits", "developer")["id"]
    original = store.get_model(cs).dataset("licenses")
    manual = post("/api/edit", {"cs_id": cs, "kind": "dataset", "element_id": "licenses",
                                "after": {**original, "description": "Hand-edited description"}})["proposal"]
    q = dict(Q, sql="-- Count Georgia licenses\nSELECT COUNT(AGENT_AGENCY_LIC_ID_C) FROM dbo.PRODUCER_LICENSES WHERE LIC_JURIS_ID_C IN ('GA')")
    s = analyze(create([q], cs_id=cs))
    assert s["cs_id"] == cs and not s["staged"] and len(store.list_proposals(cs)) == 1
    metric = next(f["ref"] for f in s["findings"] if f["type"] == "metric")
    query = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
    url = f"/api/studio/sessions/{s['id']}/stage"
    def choose(s, selected, **extra):
        return {"refs": selected, "revision": s["revision"], "draft_revision": s["draft_revision"], **extra}
    preview = http.get("/api/studio/object", params={"ref": metric, "session_id": s["id"]}).json()
    assert not preview["in_draft"]
    assert preview["body"]["expression"]["sql"] == "COUNT(licenses.license_id) FILTER (WHERE licenses.state IN ('GA'))"
    post(url, choose(s, [metric]), VIEWER, 403)
    post(url, choose(s, [metric], draft_revision="stale"), status=409)
    edited = {**preview["body"], "description": "Count each qualifying license row."}
    s = post(url, choose(s, [metric], after=edited))
    assert metric in s["staged"] and query not in s["staged"]
    s = post(url, choose(s, [query]))
    n = len(store.list_proposals(cs))
    s = analyze(s)
    assert len(store.list_proposals(cs)) == n and store.get_model(cs).get("metric", edited["name"]) == edited
    s = ready(resolve(s))
    assert s["report"]["queries"][0]["equivalence"] == "passed"
    s = action(s, "approve", REVIEWER)
    assert store.get_proposal(manual["id"])["status"] == "pending"
    action(s, "publish", REVIEWER, 400)
    store.decide_proposal(manual["id"], "accept", "steward", "reviewer")
    s = action(s, "publish", REVIEWER)
    assert s["state"] == "published" and store.published_model().get("metric", edited["name"]) == edited
    assert store.published_model().dataset("licenses")["description"] == "Hand-edited description"


def test_selective_stage_detects_draft_changes_and_creates_one_change_set_on_first_save():
    s = analyze(create(staging="selective"))
    assert s["cs_id"] is None
    ref = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
    url = f"/api/studio/sessions/{s['id']}/stage"
    request = {"refs": [ref], "revision": s["revision"], "draft_revision": s["draft_revision"]}
    s = post(url, request)
    post(url, request, status=409)
    before = store.get_model(s["cs_id"]).dataset("licenses")
    post("/api/edit", {"kind": "dataset", "element_id": "licenses", "cs_id": s["cs_id"],
                       "after": {**before, "label": "Edited elsewhere"}, "base": before})
    assert detail(s)["draft_changed"]
    post(url, {**request, "revision": s["revision"]}, status=409)
    post("/api/edit", {"kind": "dataset", "element_id": "licenses", "cs_id": s["cs_id"],
                       "after": {**before, "label": "Old tab"}, "base": before}, status=409)
    assert analyze(s)["cs_id"] == s["cs_id"]


def test_metric_editor_stages_its_actual_dependencies_and_rejects_overwritten_artifacts():
    queries = [dict(Q, question=f"Count license IDs for {state}",
                    sql=f"SELECT COUNT(AGENT_AGENCY_LIC_ID_C) FROM dbo.PRODUCER_LICENSES WHERE LIC_JURIS_ID_C IN ('{state}')")
               for state in ("GA", "OH")]
    s = analyze(create(queries, staging="selective"))
    model = http.get(f"/api/studio/sessions/{s['id']}/model").json()["elements"]
    metrics = {f["ref"]: model["metric"][f["ref"][7:]] for f in s["findings"] if f["type"] == "metric"}
    ref, metric = next((ref, m) for ref, m in metrics.items() if "'GA'" in m["expression"]["sql"])
    after = {**metric, "label": "Ohio license count",
             "expression": {"sql": "COUNT(licenses.license_id) FILTER (WHERE licenses.state IN ('OH'))", "dialects": []}}
    url = f"/api/studio/sessions/{s['id']}/stage"
    s = post(url, {"revision": s["revision"], "draft_revision": s["draft_revision"], "refs": [ref], "after": after})
    assert ref in s["staged"] and "dataset:licenses" in s["staged"]
    assert next(f["label"] for f in s["findings"] if f["ref"] == ref) == after["label"]
    s = analyze(s)
    assert ref in s["staged"] and store.get_model(s["cs_id"]).get("metric", metric["name"]) == after
    query_ref = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
    query = model["verified_query"][query_ref.split(":")[1]]
    before = store.list_proposals(s["cs_id"])
    post(url, {"revision": s["revision"], "draft_revision": s["draft_revision"], "refs": [query_ref],
               "after": {**query, "artifact": "other-artifact"}}, status=400)
    post(url, {"revision": s["revision"], "draft_revision": s["draft_revision"], "refs": [query_ref],
               "after": {**query, "sql": query["sql"] + " -- edited"}}, status=400)
    assert store.list_proposals(s["cs_id"]) == before
    closed = action(s, "control/cancel")
    assert closed["state"] == "cancelled" and not closed["staged"]
    retained = store.get_model(s["cs_id"])
    assert retained.get("metric", after["name"]) == after  # a hand edit survives withdrawal
    assert store.get_change_set(s["cs_id"])["status"] == "open"


def test_two_studio_sessions_sharing_a_change_set_approve_the_same_snapshot():
    cs = store.create_change_set("Shared authoring", "editor")["id"]
    def contribute(q, key):
        s = analyze(create([q], key=key, cs_id=cs))
        ref = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
        return post(f"/api/studio/sessions/{s['id']}/stage", {
            "refs": [ref], "revision": s["revision"], "draft_revision": s["draft_revision"]})
    a = contribute(Q, "first-session")
    other = dict(Q, question="Count license IDs", sql="SELECT COUNT(AGENT_AGENCY_LIC_ID_C) FROM dbo.PRODUCER_LICENSES")
    b = action(ready(resolve(contribute(other, "second-session"))), "approve", REVIEWER)
    action(b, "publish", REVIEWER, 409)
    a = action(ready(resolve(analyze(detail(a)))), "approve", REVIEWER)
    b = action(ready(resolve(analyze(detail(b)))), "approve", REVIEWER)
    assert action(a, "publish", REVIEWER)["state"] == "published"
    assert detail(b)["state"] == "published"


LOA_Q = dict(Q, question="List the product lines of a producer's lines of authority", sql="""SELECT a.LICENSE_NUMBER, b.PROMPT_BUS_CODE, c.ProductLine
FROM dbo.PRODUCER_LICENSES a
JOIN dbo.PRODUCER_LOA b ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses c ON b.PROMPT_BUS_CODE = c.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = c.State
WHERE a.PRODUCER_USERID_C = 'A9906586'""")


def test_a_join_keyed_by_two_tables_adds_a_lookup_field_to_the_published_dataset_between_them():
    # The LOA table is published as a dataset first, so the join changes a dataset that others already use.
    listing = dict(Q, question="List the LOA codes of a license",
                   sql="SELECT b.PROMPT_BUS_CODE FROM dbo.PRODUCER_LOA b WHERE b.AGENT_AGENCY_LIC_ID_C = 'L-100231'")
    action(action(ready(resolve(analyze(create([listing], key="loa")))), "approve", REVIEWER), "publish", REVIEWER)
    before = store.published_model().dataset("producer_loa")
    assert not any(f.get("lookup") for f in before["fields"])
    s = analyze(create([LOA_Q], key="codebook", staging="selective"))
    found = {f["ref"]: f["action"] for f in s["findings"]}
    state = "dataset:producer_loa/fields/licenses_state"
    assert found["dataset:producer_loa"] == "update" and found[state] == "create" and found["dataset:licenses"] == "reuse"
    # A two-column match into the codebook: the reviewer decides about its repeated rows.
    assert "How should multiple lookup matches be handled?" in [d["title"] for d in s["decisions"]]
    query = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
    s = post(f"/api/studio/sessions/{s['id']}/stage",
             {"refs": [query], "revision": s["revision"], "draft_revision": s["draft_revision"]})
    # Staging the query alone brings the datasets and relationships it is told with, the changed one included.
    assert {query, "dataset:producer_loa", "dataset:reged_loa_codes_licenses"} <= set(s["staged"])
    assert store.get_model(s["cs_id"]).field("producer_loa", "licenses_state")
    s = ready(resolve(analyze(s)))
    report = s["report"]["queries"][0]
    assert (report["mode"], report["equivalence"]) == ("fully_modeled", "passed") and report["rows"] > 3
    action(action(s, "approve", REVIEWER), "publish", REVIEWER)
    model = store.published_model()
    published = model.get("verified_query", query.split(":", 1)[1])
    looked_up = model.field("producer_loa", "licenses_state")
    assert published["status"] == "verified" and published["semantic_query"]["dataset"] == "producer_loa"
    assert looked_up["label"] == "Licenses › License state" and looked_up["value_mapping"] == "us_states"
    license_of = next(r for r in model.all("relationship") if (r["from"], r["to"]) == ("producer_loa", "licenses"))
    assert license_of["cardinality"] == "many_to_one"  # the license is matched on its key
    assert looked_up["lookup"] == {"via": [license_of["name"]], "field": "state"} and "expression" not in looked_up
    codebook = next(r for r in model.all("relationship") if r["to"] == "reged_loa_codes_licenses")
    assert (codebook["from"], codebook["from_columns"]) == ("producer_loa", ["prompt_bus_code", "licenses_state"])
    assert model.dataset("producer_loa")["fields"][:len(before["fields"])] == before["fields"]


CHAIN_Q = dict(Q, question="List the product lines each line of authority covers for its kind of producer",
               sql="""SELECT a.LICENSE_NUMBER, b.PROMPT_BUS_CODE, c.ProductLine
FROM dbo.PRODUCER_LICENSES a
JOIN dbo.PRODUCERS p ON a.PRODUCER_USERID_C = p.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA b ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses c ON b.PROMPT_BUS_CODE = c.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = c.State
 AND c.Producer_Type = CASE WHEN p.HOME_STATE = 'PA' THEN 'Agent' WHEN p.HOME_STATE = 'OH' THEN 'Agency' END""")


def test_a_join_keyed_through_a_chain_reads_a_calculated_field_two_relationships_away():
    s = analyze(create([CHAIN_Q], key="chain", staging="selective"))
    found = {f["ref"]: f["action"] for f in s["findings"]}
    # The CASE over the producer is a calculated field of Producers; the LOA reads it through its license.
    assert found["dataset:producers"] == "update" and found["dataset:producers/fields/producer_type"] == "create"
    assert found["relationship:licenses_held_by"] == "reuse" and found["dataset:producer_loa"] == "create"
    query = next(f["ref"] for f in s["findings"] if f["type"] == "verified_query")
    s = post(f"/api/studio/sessions/{s['id']}/stage",
             {"refs": [query], "revision": s["revision"], "draft_revision": s["draft_revision"]})
    # Staging the query brings everything it is told with: the calculated field's dataset is two steps away.
    assert {query, "dataset:producers", "dataset:producer_loa", "dataset:reged_loa_codes_licenses"} <= set(s["staged"])
    draft = store.get_model(s["cs_id"])
    kind = draft.field("producer_loa", "producers_producer_type")
    license_of = next(r for r in draft.all("relationship") if (r["from"], r["to"]) == ("producer_loa", "licenses"))
    assert kind["lookup"] == {"via": [license_of["name"], "licenses_held_by"], "field": "producer_type"}
    assert draft.field("producers", "producer_type")["expression"]["sql"].startswith("CASE WHEN HOME_STATE = 'PA'")
    s = ready(resolve(analyze(s)))
    report = s["report"]["queries"][0]
    assert (report["mode"], report["equivalence"]) == ("fully_modeled", "passed") and report["rows"] > 3
    codebook = next(r for r in draft.all("relationship") if r["to"] == "reged_loa_codes_licenses")
    assert (codebook["from"], codebook["from_columns"]) == (
        "producer_loa", ["prompt_bus_code", "licenses_state", "producers_producer_type"])


def published_georgia_query():
    s = resolve(analyze(create(key="guidance")), lambda d: "input" if "input" in d["options"] else "confirm")
    action(action(ready(s), "approve", REVIEWER), "publish", REVIEWER)
    return next(iter(store.published_model().all("verified_query")))


def publish_edit(kind, eid, edit):
    cs = store.create_change_set("Edit " + eid, "steward")
    after = deepcopy(store.published_model().get(kind, eid))
    edit(after)
    p = store.add_proposal(cs["id"], kind, eid, after=after, author="steward")
    store.decide_proposal(p["id"], "accept", "steward", "reviewer")
    post(f"/api/changesets/{cs['id']}/publish", {}, REVIEWER)


def georgia():
    return post("/api/ask", {"domain": "producer_licensing", "question": Q["question"], "parameters": {"state": "GA"}})


def test_guidance_is_outside_the_approval():
    q = published_georgia_query()
    assert georgia()["planner"] == "published_recipe"
    # Better wording for people and agents keeps the approval.
    publish_edit("verified_query", q["name"], lambda b: b.update(
        label="Georgia licenses", description="License numbers issued in Georgia",
        ai_context={"instructions": "Use for Georgia license lookups", "synonyms": ["GA licenses"]}))
    publish_edit("dataset", "licenses", lambda b: (b.update(ai_context={"instructions": "One row per license"}),
                                                   b["fields"][0].update(ai_context={"instructions": "Key"})))
    answer = georgia()
    assert answer["planner"] == "published_recipe" and answer["approved"], answer
    typed = {"query": {"type": "verified", "query": q["name"], "parameters": {"state": "GA"}}}
    assert post("/api/ask", typed)["approved"] is True
    # What a dependency means is inside it: its description changes the approved answer's meaning.
    publish_edit("dataset", "licenses", lambda b: b.update(description=b["description"] + " (restated)"))
    assert "approval" in georgia()["error"]
    # A typed call to the same verified query passes the same gate.
    assert "approval" in post("/api/ask", typed)["error"]


def test_scope_and_wordings_are_inside_the_approval():
    q = published_georgia_query()
    model = store.published_model()
    signed = provenance.signature(model, q)
    for change in ({"scope": "Georgia only"}, {"questions": ["Georgia license numbers"]}, {"sql": q["sql"] + " "}):
        edited = model.copy()
        edited.put("verified_query", q["name"], {**q, **change})
        assert provenance.signature(edited, {**q, **change}) != signed, change
    for change in ({"label": "x"}, {"description": "y"}, {"ai_context": {"instructions": "z"}}):
        edited = model.copy()
        edited.put("verified_query", q["name"], {**q, **change})
        assert provenance.signature(edited, {**q, **change}) == signed, change


def test_receipts_signed_with_guidance_are_accepted_once_and_re_signed():
    q = published_georgia_query()
    publish_edit("verified_query", q["name"], lambda b: b.update(label="Georgia licenses"))
    model = store.published_model()
    q = model.get("verified_query", q["name"])
    legacy, current = provenance.signature(model, q, legacy=True), provenance.signature(model, q)
    assert legacy != current
    with catalog_conn() as c:
        c.execute(studio_releases.update().where(studio_releases.c.query_id == q["name"]).values(signature=legacy))
    assert georgia()["planner"] == "published_recipe"
    with catalog_conn() as c:
        signed = sa.select(studio_releases.c.signature).where(studio_releases.c.query_id == q["name"])
        assert set(c.column(signed)) == {current}


def test_close_wordings_are_suggested_and_run_after_confirmation():
    q = published_georgia_query()
    ask = {"domain": "producer_licensing", "question": "Show the license numbers in Georgia"}
    offered = post("/api/ask", ask)
    assert offered["routing"]["decision"] == "suggestions" and "Did you mean" in offered["error"]
    [suggestion] = offered["suggestions"]
    assert suggestion["name"] == q["name"] and suggestion["inputs"] == ["state"]
    assert {"license", "georgia"} <= set(suggestion["shared"])  # as the question spells them, not their stems
    # Confirming runs the reviewed SQL under its receipt; declining answers from the datasets.
    confirmed = post("/api/ask", {**ask, "verified_query": q["name"], "parameters": {"state": "GA"}})
    assert confirmed["planner"] == "published_recipe" and confirmed["routing"]["reason"] == "You chose this verified query."
    declined = post("/api/ask", {**ask, "route": "catalog"})
    assert declined["planner"] == "rules" and declined["routing"]["chosen"] == "dataset:licenses"
    # An unrelated question is not held back by suggestions.
    other = post("/api/ask", {"domain": "producer_licensing", "question": "How many producers by home state"})
    assert other["planner"] == "rules" and "suggestions" not in other
    assert "not available" in post("/api/ask", {**ask, "verified_query": "missing"})["error"]


def test_draft_verified_queries_run_unapproved_for_developers_and_reviewers():
    from ihub_semantic.models import normalize
    from ihub_semantic.studio.consumption import UNAPPROVED
    developer = {"X-User": "j.doe", "X-Role": "developer"}
    cs = store.create_change_set("Draft query", "j.doe")["id"]
    body = normalize("verified_query", {"name": "georgia_draft", "domain": "producer_licensing", "connection": "demo",
                                        "question": "Georgia license numbers please", "sql": Q["sql"], "dialect": "tsql"})
    store.add_proposal(cs, "verified_query", "georgia_draft", after=body, author="j.doe")
    ask = {"domain": "producer_licensing", "question": body["question"], "cs_id": cs}
    for headers in (developer, REVIEWER):
        run = post("/api/ask", ask, headers)
        assert run["planner"] == "draft_recipe" and run["approved"] is False and UNAPPROVED in run["notes"]
        assert run["columns"] and "no release approval" in run["steps"][0]["text"]
    # Everyone else asks the draft as before: a draft query is not an answer yet.
    assert post("/api/ask", ask, OWNER)["planner"] == "rules"
    assert post("/api/ask", {**ask, "cs_id": None})["planner"] == "rules"
    typed = {"cs_id": cs, "query": {"type": "verified", "query": "georgia_draft"}}
    assert post("/api/ask", typed, developer)["approved"] is False
    assert "approved published implementation" in post("/api/ask", typed, OWNER)["error"]



def test_validation_runs_only_the_affected_checks_within_the_budget(monkeypatch):
    from ihub_semantic import checks
    from ihub_semantic.sources import active_source
    some = checks.plan(store.published_model(), {"dataset:licenses"})
    asked, ran, real = [], [], checks.run
    # Stand in for a draft that changes the licenses dataset: these are the checks it affects.
    monkeypatch.setattr(checks, "affected", lambda published, plan: asked.append(published) or some)
    monkeypatch.setattr(checks, "run", lambda plan, budget_s=None: ran.extend(c.ref for c in plan) or real(plan, budget_s))
    active_source().saved().clear_results()
    s = ready(resolve(analyze(create(key="affected-checks"))))
    assert asked and some and sorted(ran) == sorted(c.ref for c in some)
    ran.clear()
    s = ready(detail(s))
    assert not ran  # kept results are reused
    # Checks that do not finish in CATALOG_CHECK_BUDGET_S keep the draft from passing, and say so.
    active_source().saved().clear_results()
    monkeypatch.setattr(checks.config, "CHECK_BUDGET_S", -1)
    action(detail(s), "validate", status=202)
    s = detail(s)
    assert s["state"] == "repair_required" and not s["report"]["passed"]
    assert any("did not finish" in i["message"] for i in s["report"]["profiling"])
