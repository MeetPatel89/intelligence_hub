"""Local Entra sign-in and SQL access tokens through browser or Azure CLI."""

from functools import cache
import os
import shutil
import struct
import subprocess
from threading import Lock

SQL_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256


def _cli_command(arguments, *, windows=None):
    """Build a command that can launch Azure CLI on the current operating system."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        executable = shutil.which("az.cmd")
        if not executable:
            raise ValueError("Install Azure CLI and ensure az.cmd is on PATH. See docs/azure_sql_workspace.md.")
        return ["cmd.exe", "/d", "/c", "call", executable, *arguments]
    executable = shutil.which("az")
    if not executable:
        raise ValueError("Install Azure CLI and ensure az is on PATH. See docs/azure_sql_workspace.md.")
    return [executable, *arguments]


def login(*, device_code=False):
    if os.environ.get("CATALOG_AZURE_AUTH", "cli") == "browser":
        if device_code:
            raise ValueError("Browser authentication does not use device codes. Run catalog login without --device-code.")
        token_attributes(browser_credential(), auth="browser")
        return
    command = ["az", "login", "--allow-no-subscriptions", "--scope", SQL_SCOPE]
    tenant = os.environ.get("CATALOG_AZURE_TENANT_ID")
    if tenant:
        command.extend(["--tenant", tenant])
    if device_code:
        command.append("--use-device-code")
    # Inherit the terminal so the user can see and complete browser/MFA prompts.
    result = subprocess.run(_cli_command(command[1:]), check=False)
    if result.returncode:
        raise ValueError("Azure CLI sign-in failed. Check the terminal output and your tenant's sign-in policy.")


def cli_credential():
    try:
        from azure.identity import AzureCliCredential
    except ImportError as exc:
        raise ValueError("Install Entra support with uv sync --package catalog-app --extra azure-sql.") from exc
    return AzureCliCredential(tenant_id=os.environ.get("CATALOG_AZURE_TENANT_ID", ""))


class _BrowserCredential:
    """One browser sign-in per account; tokens persist in the OS-encrypted MSAL cache across restarts."""

    def __init__(self, tenant, client, redirect, record_path=None):
        from azure.identity import AuthenticationRecord, InteractiveBrowserCredential, TokenCachePersistenceOptions

        self.record_path = record_path or _record_path(tenant, client)
        options = {"cache_persistence_options": TokenCachePersistenceOptions(name="intelligence-hub-azure-sql")}
        if tenant:
            options["tenant_id"] = tenant
        if client:
            options.update(client_id=client, redirect_uri=redirect)
        try:
            options["authentication_record"] = AuthenticationRecord.deserialize(
                self.record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            pass
        # Without a client ID the SDK uses its built-in public client and a localhost callback.
        self.credential = InteractiveBrowserCredential(**options)
        self.signed_in = "authentication_record" in options
        self.lock = Lock()
        self.failures = 0

    def get_token(self, *scopes):
        seen = self.failures
        with self.lock:
            # Requests queued behind a failed prompt fail fast instead of opening more windows.
            if self.failures != seen:
                from azure.core.exceptions import ClientAuthenticationError
                raise ClientAuthenticationError("Browser sign-in did not complete")
            try:
                if not self.signed_in:
                    record = self.credential.authenticate(scopes=list(scopes))
                    self.record_path.parent.mkdir(parents=True, exist_ok=True)
                    self.record_path.write_text(record.serialize(), encoding="utf-8")
                    self.signed_in = True
                return self.credential.get_token(*scopes)
            except Exception:
                self.failures += 1
                raise


def _record_path(tenant, client):
    import hashlib
    from pathlib import Path

    key = hashlib.sha256(f"{tenant}|{client}".encode()).hexdigest()[:16]
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "intelligence-hub" / f"azure-sql-{key}.json"


@cache
def _browser_credential(tenant, client, redirect):
    return _BrowserCredential(tenant, client, redirect)


def browser_credential():
    tenant = os.environ.get("CATALOG_AZURE_TENANT_ID", "").strip()
    client = os.environ.get("CATALOG_AZURE_CLIENT_ID", "").strip()
    redirect = os.environ.get("CATALOG_AZURE_REDIRECT_URI", "").strip() or "http://localhost:8400"
    return _browser_credential(tenant, client, redirect)


def token_attributes(credential, *, auth="cli"):
    from azure.core.exceptions import ClientAuthenticationError
    try:
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
    except ClientAuthenticationError as exc:
        if auth == "browser":
            raise ValueError("Could not obtain an Azure SQL token through browser MFA. Retry connection and complete "
                             "Microsoft sign-in in the browser on the backend machine. Check CATALOG_AZURE_TENANT_ID "
                             "and your company's sign-in policy.") from exc
        raise ValueError(
            "Could not obtain an Azure SQL token. Run uv run catalog login in the same "
            "OS account and environment as the app, complete MFA, and retry. "
            "For a remote terminal use login --device-code. Check CATALOG_AZURE_TENANT_ID."
        ) from exc
    return {SQL_COPT_SS_ACCESS_TOKEN: struct.pack("<I", len(token)) + token}


def cli_connection_string():
    """Build an encrypted connection string to the source database, with ODBC-escaped settings."""
    return connection_string()


def connection_string(server: str | None = None, database: str | None = None) -> str:
    """An encrypted connection string to one database, for token sign-in. Values are ODBC-escaped. Left out,
    the server and database are the source's (`CATALOG_AZURE_SERVER`, `CATALOG_AZURE_DATABASE`)."""
    try:
        import pyodbc
    except ImportError as exc:
        raise ValueError("Install the Azure SQL driver with uv sync --package catalog-app --extra azure-sql.") from exc
    installed = set(pyodbc.drivers())
    driver = next((name for name in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
                   if name in installed), None)
    if driver is None:
        raise ValueError("Install Microsoft ODBC Driver 17 or 18 for SQL Server on the backend host.")

    def setting(value, name):
        value = (os.environ.get(name, "") if value is None else value).strip()
        if not value:
            raise ValueError(f"Set {name} in .env or the environment.")
        return "{" + value.replace("}", "}}") + "}"

    return (
        f"Driver={{{driver}}};"
        f"Server={setting(server, 'CATALOG_AZURE_SERVER')};"
        f"Database={setting(database, 'CATALOG_AZURE_DATABASE')};"
        "Encrypt=yes;TrustServerCertificate=no;"
    )
