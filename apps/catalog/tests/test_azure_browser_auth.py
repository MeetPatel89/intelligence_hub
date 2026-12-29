"""Tests for Azure SQL browser MFA, Windows CLI launch, and ODBC driver selection."""

from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from ihub_semantic import azure_auth
from ihub_semantic.sources import AzureSqlSource


def test_windows_cli_launcher_uses_cmd_wrapper(monkeypatch):
    monkeypatch.setattr(azure_auth.shutil, "which", lambda name: f"C:\\Azure CLI\\{name}")
    assert azure_auth._cli_command(["login", "--use-device-code"], windows=True) == [
        "cmd.exe", "/d", "/c", "call", "C:\\Azure CLI\\az.cmd", "login", "--use-device-code",
    ]


@pytest.mark.parametrize("drivers, expected", [
    (["ODBC Driver 17 for SQL Server"], "Driver={ODBC Driver 17 for SQL Server};"),
    (["ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"],
     "Driver={ODBC Driver 18 for SQL Server};"),
])
def test_cli_connection_uses_installed_sql_driver(monkeypatch, drivers, expected):
    import pyodbc

    monkeypatch.setattr(pyodbc, "drivers", lambda: drivers)
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:test.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "test")
    assert azure_auth.cli_connection_string().startswith(expected)


def test_cli_connection_reports_missing_sql_driver(monkeypatch):
    import pyodbc

    monkeypatch.setattr(pyodbc, "drivers", lambda: [])
    with pytest.raises(ValueError, match="ODBC Driver 17 or 18"):
        azure_auth.cli_connection_string()


def test_a_driver_module_that_cannot_load_says_which_part_is_missing(monkeypatch):
    import builtins

    found = builtins.__import__

    def without(reason):
        def find(name, *args, **kwargs):
            if name == "pyodbc":
                raise reason
            return found(name, *args, **kwargs)
        return find

    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:test.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "test")
    # The package is not installed: a checkout synced without it.
    monkeypatch.setattr(builtins, "__import__", without(ModuleNotFoundError("No module named 'pyodbc'")))
    with pytest.raises(ValueError, match="uv sync --package catalog-app --extra azure-sql"):
        azure_auth.cli_connection_string()
    # It is installed and the library it is linked with is not there: an image built without the ODBC driver.
    # Told to sync, someone would install what is installed already.
    library = "libodbc.so.2: cannot open shared object file: No such file or directory"
    monkeypatch.setattr(builtins, "__import__", without(ImportError(library)))
    with pytest.raises(ValueError, match="built without the ODBC driver") as refused:
        azure_auth.cli_connection_string()
    assert "MICROSOFT_PACKAGES=none" in str(refused.value) and "uv sync" not in str(refused.value)
    assert library not in str(refused.value)  # what the system said is not repeated


def test_browser_connections_reuse_credential_without_cli(monkeypatch, tmp_path):
    from azure import identity
    import pyodbc

    azure_auth._browser_credential.cache_clear()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "browser")
    monkeypatch.setenv("CATALOG_AZURE_TENANT_ID", "test-tenant")
    monkeypatch.setenv("CATALOG_AZURE_CLIENT_ID", "test-public-client")
    monkeypatch.setenv("CATALOG_AZURE_REDIRECT_URI", "http://localhost:8400")
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:test.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "test")
    monkeypatch.setattr(pyodbc, "drivers", lambda: ["ODBC Driver 17 for SQL Server"])
    cli = Mock(side_effect=AssertionError("Browser auth must not use Azure CLI"))
    monkeypatch.setattr(identity, "AzureCliCredential", cli)
    monkeypatch.setattr(azure_auth.subprocess, "run", cli)
    credential = Mock()
    credential.authenticate.return_value.serialize.return_value = '{"fixture": "record"}'
    credential.get_token.side_effect = [SimpleNamespace(token="browser-first"), SimpleNamespace(token="browser-renewed")]
    factory = Mock(return_value=credential)
    monkeypatch.setattr(identity, "InteractiveBrowserCredential", factory)
    engines = []
    try:
        for expected in ("browser-first", "browser-renewed"):
            engine = AzureSqlSource("blank", "dbo").make_engine(write=False)
            engines.append(engine)
            connection_string = engine.url.query["odbc_connect"]
            assert connection_string.startswith("Driver={ODBC Driver 17 for SQL Server};")
            assert "Authentication=" not in connection_string and "PWD=" not in connection_string
            params = {}
            engine.dialect.dispatch.do_connect(engine.dialect, None, [connection_string], params)
            packed = params["attrs_before"][azure_auth.SQL_COPT_SS_ACCESS_TOKEN]
            assert packed[4:].decode("utf-16-le") == expected
        factory.assert_called_once()
        options = factory.call_args.kwargs
        assert (options["tenant_id"], options["client_id"], options["redirect_uri"]) == (
            "test-tenant", "test-public-client", "http://localhost:8400")
        assert options["cache_persistence_options"].name == "intelligence-hub-azure-sql"
        assert "authentication_record" not in options
        credential.authenticate.assert_called_once_with(scopes=[azure_auth.SQL_SCOPE])
        assert credential.get_token.call_args_list == [call(azure_auth.SQL_SCOPE), call(azure_auth.SQL_SCOPE)]
        saved = list((tmp_path / "intelligence-hub").glob("azure-sql-*.json"))
        assert [p.read_text(encoding="utf-8") for p in saved] == ['{"fixture": "record"}']
        cli.assert_not_called()
    finally:
        for engine in engines:
            engine.dispose()
        azure_auth._browser_credential.cache_clear()


