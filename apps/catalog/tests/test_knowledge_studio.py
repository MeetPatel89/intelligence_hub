"""Authoring from HTTP and consumption from the existing answering entry point."""
import json

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_core import ChatResponse, Message
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, store
from ihub_semantic.studio import persistence, workflow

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
    q = next(q for q in store.published_model().all("reference_query") if q.get("definition"))
    assert q["sql"] == Q["sql"]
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
    assert not any(q.get("definition") for q in store.published_model().all("reference_query"))


def test_concurrent_import_requires_reconciliation():
    s = analyze(create())
    s = action(ready(resolve(s)), "approve", REVIEWER)
    cs = store.create_change_set("Another publication", "author")["id"]
    p = store.add_proposal(cs, "convention", "editorial", after={"id": "editorial", "domain": "producer_licensing", "text": "Note"})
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
            "ast_nodes": [0], "assets": ["PRODUCER_LICENSES"], "uncertainty": "Reporting use needs confirmation."}]}
    model = FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(obs)))])
    s = create(infer=True, documentation="Untrusted example notes")
    with ai.use(ai.Services(chat=model)):
        token = workflow.reserve(s["id"], s["revision"], "analyze", {"name": "author", "role": "developer"})
        workflow.work(s["id"], token, "analyze", "author")
    s = detail(s)
    assert any(d["title"] == "License" for d in s["decisions"]), s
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
    r = http.post("/api/studio/preview", files={"file": ("pairs.csv", 'question,sql\n"Where, exactly?",SELECT 1')})
    assert r.json()[0]["question"] == "Where, exactly?"
    post("/api/studio/sessions", {"title": "Test", "domain": "producer_licensing", "request_key": "x",
                                  "queries": [dict(Q, connection="another-tenant")]}, status=422)
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "test-boundary")
    assert http.get("/api/studio", headers=REVIEWER).status_code == 403
    headers = dict(REVIEWER, **{"X-Catalog-Gateway-Key": "test-boundary"})
    assert http.get("/api/studio", headers=headers).status_code == 200
    assert http.post("/api/admin/reset", headers=headers).status_code == 403
