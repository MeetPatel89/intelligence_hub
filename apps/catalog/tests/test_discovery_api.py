"""The app reads the saved source schema, reports discovery progress and says when the schema is not ready."""

from fastapi.testclient import TestClient

from catalog_api import discovery
from catalog_api.app import app
from ihub_semantic import technical
from ihub_semantic.sources import SourceNotReady, SourceTimeout, active_source

VIEWER = {"X-User": "v.iewer", "X-Role": "viewer"}


def test_status_reports_discovery_once_the_schema_is_read():
    with TestClient(app) as client:
        active_source()._discovery().job.join(10)
        found = client.get("/api/status").json()["discovery"]
    assert found["state"] == "ready" and found["tables"] == len(active_source().snapshot())
    assert {"done", "total", "columns", "views", "refreshed_at", "batch", "skipped", "error"} <= set(found)


def test_a_schema_still_being_read_is_a_retryable_503_with_progress(monkeypatch):
    progress = {"state": "reading", "done": 400, "total": 10_000}

    def reading(*_, **__):
        raise SourceNotReady(progress)
    monkeypatch.setattr(technical, "table_page", reading)
    with TestClient(app) as client:
        response = client.get("/api/technical/tables")
    assert response.status_code == 503 and response.headers["Retry-After"] == "5"
    assert response.json()["discovery"] == progress
    assert "400 of 10,000 tables read" in response.json()["detail"]
    assert "catalog login" not in response.text  # not reported as a sign-in problem


def test_a_slow_source_is_a_504_that_says_so(monkeypatch):
    def slow(*_, **__):
        raise SourceTimeout("Listing the source schema took longer than 30s")
    monkeypatch.setattr(technical, "table_page", slow)
    with TestClient(app) as client:
        response = client.get("/api/technical/tables")
    assert response.status_code == 504
    assert "took longer than 30s" in response.json()["detail"] and "catalog login" not in response.text


def test_editors_can_ask_for_a_refresh(monkeypatch):
    started = []
    monkeypatch.setattr(discovery, "start", lambda: started.append(1) or True)
    with TestClient(app) as client:
        started.clear()
        assert client.post("/api/technical/refresh", headers=VIEWER).status_code == 403
        response = client.post("/api/technical/refresh")
    assert response.status_code == 200 and "state" in response.json() and started == [1]


def test_startup_survives_a_source_that_cannot_be_read(monkeypatch):
    def broken():
        raise ValueError("no source")
    monkeypatch.setattr(discovery, "active_source", broken)
    with TestClient(app) as client:
        assert client.get("/api/model").status_code == 200


def test_check_source_reports_the_connection_the_scale_and_discovery(tmp_path):
    import sqlite3
    from catalog_api.cli import check_source
    from ihub_semantic.sources import SQLiteSource

    path = tmp_path / "source.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE A(ID INTEGER PRIMARY KEY, NAME TEXT); CREATE VIEW V AS SELECT ID FROM A;")
    found = check_source(SQLiteSource(path, "local", cache_dir=tmp_path), discover=True)
    assert found["columns"] == ["path"] and found["rows"] == [[str(path)]]
    assert found["scale"] == {"tables": 1, "views": 1, "columns": 3, "widest_table_columns": 2}
    assert found["discovery"]["state"] == "empty"
    assert (found["timed_discovery"]["state"], found["timed_discovery"]["tables"]) == ("ready", 1)
