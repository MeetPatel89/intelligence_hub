"""Entra token connections and authoring from an empty Azure SQL workspace."""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from ihub_semantic import azure_auth
from ihub_semantic.sources import AzureSqlSource, QueryRejected

from ihub_semantic.config import PATHS

ROOT = PATHS.home


@pytest.mark.parametrize("profile_line, expected_profile, expected_vendor", [
    ("", "blank", "azure-sql"),
    ("CATALOG_PROFILE", "blank", "azure-sql"),
    ("CATALOG_PROFILE=", "blank", "azure-sql"),
    ('CATALOG_PROFILE="   "', "blank", "azure-sql"),
    ("CATALOG_PROFILE=blank", "blank", "azure-sql"),
    ("CATALOG_PROFILE=licensing", "licensing", "sqlite"),
    ("CATALOG_PROFILE=clinvar", "clinvar", "sqlite"),
])
def test_profile_defaults_to_blank(tmp_path, profile_line, expected_profile, expected_vendor):
    (tmp_path / ".env").write_text(profile_line + "\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("CATALOG_")}
    env["CATALOG_HOME"] = str(tmp_path)
    script = (
        "import json; from ihub_semantic import config as c; "
        "print(json.dumps([c.PROFILE, c.VENDOR, str(c.CATALOG_DB)]))"
    )
    result = subprocess.run([sys.executable, "-c", script], env=env,
                            check=True, capture_output=True, text=True)
    profile, vendor, catalog = json.loads(result.stdout)
    assert (profile, vendor) == (expected_profile, expected_vendor)
    directory = tmp_path / "data"
    if expected_profile != "licensing":
        directory /= expected_profile
    assert Path(catalog) == directory / "catalog.db"


def test_empty_profile_starts_empty_authoring_workspace(tmp_path):
    env = dict(os.environ, CATALOG_PROFILE="", CATALOG_SOURCE="azure-sql",
               CATALOG_DATA_DIR=str(tmp_path), CATALOG_STORE="sqlite")
    script = """
from fastapi.testclient import TestClient
from catalog_api.app import app
from ihub_semantic import config
from ihub_semantic.sources import AzureSqlSource

def unexpected_connection(*args, **kwargs):
    raise AssertionError("Starting the blank UI must not connect to or seed the SQL source")

AzureSqlSource.make_engine = unexpected_connection
with TestClient(app) as client:
    status = client.get('/api/status').json()
    assert status['profile'] == 'blank' and status['version'] == 0
    assert status['workbench_samples'] == [
        {'name': 'Custom query', 'dialect': 'tsql', 'question': '', 'sql': ''}]
    assert all(not items for items in client.get('/api/model').json()['elements'].values())
    response = client.post('/api/edit', json={
        'kind': 'domain', 'element_id': 'my_catalog',
        'after': {'name': 'my_catalog', 'label': 'My catalog', 'description': '',
                  'owners': {'business': [], 'developer': [], 'reviewer': []},
                  }})
    assert response.status_code == 200, response.text
    cs_id = response.json()['change_set_id']
with TestClient(app) as client:
    assert client.get('/api/status').json()['version'] == 0
    assert client.get('/api/model', params={'cs': cs_id}).json()['elements']['domain']
assert config.CATALOG_DB.exists()
assert not config.SOURCE_DB.exists()
"""
    subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT,
                   check=True, capture_output=True, text=True, timeout=30)


def test_dotenv_loads_from_repository_root_and_preserves_exports(tmp_path):
    (tmp_path / ".env").write_text(
        'CATALOG_PROFILE=blank\nCATALOG_SOURCE=azure-sql\nCATALOG_SOURCE_SCHEMA=dbo\n'
        'CATALOG_AZURE_DATABASE="Database with spaces"\n'
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("CATALOG_")}
    env["CATALOG_SOURCE_SCHEMA"] = "custom_schema"
    env["CATALOG_HOME"] = str(tmp_path)
    script = (
        "import json, os; from ihub_semantic import config as settings; "
        "print(json.dumps([settings.PROFILE, settings.VENDOR, settings.SOURCE_SCHEMA, "
        "os.environ['CATALOG_AZURE_DATABASE']]))"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=elsewhere, env=env,
                            check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == ["blank", "azure-sql", "custom_schema", "Database with spaces"]


@pytest.mark.parametrize("device_code", [False, True])
def test_login_uses_tenant_and_sql_scope(monkeypatch, device_code):
    # A developer .env may select browser sign-in; this test covers the CLI flow.
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "cli")
    monkeypatch.setenv("CATALOG_AZURE_TENANT_ID", "test-tenant")
    monkeypatch.setattr(azure_auth.shutil, "which", lambda _: "/local/bin/az")
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(azure_auth.subprocess, "run", run)
    azure_auth.login(device_code=device_code)
    command = run.call_args.args[0]
    arguments = ["login", "--allow-no-subscriptions", "--scope", azure_auth.SQL_SCOPE,
                 "--tenant", "test-tenant"] + (["--use-device-code"] if device_code else [])
    # The launcher wraps az.cmd in cmd.exe on Windows and runs the resolved az elsewhere.
    assert command == azure_auth._cli_command(arguments)
    assert command[-len(arguments):] == arguments
    run.return_value.returncode = 1
    with pytest.raises(ValueError, match="sign-in failed"):
        azure_auth.login()