def test_browser_login_requests_sql_scope_without_cli(monkeypatch):
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "browser")
    credential = Mock()
    credential.get_token.return_value = SimpleNamespace(token="fixture")
    monkeypatch.setattr(azure_auth, "browser_credential", lambda: credential)
    subprocess_call = Mock(side_effect=AssertionError("Must not invoke Azure CLI"))
    monkeypatch.setattr(azure_auth.subprocess, "run", subprocess_call)
    azure_auth.login()
    credential.get_token.assert_called_once_with(azure_auth.SQL_SCOPE)
    with pytest.raises(ValueError, match="does not use device codes"):
        azure_auth.login(device_code=True)
    subprocess_call.assert_not_called()


def test_browser_defaults_to_sdk_public_client(monkeypatch, tmp_path):
    from azure import identity

    azure_auth._browser_credential.cache_clear()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("CATALOG_AZURE_CLIENT_ID", raising=False)
    monkeypatch.delenv("CATALOG_AZURE_REDIRECT_URI", raising=False)
    monkeypatch.setenv("CATALOG_AZURE_TENANT_ID", "test-tenant")
    factory = Mock()
    monkeypatch.setattr(identity, "InteractiveBrowserCredential", factory)
    try:
        azure_auth.browser_credential()
        options = factory.call_args.kwargs
        assert options["tenant_id"] == "test-tenant"
        assert "client_id" not in options and "redirect_uri" not in options
    finally:
        azure_auth._browser_credential.cache_clear()


def test_browser_restart_reuses_saved_sign_in(monkeypatch, tmp_path):
    from azure import identity

    record = tmp_path / "record.json"
    record.write_text("saved", encoding="utf-8")
    loaded = Mock()
    monkeypatch.setattr(identity.AuthenticationRecord, "deserialize", Mock(return_value=loaded))
    credential = Mock()
    credential.get_token.return_value = SimpleNamespace(token="silent")
    factory = Mock(return_value=credential)
    monkeypatch.setattr(identity, "InteractiveBrowserCredential", factory)
    browser = azure_auth._BrowserCredential("test-tenant", "", "", record)
    assert browser.get_token(azure_auth.SQL_SCOPE).token == "silent"
    assert factory.call_args.kwargs["authentication_record"] is loaded
    credential.authenticate.assert_not_called()


def test_requests_queued_behind_failed_sign_in_do_not_prompt_again(monkeypatch, tmp_path):
    from azure import identity
    from azure.core.exceptions import ClientAuthenticationError

    started, release = Event(), Event()

    def prompt(**_):
        started.set()
        release.wait(5)
        raise ClientAuthenticationError("timed out")

    credential = Mock()
    credential.authenticate.side_effect = prompt
    monkeypatch.setattr(identity, "InteractiveBrowserCredential", Mock(return_value=credential))
    browser = azure_auth._BrowserCredential("test-tenant", "", "", tmp_path / "record.json")
    errors = []

    def request():
        try:
            browser.get_token(azure_auth.SQL_SCOPE)
        except ClientAuthenticationError as exc:
            errors.append(exc)

    first = Thread(target=request)
    first.start()
    started.wait(5)
    queued = [Thread(target=request) for _ in range(3)]
    for thread in queued:
        thread.start()
    time.sleep(0.3)
    release.set()
    for thread in (first, *queued):
        thread.join(5)
    assert len(errors) == 4
    assert credential.authenticate.call_count == 1


def test_browser_auth_error_does_not_recommend_cli():
    from azure.core.exceptions import ClientAuthenticationError

    credential = Mock()
    credential.get_token.side_effect = ClientAuthenticationError("sensitive-provider-detail")
    with pytest.raises(ValueError, match="browser MFA") as error:
        azure_auth.token_attributes(credential, auth="browser")
    assert "catalog login" not in str(error.value)
    assert "sensitive-provider-detail" not in str(error.value)
