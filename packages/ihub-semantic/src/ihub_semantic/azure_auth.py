"""Microsoft Entra sign-in to Azure SQL, and the access token a connection is opened with.

Entra authenticates and the database authorizes. Whoever signs in proves to Entra who they are and is given a
token for Azure SQL that lasts about an hour. The connection is opened with that token, and the database applies
the grants of the user it has for that identity. No password reaches the database, and no credential is written
into a connection string.

`CATALOG_AZURE_AUTH` names who signs in. A person, on their own machine: `cli` (the Azure CLI's session) or
`browser` (a Microsoft sign-in window). The app itself, with nobody present: `service-principal` wherever
it runs outside Azure, proved by a client secret or by a certificate and its private key, or `managed-identity`
on an Azure resource, where the platform vouches for the app and there is nothing to keep. Each mode is one
credential of the Azure Identity library, never a chain that tries several, so a deployment signs in the way it
was told to or says why it could not.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cache
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
from threading import Lock

SQL_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256

# The modes that fetch a token here. `dsn` hands a whole connection string to the driver instead.
PEOPLE = ("cli", "browser")
UNATTENDED = ("service-principal", "managed-identity")
TOKEN_MODES = PEOPLE + UNATTENDED
MODES = ("dsn",) + TOKEN_MODES

TENANT, CLIENT = "CATALOG_AZURE_TENANT_ID", "CATALOG_AZURE_CLIENT_ID"
SECRET = "CATALOG_AZURE_CLIENT_SECRET"
CERTIFICATE, KEY, KEY_PASSWORD = (
    "CATALOG_AZURE_CLIENT_CERTIFICATE", "CATALOG_AZURE_CLIENT_KEY", "CATALOG_AZURE_CLIENT_KEY_PASSWORD")
# A sign-in that cannot reach Entra fails within seconds instead of holding a request for minutes.
PATIENCE = {"connection_timeout": 10, "read_timeout": 20, "retry_total": 2}
# Azure's identity endpoint is on the resource itself, so it connects at once or not at all. How often it is
# asked again is left to the library, which follows Azure's guidance for that endpoint.
LOCAL_PATIENCE = {"connection_timeout": 5}
EXPIRES_SOON_DAYS = 30

_transport = None


def use_transport(transport) -> None:
    """Answer this module's requests to Microsoft Entra from `transport`: a test's stand-in for Entra."""
    global _transport
    _transport = transport
    _service_principal.cache_clear()
    _managed_identity.cache_clear()


def mode(name: str = "CATALOG_AZURE_AUTH") -> str:
    """The sign-in mode a setting names, `dsn` when it names none."""
    found = os.environ.get(name, "").strip() or "dsn"
    if found not in MODES:
        raise ValueError(f"{name} must be one of {', '.join(MODES)}.")
    return found


def credential(auth: str):
    """The one credential of a sign-in mode that fetches a token here."""
    if auth == "browser":
        return browser_credential()
    if auth == "cli":
        return cli_credential()
    if auth == "service-principal":
        return service_principal_credential()
    if auth == "managed-identity":
        return managed_identity_credential()
    raise ValueError(f"{auth} sign-in fetches no token: choose one of {', '.join(TOKEN_MODES)}.")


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
    auth = os.environ.get("CATALOG_AZURE_AUTH", "cli")
    if auth in UNATTENDED:
        # Nobody signs in: asking Entra for a token is the whole check, and it touches no database.
        if device_code:
            raise ValueError(f"{auth} sign-in has nobody to enter a device code. Run catalog login without --device-code.")
        token_attributes(credential(auth), auth=auth)
        return
    if auth == "browser":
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


# ---------------------------------------------------------------- the app itself: service principal, managed identity

@dataclass(frozen=True)
class Certificate:
    """A certificate with its private key, as a service principal's proof. Only the thumbprint, the subject and
    the dates may be shown. `pem` holds the key: it stays in memory and is handed to the credential alone."""
    pem: bytes = field(repr=False)
    thumbprint: str  # SHA-1 in capitals, as the app registration lists its certificates
    subject: str
    starts: datetime
    expires: datetime

    def check_dates(self, now: datetime | None = None) -> None:
        """Refuse a certificate outside its dates here, where the reason is known, before Entra refuses it."""
        now = now or datetime.now(timezone.utc)
        if now >= self.expires:
            raise ValueError(
                f"The certificate in {CERTIFICATE} (thumbprint {self.thumbprint}) expired on "
                f"{self.expires:%Y-%m-%d}. Make a new one, add its public part to the app registration, name its "
                "file here and restart.")
        if now < self.starts:
            raise ValueError(f"The certificate in {CERTIFICATE} (thumbprint {self.thumbprint}) is not valid before "
                             f"{self.starts:%Y-%m-%d %H:%M} UTC. Check this machine's clock.")

    def days_left(self, now: datetime | None = None) -> int:
        return (self.expires - (now or datetime.now(timezone.utc))).days


def _read(path: str, name: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise ValueError(f"{name} names a file the app cannot read: {path} ({exc.strerror or type(exc).__name__}). "
                         "In a container the file must be mounted, and readable by the user the app runs as.") from exc


def _private_key(data: bytes, password: str, name: str):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization

    load = serialization.load_pem_private_key if b"-----BEGIN" in data else serialization.load_der_private_key
    secret = password.encode() if password else None
    unreadable = f"Could not read the private key in {name}." + (f" Check {KEY_PASSWORD}." if secret else "")
    # Nothing a parser said is repeated: its message could quote the file.
    try:
        return load(data, secret)
    except TypeError:
        if secret is None:
            raise ValueError(f"The private key in {name} is encrypted. Set {KEY_PASSWORD} to its password.") from None
        try:
            return load(data, None)  # a password was set for a key that has none
        except (TypeError, ValueError, UnsupportedAlgorithm):
            raise ValueError(unreadable) from None
    except (ValueError, UnsupportedAlgorithm):
        raise ValueError(unreadable) from None


def load_certificate(path: str, key_path: str = "", password: str = "") -> Certificate:
    """Read a service principal's certificate and private key, from one file or from two.

    One file: a PEM that holds both, or a PKCS#12 file (`.pfx`, `.p12`). Two files: the certificate and the key
    apart, each PEM or DER. Whatever the layout, the key must be RSA (Entra's library signs with nothing else) and
    must be the certificate's own. The two are joined in memory. Nothing is written to disk."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives.serialization import pkcs12
    except ImportError as exc:
        raise ValueError("Install Entra support with uv sync --package catalog-app --extra azure-sql.") from exc

    data = _read(path, CERTIFICATE)
    key = None
    if b"-----BEGIN" in data:
        try:
            certificates = x509.load_pem_x509_certificates(data) if b"CERTIFICATE-----" in data else []
        except ValueError:
            raise ValueError(f"Could not read the certificate in {CERTIFICATE}: {path} is not a valid PEM file.") from None
        if b"PRIVATE KEY-----" in data and not key_path:
            key = _private_key(data, password, CERTIFICATE)
    else:
        try:
            certificates = [x509.load_der_x509_certificate(data)]
        except ValueError:
            try:
                try:
                    key, own, others = pkcs12.load_key_and_certificates(data, password.encode() if password else None)
                except ValueError:
                    if not password:
                        raise
                    key, own, others = pkcs12.load_key_and_certificates(data, None)  # a password it does not need
            except ValueError:
                raise ValueError(
                    f"Could not read {CERTIFICATE}: {path} is not a PEM or DER certificate, nor a PKCS#12 file "
                    f"that opens with {KEY_PASSWORD if password else 'no password'}."
                    + ("" if password else f" A .pfx protected by a password needs {KEY_PASSWORD}.")) from None
            certificates = [found for found in (own, *others) if found is not None]
            if key_path:
                key = None
    if not certificates:
        raise ValueError(f"{CERTIFICATE} names a file with no certificate in it: {path}.")
    if key_path:
        key = _private_key(_read(key_path, KEY), password, KEY)
    if key is None:
        raise ValueError(f"{path} holds a certificate without its private key. Name the key's file in {KEY}, or "
                         f"name in {CERTIFICATE} a file that holds both.")
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("The private key is not an RSA key. Microsoft Entra's library signs a sign-in with RSA "
                         "only: make the certificate with an RSA key of 2048 bits or more.")
    numbers = key.public_key().public_numbers()
    own = next((found for found in certificates if isinstance(found.public_key(), rsa.RSAPublicKey)
                and found.public_key().public_numbers() == numbers), None)
    if own is None:
        raise ValueError(f"The private key{' in ' + KEY if key_path else ''} does not belong to the certificate in "
                         f"{CERTIFICATE}. Name the key that was made together with that certificate.")
    pem = (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
           + own.public_bytes(serialization.Encoding.PEM))
    return Certificate(pem, own.fingerprint(hashes.SHA1()).hex().upper(), own.subject.rfc4514_string(),
                       own.not_valid_before_utc, own.not_valid_after_utc)


class _Principal:
    """A service principal's credential, with what may be shown of the proof it signs in by."""

    def __init__(self, signs_in, shown: dict, certificate: Certificate | None = None):
        self.signs_in, self.shown, self.certificate = signs_in, shown, certificate

    def get_token(self, *scopes):
        if self.certificate is not None:
            self.certificate.check_dates()
        return self.signs_in.get_token(*scopes)


def _options(patience: dict = PATIENCE) -> dict:
    return dict(patience, transport=_transport) if _transport is not None else dict(patience)


@cache
def _service_principal(tenant, client, secret, certificate, key, password):
    for value, name, what in ((tenant, TENANT, "directory (tenant) ID"), (client, CLIENT, "application (client) ID")):
        if not value:
            raise ValueError(f"Set {name} to the {what} of the service principal's app registration.")
    if secret and certificate:
        raise ValueError(f"Set {SECRET} or {CERTIFICATE}, not both: a service principal signs in by one proof.")
    if not secret and not certificate:
        raise ValueError(f"CATALOG_AZURE_AUTH=service-principal needs a proof: set {SECRET} to a client secret, or "
                         f"{CERTIFICATE} to the file of a certificate.")
    if secret and (key or password):
        raise ValueError(f"{KEY} and {KEY_PASSWORD} go with {CERTIFICATE}. Remove them, or remove {SECRET}.")
    try:
        from azure.identity import CertificateCredential, ClientSecretCredential
    except ImportError as exc:
        raise ValueError("Install Entra support with uv sync --package catalog-app --extra azure-sql.") from exc
    shown = {"mode": "service-principal", "tenant_id": tenant, "client_id": client}
    if secret:
        return _Principal(ClientSecretCredential(tenant, client, secret, **_options()), {**shown, "proof": "client secret"})
    found = load_certificate(certificate, key, password)
    shown.update(proof="certificate", thumbprint=found.thumbprint, subject=found.subject,
                 expires=found.expires.strftime("%Y-%m-%d"))
    return _Principal(CertificateCredential(tenant, client, certificate_data=found.pem, **_options()), shown, found)


def service_principal_credential() -> _Principal:
    """The service principal the settings name. Settings that cannot work are refused here, by name and before
    any request: no proof or two, a file that cannot be read, a key that is not the certificate's."""
    return _service_principal(*(os.environ.get(name, "").strip() for name in (TENANT, CLIENT, SECRET, CERTIFICATE, KEY)),
                              os.environ.get(KEY_PASSWORD, ""))


@cache
def _managed_identity(client):
    try:
        from azure.identity import ManagedIdentityCredential
    except ImportError as exc:
        raise ValueError("Install Entra support with uv sync --package catalog-app --extra azure-sql.") from exc
    # No client ID is the identity Azure gave the resource itself; one names an identity assigned to it.
    return ManagedIdentityCredential(client_id=client or None, **_options(LOCAL_PATIENCE))


def managed_identity_credential():
    """The identity of the Azure resource the app runs on. There is nothing to keep: the platform answers for it."""
    for name in (SECRET, CERTIFICATE, KEY, KEY_PASSWORD):
        if os.environ.get(name, "").strip():
            raise ValueError(f"CATALOG_AZURE_AUTH=managed-identity uses no proof of its own. Remove {name}, or choose "
                             "service-principal.")
    return _managed_identity(os.environ.get(CLIENT, "").strip())


def describe(auth: str | None = None) -> dict:
    """What may be shown of how the app signs in: the mode, the identity and, for a certificate, its thumbprint
    and expiry date. Never a secret, a key or a password."""
    auth = mode() if auth is None else auth
    if auth == "service-principal":
        return dict(service_principal_credential().shown)
    if auth == "managed-identity":
        client = os.environ.get(CLIENT, "").strip()
        return {"mode": auth, "identity": f"user-assigned, client ID {client}" if client else "system-assigned"}
    return {"mode": auth}


def expiry_warning(auth: str | None = None, now: datetime | None = None) -> str | None:
    """A sentence for whoever starts the app when the certificate has expired or soon will, else nothing."""
    auth = mode() if auth is None else auth
    certificate = service_principal_credential().certificate if auth == "service-principal" else None
    if certificate is None:
        return None
    days = certificate.days_left(now)
    if days >= EXPIRES_SOON_DAYS:
        return None
    when = f"expired on {certificate.expires:%Y-%m-%d}" if days < 0 else f"expires on {certificate.expires:%Y-%m-%d}"
    return (f"The certificate the app signs in to Azure SQL with (thumbprint {certificate.thumbprint}) {when}. "
            "Make a new one and add its public part to the app registration.")


# What Entra's error codes mean for these settings. The text Entra sends is never repeated.
_REFUSALS = {
    "7000215": f"the client secret is wrong. {SECRET} takes the secret's value, not its ID",
    "7000222": f"the client secret has expired. Make a new one on the app registration and set {SECRET}",
    "700027": "the certificate is not one the app registration lists. Add its public part there (Certificates & "
              "secrets) and compare the thumbprint",
    "700016": f"no such application in that directory. Check {CLIENT} and {TENANT}",
    "7000229": "the app registration has no service principal in that directory. Create its enterprise application",
    "7000112": "the application is disabled",
    "90002": f"no such directory. Check {TENANT}",
    "900023": f"that is not a directory ID. Check {TENANT}",
    "53003": "a Conditional Access policy blocked it. Ask the directory's administrator",
}


def _out_of_reach(auth: str) -> str:
    if auth == "managed-identity":
        # Azure's identity endpoint is on the resource itself: out of reach means this is no such resource.
        return ("No managed identity answered here. CATALOG_AZURE_AUTH=managed-identity works on an Azure "
                "resource that has an identity assigned. Anywhere else, choose service-principal.")
    return ("Could not reach Microsoft Entra (login.microsoftonline.com) to sign in. Check the network. Behind a "
            "proxy, set HTTPS_PROXY, and REQUESTS_CA_BUNDLE where it inspects TLS.")


def _unattended_refusal(auth: str, exc: Exception) -> str:
    from azure.core.exceptions import ServiceRequestError, ServiceResponseError
    from azure.identity import CredentialUnavailableError

    # The library reports a request that never arrived as a failed sign-in, with the network error as its cause.
    cause = exc
    while cause is not None:
        if isinstance(cause, (ServiceRequestError, ServiceResponseError)):
            return _out_of_reach(auth)
        cause = cause.__cause__
    if auth == "managed-identity":
        if isinstance(exc, CredentialUnavailableError):
            return _out_of_reach(auth)
        return (f"Azure gave no Azure SQL token for the managed identity. Check that the resource has the identity "
                f"assigned and, for a user-assigned one, that {CLIENT} is its client ID.")
    code = re.search(r"AADSTS(\d+)", str(exc))
    reason = _REFUSALS.get(code.group(1)) if code else None
    if reason:
        return f"Microsoft Entra refused the service principal's sign-in: {reason}."
    return ("Microsoft Entra refused the service principal's sign-in"
            + (f" (AADSTS{code.group(1)})" if code else "")
            + f". Check {TENANT}, {CLIENT} and the secret or certificate.")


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
    """The connection attribute that carries a current Azure SQL token, for one new physical connection."""
    from azure.core.exceptions import AzureError, ClientAuthenticationError
    try:
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
    except ClientAuthenticationError as exc:
        if auth in UNATTENDED:
            raise ValueError(_unattended_refusal(auth, exc)) from exc
        if auth == "browser":
            raise ValueError("Could not obtain an Azure SQL token through browser MFA. Retry connection and complete "
                             "Microsoft sign-in in the browser on the backend machine. Check CATALOG_AZURE_TENANT_ID "
                             "and your tenant's sign-in policy.") from exc
        raise ValueError(
            "Could not obtain an Azure SQL token. Run uv run catalog login in the same "
            "OS account and environment as the app, complete MFA, and retry. "
            "For a remote terminal use login --device-code. Check CATALOG_AZURE_TENANT_ID."
        ) from exc
    except AzureError as exc:
        if auth not in UNATTENDED:
            raise
        raise ValueError(_out_of_reach(auth)) from exc
    return {SQL_COPT_SS_ACCESS_TOKEN: struct.pack("<I", len(token)) + token}


def cli_connection_string():
    """Build an encrypted connection string to the source database, with ODBC-escaped settings."""
    return connection_string()


def odbc():
    """The pyodbc module, or the part that is missing where it cannot be had: the package, or the driver
    manager it is linked with, as in an image that was built without the ODBC driver.

    Take pyodbc from here, before anything of it is used: SQLAlchemy keeps the connections, so the driver
    manager is told to keep none, and pyodbc reads that once, at its first call into ODBC. Asking which drivers
    are installed is such a call."""
    try:
        import pyodbc
    except ModuleNotFoundError as exc:
        raise ValueError("Install the Azure SQL driver with uv sync --package catalog-app --extra azure-sql.") from exc
    except ImportError as exc:
        raise ValueError("pyodbc is installed and cannot load unixODBC, the driver manager it is linked with. "
                         "Install unixODBC and Microsoft ODBC Driver 18 for SQL Server on this host. An image "
                         "built without the ODBC driver (ODBC_DRIVER=none) reaches no Azure SQL or SQL "
                         "Server: run one that was built with it.") from exc
    # A pool in the driver manager gives back a connection as a new one, which SQLAlchemy does not ping before it
    # is used. The server may have closed it since (Azure SQL does after 30 unused minutes), or it may be signed
    # in as another identity.
    pyodbc.pooling = False
    return pyodbc


def connection_string(server: str | None = None, database: str | None = None) -> str:
    """An encrypted connection string to one database, for token sign-in. Values are ODBC-escaped. Left out,
    the server and database are the source's (`CATALOG_AZURE_SERVER`, `CATALOG_AZURE_DATABASE`)."""
    pyodbc = odbc()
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