def test_new_connections_obtain_current_token(monkeypatch):
    from azure import identity
    import pyodbc

    # Keep the connection string independent of the ODBC drivers installed on this host.
    monkeypatch.setattr(pyodbc, "drivers", lambda: ["ODBC Driver 18 for SQL Server"])
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "cli")
    monkeypatch.setenv("CATALOG_AZURE_TENANT_ID", "test-tenant")
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:test.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "test;name}quoted")
    # A legacy DSN must have no effect in CLI mode.
    monkeypatch.setenv("CATALOG_SOURCE_DSN", "UID=unexpected;PWD=unexpected")
    credential = Mock()
    credential.get_token.side_effect = [SimpleNamespace(token="first"), SimpleNamespace(token="renewed")]
    factory = Mock(return_value=credential)
    monkeypatch.setattr(identity, "AzureCliCredential", factory)
    engine = AzureSqlSource("blank", "dbo").make_engine(write=False)
    try:
        factory.assert_called_once_with(tenant_id="test-tenant")
        connection_string = engine.url.query["odbc_connect"]
        assert "Database={test;name}}quoted}" in connection_string
        assert "Authentication=" not in connection_string
        assert "Trusted_Connection=" not in connection_string
        assert "UID=" not in connection_string and "PWD=" not in connection_string
        for expected in ("first", "renewed"):
            params = {}
            engine.dialect.dispatch.do_connect(engine.dialect, None, [connection_string], params)
            packed = params["attrs_before"][azure_auth.SQL_COPT_SS_ACCESS_TOKEN]
            assert struct.unpack("<I", packed[:4])[0] == len(packed[4:])
            assert packed[4:].decode("utf-16-le") == expected
        assert credential.get_token.call_args_list == [call(azure_auth.SQL_SCOPE), call(azure_auth.SQL_SCOPE)]
    finally:
        engine.dispose()


def test_token_error_explains_sign_in_without_exposing_token():
    from azure.core.exceptions import ClientAuthenticationError

    credential = Mock()
    credential.get_token.side_effect = ClientAuthenticationError("sensitive-provider-detail")
    with pytest.raises(ValueError, match="login --device-code") as error:
        azure_auth.token_attributes(credential)
    assert "sensitive-provider-detail" not in str(error.value)


def test_blank_schema_is_preserved_and_other_schemas_rejected():
    source = AzureSqlSource("blank", "producer_data")
    native, params = source.render("SELECT TOP 3 k.PRODUCER_USERID_C FROM producer_data.PRODUCER_KEY AS k", dialect="tsql")
    assert "producer_data.PRODUCER_KEY" in native and "clinvar_sample" not in native
    assert params == ()
    for sql in ("SELECT * FROM dbo.PRODUCER_KEY", "SELECT * FROM another_db.producer_data.PRODUCER_KEY",
                "SELECT * INTO producer_data.copy FROM producer_data.PRODUCER_KEY"):
        with pytest.raises(QueryRejected):
            source.query(sql, dialect="tsql")


