"""Local Entra sign-in and SQL access tokens using the Azure CLI session."""

import os
import shutil
import struct
import subprocess

SQL_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256


def login(*, device_code=False):
    if not shutil.which("az"):
        raise ValueError("Install Azure CLI and ensure az is on PATH. See docs/azure_sql_workspace.md.")
    command = ["az", "login", "--allow-no-subscriptions", "--scope", SQL_SCOPE]
    tenant = os.environ.get("CATALOG_AZURE_TENANT_ID")
    if tenant:
        command.extend(["--tenant", tenant])
    if device_code:
        command.append("--use-device-code")
    # Inherit the terminal so the user can see and complete browser/MFA prompts.
    result = subprocess.run(command, check=False)
    if result.returncode:
        raise ValueError("Azure CLI sign-in failed. Check the terminal output and your tenant's sign-in policy.")


def cli_credential():
    try:
        from azure.identity import AzureCliCredential
    except ImportError as exc:
        raise ValueError("Install Entra support with uv sync --package catalog-app --extra azure-sql.") from exc
    return AzureCliCredential(tenant_id=os.environ.get("CATALOG_AZURE_TENANT_ID", ""))


def token_attributes(credential):
    from azure.core.exceptions import ClientAuthenticationError
    try:
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
    except ClientAuthenticationError as exc:
        raise ValueError(
            "Could not obtain an Azure SQL token. Run uv run catalog login in the same "
            "OS account and environment as the app, complete MFA, and retry. "
            "For a remote terminal use login --device-code. Check CATALOG_AZURE_TENANT_ID."
        ) from exc
    return {SQL_COPT_SS_ACCESS_TOKEN: struct.pack("<I", len(token)) + token}


def cli_connection_string():
    """Build an encrypted connection string with ODBC-escaped settings."""
    def setting(name):
        value = os.environ.get(name, "").strip()
        if not value:
            raise ValueError(f"Set {name} in .env or the environment.")
        return "{" + value.replace("}", "}}") + "}"

    return (
        "Driver={ODBC Driver 18 for SQL Server};"
        f"Server={setting('CATALOG_AZURE_SERVER')};"
        f"Database={setting('CATALOG_AZURE_DATABASE')};"
        "Encrypt=yes;TrustServerCertificate=no;"
    )
