"""Pages show kept check results and run no whole-model checks; checks run on request and before publishing, within
their budget (docs/scale.md, B-1, B-2 and B-4)."""
import json

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_semantic import config, store
from ihub_semantic.runtime import run_examples
from ihub_semantic.sources import active_source
from ihub_semantic.validation import validate

DEV = {"X-User": "j.doe", "X-Role": "developer"}
REVIEWER = {"X-User": "r.kim", "X-Role": "reviewer"}
DOMAIN = "producer_licensing"


@pytest.fixture()
def client():
    with TestClient(app) as found:
        yield found


@pytest.fixture()
def sent():
    """Statements sent to the source from now on, once the schema of the reloaded demo source is read."""
    found = []
    active_source().refresh()
    engine = active_source().reader
    listener = lambda *a: found.append(a[2])  # noqa: E731
    sa.event.listen(engine, "before_cursor_execute", listener)
    yield found
    sa.event.remove(engine, "before_cursor_execute", listener)


def broken_key() -> str:
    """A change set that makes the licenses key non-unique, with its proposal accepted."""
    cs = store.create_change_set("Break the key", "j.doe")["id"]
    body = {**store.published_model().get("dataset", "licenses"), "primary_key": ["state"]}
    proposal = store.add_proposal(cs, "dataset", "licenses", after=body, author="j.doe")
    store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    return cs


def data_reads(statements):
    return [s for s in statements if f"LIMIT {config.CHECK_MAX_ROWS}" in s]


def test_pages_run_no_checks_and_say_what_is_pending(client, sent):
    cs = broken_key()
    health = client.get("/api/health").json()
    validation = client.get("/api/validate").json()
    review = client.get(f"/api/changesets/{cs}", headers=REVIEWER).json()
    assert not data_reads(sent) and len(sent) <= config.IMPLICIT_CHECKS
    assert health["checks"]["pending"] == health["checks"]["total"] > 0
    assert validation["checks"]["pending"] > 0 and not [i for i in validation["issues"] if i["check"] == "identity"]
    assert "dataset:licenses" in review["checks"]["required_pending"]
    assert all(row["pending"] and row["changed"] is None for row in review["impact"])


def test_checks_run_on_request_and_pages_then_show_their_results(client):
    model = store.published_model()
    ran = client.post("/api/checks/run", json={}).json()
    assert ran["pending"] == [] and ran["checks"]["pending"] == 0
    assert client.get("/api/health").json()["checks"]["pending"] == 0
    issues = client.get("/api/validate").json()["issues"]
    key = lambda i: (i["element"], i["level"], i["message"])  # noqa: E731
    assert sorted(map(key, issues)) == sorted(map(key, validate(model)))  # the whole-model validation, kept
    kept = {r["id"]: r["passed"] for r in client.get("/api/examples", params={"domain": DOMAIN}).json()}
    assert kept == {r["id"]: r["passed"] for r in run_examples(model, DOMAIN)}


def test_an_elements_page_runs_its_own_cheap_checks(client, sent, monkeypatch):
    cs = broken_key()
    monkeypatch.setattr(config, "IMPLICIT_CHECKS", 0)
    held = client.get("/api/validate", params={"cs": cs, "ref": "dataset:licenses"}).json()
    assert held["checks"]["pending"] > 0 and not data_reads(sent)
    monkeypatch.setattr(config, "IMPLICIT_CHECKS", 8)
    found = client.get("/api/validate", params={"cs": cs, "ref": "dataset:licenses"}).json()
    # The dataset's own checks come first; its relationships' follow while they fit in the statements allowed.
    assert "dataset:licenses" not in found["checks"]["pending_refs"] and 0 < len(data_reads(sent)) <= 8
    assert any(i["element"] == "dataset:licenses" and "not unique" in i["message"] for i in found["issues"])


def test_publishing_runs_the_checks_the_change_affects(client):
    cs = broken_key()
    r = client.post(f"/api/changesets/{cs}/publish", headers=REVIEWER, json={})
    assert r.status_code == 400 and any("not unique" in e["message"] for e in r.json()["errors"])
    review = client.get(f"/api/changesets/{cs}", headers=REVIEWER).json()["checks"]
    assert review["required"] and review["required_pending"] == []
    assert review["pending"] > 0  # checks the change does not affect were not run


def test_checks_left_unfinished_block_publishing_unless_waived(client, monkeypatch):
    cs = store.create_change_set("Relabel", "j.doe")["id"]
    body = {**store.published_model().get("dataset", "licenses"), "label": "Licences"}
    proposal = store.add_proposal(cs, "dataset", "licenses", after=body, author="j.doe")
    store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
    monkeypatch.setattr(config, "CHECK_BUDGET_S", -1)  # no time to run anything
    r = client.post(f"/api/changesets/{cs}/publish", headers=REVIEWER, json={})
    assert r.status_code == 400 and "dataset:licenses" in r.json()["pending_checks"]
    r = client.post(f"/api/changesets/{cs}/publish", headers=REVIEWER, json={"waiver": "checked by hand"})
    assert r.status_code == 200


