"""A blocked Azure source leaves local authoring available and reports recovery steps."""

import os
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import OperationalError

from catalog_api.app import app
from ihub_semantic import technical


@pytest.mark.parametrize("missing_module, expected", [
    ("azure.identity", "Install Entra support"),
    ("pyodbc", "Install the Azure SQL driver"),
    ("", "Could not obtain an Azure SQL token"),
])
def test_blocked_azure_source_keeps_local_authoring_available(tmp_path, missing_module, expected):
    env = {key: value for key, value in os.environ.items() if not key.startswith("CATALOG_")}
    env.update(CATALOG_HOME=str(tmp_path), CATALOG_PROFILE="blank", CATALOG_SOURCE="azure-sql",
               CATALOG_AZURE_AUTH="cli", CATALOG_AZURE_SERVER="test.database.windows.net",
               CATALOG_AZURE_DATABASE="test", CATALOG_AZURE_TENANT_ID="test-tenant")
    script = """
import builtins
import sys
from unittest.mock import Mock

from azure import identity
from azure.core.exceptions import ClientAuthenticationError
from fastapi.testclient import TestClient
import pyodbc
from catalog_api.app import app

missing, expected = sys.argv[1:]
# Host ODBC drivers must not decide which readiness error is reported.
pyodbc.drivers = lambda: ['ODBC Driver 18 for SQL Server']
credential = Mock()
credential.get_token.side_effect = ClientAuthenticationError('private-provider-detail')
identity.AzureCliCredential = Mock(return_value=credential)
original_import = builtins.__import__

def import_with_missing_dependency(name, *args, **kwargs):
    if missing and name == missing:
        raise ModuleNotFoundError(name)
    return original_import(name, *args, **kwargs)

builtins.__import__ = import_with_missing_dependency
with TestClient(app) as client:
    status = client.get('/api/status')
    assert status.status_code == 200, status.text
    assert status.json()['profile'] == 'blank'
    for response in (
        client.get('/api/technical/tables'),
        client.post('/api/extract/run', json={'sql': 'SELECT 1', 'dialect': 'tsql'}),
    ):
        assert response.status_code == 400, response.text
        assert expected in response.json()['detail'], response.text
        assert 'private-provider-detail' not in response.text
    edit = client.post('/api/edit', json={
        'kind': 'domain', 'element_id': 'new_domain',
        'after': {'name': 'new_domain', 'label': 'New domain',
                  'owners': {'business': [], 'developer': [], 'reviewer': []}}})
    assert edit.status_code == 200, edit.text
    model = client.get('/api/model', params={'cs': edit.json()['change_set_id']})
    assert model.status_code == 200, model.text
    assert 'new_domain' in model.json()['elements']['domain']
"""
    subprocess.run([sys.executable, "-c", script, missing_module, expected], env=env,
                   check=True, capture_output=True, text=True, timeout=30)


def test_source_discovery_failure_returns_recovery_steps_and_can_retry(monkeypatch):
    def unavailable(*_, **__):
        raise OperationalError("private-query", {"password": "private-password"},
                               RuntimeError("private-driver-detail"))

    monkeypatch.setattr(technical, "table_page", unavailable)
    with TestClient(app) as client:
        response = client.get("/api/technical/tables")
        assert response.status_code == 503
        assert "catalog login" in response.json()["detail"]
        assert "private-" not in response.text
        assert client.get("/api/model").status_code == 200
        empty = {"tables": [], "total": 0, "offset": 0, "limit": 50, "published_count": 0, "draft_count": 0}
        monkeypatch.setattr(technical, "table_page", lambda *_, **__: empty)
        # The listing adds how many more datasets the catalog has room for, which no source is asked for.
        again = client.get("/api/technical/tables").json()
        assert again.pop("room") > 0 and again == empty