def check_blank_api():
    from fastapi.testclient import TestClient
    from catalog_api.app import app

    with TestClient(app) as client:
        def post(path, body):
            response = client.post(path, json=body, headers={"X-User": "r.kim", "X-Role": "reviewer"})
            assert response.status_code == 200, response.text
            return response.json()

        status = client.get("/api/status").json()
        assert status["profile"] == "blank" and status["schema"] == "dbo"
        assert status["version"] == 0
        assert status["workbench_samples"] == [{"name": "Custom query", "dialect": "tsql", "question": "", "sql": ""}]
        assert all(not elements for elements in client.get("/api/model").json()["elements"].values())
        query = {"dialect": "tsql", "sql": "SELECT PRODUCER_IND_ID, COUNT(*) AS n FROM dbo.PRODUCER_KEY GROUP BY PRODUCER_IND_ID ORDER BY PRODUCER_IND_ID"}
        assert post("/api/extract/run", query)["rows"] == [[1001, 1000], [1002, 100]]
        page = client.get("/api/technical/tables").json()
        schema = page["tables"]
        assert len(schema) == page["total"] == 7
        assert all(t["dataset"] is None for t in schema)
        # Counts come from sys.partitions statistics, which a freshly loaded table reports exactly.
        assert all(t["row_count_estimated"] for t in schema)
        assert next(t["row_count"] for t in schema if t["name"] == "PRODUCER_KEY") == 1100
        assert client.get("/api/technical/tables/PRODUCER_KEY/sample").status_code == 200
        assert post("/api/technical/profile", {"table": "PRODUCER_KEY", "column": "PRODUCER_IND_ID"})["distinct"] == 2
        domain = {"name": "my_producers", "label": "My producers", "description": "Created through authoring",
                  "owners": {"business": [], "developer": [], "reviewer": []}}
        edited = post("/api/edit", {"kind": "domain", "element_id": domain["name"], "after": domain})
        cs = edited["change_set_id"]
        sql = ("SELECT k.PRODUCER_USERID_C, k.PRODUCER_IND_ID, "
               "CASE k.PRODUCER_IND_ID WHEN 1001 THEN 'Agent' WHEN 1002 THEN 'Agency' END AS producer_type "
               "FROM dbo.PRODUCER_KEY AS k")
        body = {"cs_id": cs, "domain": domain["name"], "sql": sql, "dialect": "tsql", "question": "Producer types"}
        first = post("/api/extract", body)
        assert not first["errors"]
        onboard = next(f["options"][0] for f in first["findings"] if f["kind"] == "dataset" and f["options"])
        post("/api/extract/apply", {"cs_id": cs, "draft_revision": first["draft_revision"], "choices": [{"option": onboard}]})
        second = post("/api/extract", body)
        assert any(f["kind"] == "values" and f["options"] for f in second["findings"])
        save = next(f["options"] for f in second["findings"] if f["kind"] == "save")
        assert [o["label"] for o in save] == ["Save as a draft verified query"]
        review = client.get(f"/api/changesets/{cs}").json()
        assert not [issue for issue in review["validation"] if issue["level"] == "error"]
        for proposal in review["proposals"]:
            post(f"/api/proposals/{proposal['id']}/decide", {"decision": "accept"})
        assert post(f"/api/changesets/{cs}/publish", {})["version"] == 1
        assert client.get("/api/model").json()["elements"]["dataset"]
        post("/api/admin/reset", {})
        assert all(not elements for elements in client.get("/api/model").json()["elements"].values())
        assert post("/api/extract/run", query)["rows"] == [[1001, 1000], [1002, 100]]
        assert client.get("/api/technical/tables").json()["tables"] == schema


def test_blank_workspace_api(tmp_path):
    dsn = os.environ.get("CATALOG_TEST_BLANK_DSN")
    if not dsn:
        pytest.skip("Set CATALOG_TEST_BLANK_DSN to a database with the seven baseline producer tables")
    env = dict(os.environ, CATALOG_PROFILE="blank", CATALOG_SOURCE="azure-sql", CATALOG_AZURE_AUTH="dsn",
               CATALOG_SOURCE_DSN=dsn, CATALOG_SOURCE_SCHEMA="dbo", CATALOG_DATA_DIR=str(tmp_path),
               CATALOG_STORE="sqlite")
    subprocess.run([sys.executable, __file__], env=env, cwd=ROOT, check=True, timeout=180)
    check = subprocess.run([sys.executable, "-m", "catalog_api.cli", "check-source"], env=env, cwd=ROOT,
                           check=True, capture_output=True, text=True, timeout=30)
    assert json.loads(check.stdout)["columns"] == ["database_name", "database_user", "login_name"]
    assert (tmp_path / "blank" / "catalog.db").exists()


if __name__ == "__main__":
    check_blank_api()
    print(json.dumps({"status": "passed", "profile": "blank"}))
