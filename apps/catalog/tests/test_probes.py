"""Where the server listens, and the two routes whatever runs it asks: is the process up, can it serve."""
import logging

from fastapi.testclient import TestClient
import pytest

from catalog_api import cli
from catalog_api.app import app


def test_probes_answer_without_an_identity(monkeypatch):
    http = TestClient(app)
    # A managed workspace refuses every API request that carries no verified identity: a probe carries none.
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    monkeypatch.setenv("CATALOG_GATEWAY_KEY", "test-boundary")
    assert http.get("/api/status").status_code == 403
    assert (http.get("/healthz").status_code, http.get("/healthz").json()) == (200, {"status": "ok"})
    assert (http.get("/readyz").status_code, http.get("/readyz").json()) == (200, {"status": "ready"})


def test_readiness_fails_without_details_when_the_store_does_not_answer(monkeypatch):
    def unreachable():
        raise RuntimeError("could not connect to server: password=not-for-callers")

    monkeypatch.setattr("catalog_api.app.store.published_version", unreachable)
    http = TestClient(app)
    told = http.get("/readyz")
    assert told.status_code == 503 and told.json() == {"status": "unavailable"}
    assert "not-for-callers" not in told.text
    # The process itself is still up: restarting it would not bring the store back.
    assert http.get("/healthz").status_code == 200


def test_answered_probes_stay_out_of_the_access_log():
    def logged(path, status):
        # The record Uvicorn writes for one request: client, method, path with its query, HTTP version, status.
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, '%s - "%s %s HTTP/%s" %d',
                                   ("10.0.0.7:5122", "GET", path, "1.1", status), None)
        return logging.getLogger("uvicorn.access").filter(record)

    assert not logged("/healthz", 200) and not logged("/readyz", 200) and not logged("/readyz?verbose=1", 200)
    assert logged("/readyz", 503)  # a failing probe is what an operator looks for
    assert logged("/api/status", 200) and logged("/", 200) and logged("/healthz/more", 200)


@pytest.mark.parametrize("arguments, host, port", [
    ([], "127.0.0.1", 8000),  # as before: this machine only
    (["serve"], "127.0.0.1", 8000),
    (["serve", "--host", "0.0.0.0", "--port", "8123"], "0.0.0.0", 8123),
    (["--port", "9000"], "127.0.0.1", 9000),  # `catalog` alone serves, and takes the same options
])
def test_serve_listens_where_it_is_told(monkeypatch, capsys, arguments, host, port):
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(app=app, **options))
    monkeypatch.setattr("sys.argv", ["catalog", *arguments])
    monkeypatch.delenv("CATALOG_IDENTITY_MODE", raising=False)
    cli.main()
    assert started == {"app": "catalog_api.app:app", "host": host, "port": port, "reload": False}
    # Persona sign-in trusts every caller, so listening beyond this machine with it is said aloud.
    warned = "anyone who can reach port" in capsys.readouterr().err
    assert warned == (host != "127.0.0.1")


def test_serve_does_not_warn_behind_a_gateway(monkeypatch, capsys):
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    monkeypatch.setattr("sys.argv", ["catalog", "serve", "--host", "0.0.0.0"])
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    cli.main()
    assert capsys.readouterr().err == ""


def test_a_port_that_is_not_a_number_is_refused(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["catalog", "serve", "--port", "http"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2 and "--port" in capsys.readouterr().err