def test_tests_show_kept_results_and_run_on_request(client):
    pending = client.get("/api/examples", params={"domain": DOMAIN}).json()
    assert pending and all(t["pending"] and t["passed"] is None for t in pending)
    ran = client.post("/api/examples/run", json={"domain": DOMAIN}).json()
    assert len(ran) == len(pending) and all(isinstance(t["passed"], bool) and t["checked_at"] for t in ran)
    assert client.get("/api/examples", params={"domain": DOMAIN}).json() == ran
    one = client.get("/api/examples", params={"dataset": "licenses"}).json()
    assert one and {t["id"] for t in one} <= {t["id"] for t in ran}


def test_a_run_streams_each_check_as_a_step(client):
    with client.stream("POST", "/api/checks/run", json={"ref": "dataset:licenses"},
                       headers={**DEV, "Accept": "text/event-stream"}) as r:
        frames = [f for f in r.iter_text() if f.strip()]
    events = [line for f in "".join(frames).split("\n\n") for line in f.split("\n") if line.startswith("event:")]
    steps = [json.loads(f.split("data: ", 1)[1]) for f in "".join(frames).split("\n\n") if "event: progress" in f]
    assert "event: result" in events
    assert any(s["label"] == "Check dataset:licenses" and s["state"] == "done" for s in steps)


def test_a_run_starts_with_the_checks_that_have_no_result(client, monkeypatch):
    from ihub_semantic import checks
    client.post("/api/checks/run", json={"ref": "dataset:licenses"})
    kept = {c.ref for c in checks.plan(store.published_model(), {"dataset:licenses"})}
    order, real = [], checks.run
    monkeypatch.setattr(checks, "run", lambda plan, budget_s=None: order.extend(c.ref for c in plan) or real(plan, budget_s))
    client.post("/api/checks/run", json={})
    assert len(order) > len(kept) and set(order[-len(kept):]) == kept  # the results kept last are refreshed last


def test_a_change_sets_affected_checks_run_on_request(client):
    cs = broken_key()
    client.post("/api/checks/run", json={"cs_id": cs, "affected": True})
    review = client.get(f"/api/changesets/{cs}", headers=REVIEWER).json()
    assert review["checks"]["required"] and review["checks"]["required_pending"] == []
    affected = {r[5:] for r in review["checks"]["required"] if r.startswith("test:")}
    assert affected and all(not row["pending"] for row in review["impact"] if row["id"] in affected)


def test_validation_issues_come_a_page_at_a_time_errors_first(client, monkeypatch):
    from catalog_api import checking
    found = [{"level": level, "element": f"dataset:licenses/fields/f{n}", "message": f"{level} {n}", "check": "schema"}
             for n, level in enumerate(["warning", "info", "error"] * 150)]
    monkeypatch.setattr(checking, "validate_structure", lambda model: [dict(i) for i in found])
    first = client.get("/api/validate").json()
    assert len(first["issues"]) == checking.ISSUES_PAGE and {i["level"] for i in first["issues"]} == {"error"}
    assert first["issue_counts"] == {"error": 150, "warning": 150, "info": 150, "total": 450, "matching": 450}
    assert [i["message"] for i in first["issues"][:2]] == ["error 2", "error 5"]  # in the order found
    later = client.get("/api/validate", params={"offset": 100, "limit": 100}).json()["issues"]
    assert [i["level"] for i in later] == ["error"] * 50 + ["warning"] * 50
    warnings = client.get("/api/validate", params={"level": "warning", "limit": 500}).json()
    assert len(warnings["issues"]) == 150 and warnings["issue_counts"]["matching"] == 150
    assert client.get("/api/validate", params={"limit": checking.ISSUES_MAX + 1}).status_code == 422
    cs = store.create_change_set("Many issues", "j.doe")["id"]
    review = client.get(f"/api/changesets/{cs}", headers=REVIEWER).json()
    assert len(review["validation"]) == checking.ISSUES_PAGE and review["validation_counts"]["error"] == 150
    refused = client.post(f"/api/changesets/{cs}/publish", json={}, headers=REVIEWER).json()
    assert len(refused["errors"]) == checking.ISSUES_PAGE and refused["error_count"] == 150


def test_structural_validation_is_kept_until_the_model_or_the_saved_schema_changes(client, monkeypatch):
    from catalog_api import checking
    calls, real = [], checking._validate_structure
    monkeypatch.setattr(checking, "_validate_structure", lambda model: calls.append(1) or real(model))
    checking._structures.clear()
    client.get("/api/validate"), client.get("/api/health"), client.get("/api/validate")
    assert len(calls) == 1
    cs = store.create_change_set("Edit", "j.doe")["id"]
    body = store.get_model(cs).dataset("licenses")
    store.add_proposal(cs, "dataset", "licenses", after={**body, "label": "Licences"}, author="j.doe")
    client.get("/api/validate", params={"cs": cs}), client.get("/api/health", params={"cs": cs})
    assert len(calls) == 2
    first = client.get("/api/validate").json()["issues"]
    first and first[0].update(message="changed by a caller")
    assert client.get("/api/validate").json()["issues"] != first or not first
    active_source().saved().generation += 1  # as a schema refresh does
    client.get("/api/validate")
    assert len(calls) == 3
