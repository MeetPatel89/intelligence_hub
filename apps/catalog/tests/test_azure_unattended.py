"""The app signing in to Azure SQL by itself: as a service principal, proved by a client secret or by a
certificate and its private key in one file or two, and as a managed identity.

Nothing here reaches Microsoft. A stand-in for Entra answers the token requests, and checks each one the way
Entra does: the client secret, or a request signed by the private key of the certificate it was told to expect.
"""

import base64
from datetime import datetime, timedelta, timezone
import json
import os
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from azure.core.exceptions import ClientAuthenticationError, ServiceRequestError
from azure.core.pipeline.transport import HttpTransport
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
import pytest
import sqlalchemy as sa

from ihub_semantic import azure_auth
from ihub_semantic.sources import AzureSqlSource
from ihub_semantic.storage import engine as store_engine
from ihub_semantic.storage.settings import StoreSettings

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"
SECRET = "the-client-secret-value"
PASSWORD = "the-key-password"
PEM, DER = serialization.Encoding.PEM, serialization.Encoding.DER
PKCS8, TRADITIONAL = serialization.PrivateFormat.PKCS8, serialization.PrivateFormat.TraditionalOpenSSL
PLAIN = serialization.NoEncryption()
SETTINGS = (azure_auth.TENANT, azure_auth.CLIENT, azure_auth.SECRET, azure_auth.CERTIFICATE, azure_auth.KEY,
            azure_auth.KEY_PASSWORD)


def certificate_for(key, *, starts=-1, expires=90, signer=None):
    """A self-signed certificate over `key`, valid from `starts` to `expires` days from now."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "catalog-test")])
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now + timedelta(days=starts))
            .not_valid_after(now + timedelta(days=expires)).sign(signer or key, hashes.SHA256()))


@pytest.fixture(scope="module")
def pair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return SimpleNamespace(key=key, certificate=certificate_for(key))


class Reply:
    def __init__(self, request, status, body):
        self.request, self.status_code, self.reason = request, status, "OK" if status < 400 else "Refused"
        self.content_type = "application/json"
        self.headers = {"content-type": self.content_type}
        self._text = json.dumps(body)

    def text(self, encoding=None):
        return self._text

    def body(self):
        return self._text.encode()


def unpadded(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Entra(HttpTransport):
    """Microsoft Entra's token endpoint for one app registration: it knows a client secret, or the certificate
    whose key must have signed the request, and refuses anything else as Entra does."""

    def __init__(self, *, secret=None, certificate=None, refuse=None):
        self.secret, self.certificate, self.refuse = secret, certificate, refuse
        self.asked, self.issued = [], 0

    def open(self):
        pass

    def close(self):
        pass

    def __exit__(self, *args):
        pass

    def send(self, request, **kwargs):
        base = f"https://login.microsoftonline.com/{TENANT}"
        if request.method == "GET" and "/common/discovery/instance?" in request.url:
            # Asked after a refusal: which hosts are the same Entra.
            return Reply(request, 200, {"tenant_discovery_endpoint": f"{base}/v2.0/.well-known/openid-configuration",
                                        "api-version": "1.1", "metadata": [{
                                            "preferred_network": "login.microsoftonline.com",
                                            "preferred_cache": "login.windows.net",
                                            "aliases": ["login.microsoftonline.com", "login.windows.net"]}]})
        assert request.url.startswith(base + "/"), request.url
        if request.method == "GET" and request.url.endswith("/.well-known/openid-configuration"):
            return Reply(request, 200, {"token_endpoint": f"{base}/oauth2/v2.0/token", "issuer": f"{base}/v2.0",
                                        "authorization_endpoint": f"{base}/oauth2/v2.0/authorize"})
        assert request.method == "POST" and request.url == f"{base}/oauth2/v2.0/token", request.url
        form = request.body
        self.asked.append(form)
        assert form["grant_type"] == "client_credentials" and form["client_id"] == CLIENT
        assert form["scope"] == "https://database.windows.net/.default"
        if self.refuse:
            return self.refused(request, self.refuse)
        if "client_secret" in form:
            if form["client_secret"] != self.secret:
                return self.refused(request, "AADSTS7000215: Invalid client secret provided.")
        elif not self.signed_by_the_certificate(form, request.url):
            return self.refused(request, "AADSTS700027: The certificate with identifier used to sign the client "
                                         "assertion is not registered on application.")
        self.issued += 1
        return Reply(request, 200, {"token_type": "Bearer", "expires_in": 3600,
                                    "access_token": f"token-{self.issued}"})

    def refused(self, request, description):
        return Reply(request, 401, {"error": "invalid_client", "error_description": description + " private-provider-detail"})

    def signed_by_the_certificate(self, form, endpoint):
        assert form["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        assertion = form["client_assertion"]
        assertion = assertion.decode() if isinstance(assertion, bytes) else assertion
        head, claims, signature = assertion.split(".")
        header, said = json.loads(unpadded(head)), json.loads(unpadded(claims))
        assert said["iss"] == said["sub"] == CLIENT and said["aud"] == endpoint
        # Entra finds the certificate by the thumbprint the request names, then checks the signature with it.
        named = {"x5t": hashes.SHA1(), "x5t#S256": hashes.SHA256()}
        if not any(unpadded(header[field]) == self.certificate.fingerprint(digest)
                   for field, digest in named.items() if field in header):
            return False
        how = (padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32) if header["alg"] == "PS256"
               else padding.PKCS1v15())
        try:
            self.certificate.public_key().verify(unpadded(signature), f"{head}.{claims}".encode(), how, hashes.SHA256())
        except InvalidSignature:
            return False
        return True


class Unreachable(Entra):
    def send(self, request, **kwargs):
        self.asked.append(request.url)
        raise ServiceRequestError("no route to private-provider-detail")


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    """Every test starts with no sign-in settings and with Entra unreachable, so none can reach Microsoft."""
    for name in (*SETTINGS, "CATALOG_AZURE_AUTH", "IDENTITY_ENDPOINT", "IDENTITY_HEADER", "IMDS_ENDPOINT",
                 "MSI_ENDPOINT", "MSI_SECRET", "AZURE_FEDERATED_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    azure_auth.use_transport(Unreachable())
    yield
    azure_auth.use_transport(None)


def principal(monkeypatch, entra, **settings):
    """Sign in as the service principal these settings describe, against `entra`."""
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "service-principal")
    monkeypatch.setenv(azure_auth.TENANT, TENANT)
    monkeypatch.setenv(azure_auth.CLIENT, CLIENT)
    for name, value in settings.items():
        monkeypatch.setenv(getattr(azure_auth, name), str(value))
    azure_auth.use_transport(entra)


def token(auth="service-principal"):
    packed = azure_auth.token_attributes(azure_auth.credential(auth), auth=auth)[azure_auth.SQL_COPT_SS_ACCESS_TOKEN]
    assert struct.unpack("<I", packed[:4])[0] == len(packed[4:])
    return packed[4:].decode("utf-16-le")


def write(path, data):
    path.write_bytes(data)
    return path


def one_pem(pair, folder):
    both = pair.certificate.public_bytes(PEM) + pair.key.private_bytes(PEM, PKCS8, PLAIN)
    return {"CERTIFICATE": write(folder / "both.pem", both)}


def one_pem_key_first(pair, folder):
    both = pair.key.private_bytes(PEM, TRADITIONAL, PLAIN) + pair.certificate.public_bytes(PEM)
    return {"CERTIFICATE": write(folder / "both.pem", both)}


def one_pem_encrypted(pair, folder):
    locked = serialization.BestAvailableEncryption(PASSWORD.encode())
    both = pair.certificate.public_bytes(PEM) + pair.key.private_bytes(PEM, PKCS8, locked)
    return {"CERTIFICATE": write(folder / "both.pem", both), "KEY_PASSWORD": PASSWORD}


def two_pem(pair, folder):
    return {"CERTIFICATE": write(folder / "app.crt", pair.certificate.public_bytes(PEM)),
            "KEY": write(folder / "app.key", pair.key.private_bytes(PEM, TRADITIONAL, PLAIN))}


def two_pem_encrypted(pair, folder):
    locked = serialization.BestAvailableEncryption(PASSWORD.encode())
    return {"CERTIFICATE": write(folder / "app.crt", pair.certificate.public_bytes(PEM)),
            "KEY": write(folder / "app.key", pair.key.private_bytes(PEM, PKCS8, locked)), "KEY_PASSWORD": PASSWORD}


def two_der(pair, folder):
    return {"CERTIFICATE": write(folder / "app.cer", pair.certificate.public_bytes(DER)),
            "KEY": write(folder / "app.der", pair.key.private_bytes(DER, PKCS8, PLAIN))}


def der_and_pem(pair, folder):
    return {"CERTIFICATE": write(folder / "app.cer", pair.certificate.public_bytes(DER)),
            "KEY": write(folder / "app.key", pair.key.private_bytes(PEM, PKCS8, PLAIN))}


def pfx(pair, folder):
    data = pkcs12.serialize_key_and_certificates(b"catalog", pair.key, pair.certificate, None, PLAIN)
    return {"CERTIFICATE": write(folder / "app.pfx", data)}


def pfx_encrypted(pair, folder):
    locked = serialization.BestAvailableEncryption(PASSWORD.encode())
    data = pkcs12.serialize_key_and_certificates(b"catalog", pair.key, pair.certificate, None, locked)
    return {"CERTIFICATE": write(folder / "app.pfx", data), "KEY_PASSWORD": PASSWORD}


def pfx_unneeded_password(pair, folder):
    return {**pfx(pair, folder), "KEY_PASSWORD": PASSWORD}


def chain_and_key(pair, folder):
    # A file that also carries the issuer's certificate: the one that belongs to the key is the one used.
    other = certificate_for(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    return {"CERTIFICATE": write(folder / "chain.pem", other.public_bytes(PEM) + pair.certificate.public_bytes(PEM)),
            "KEY": write(folder / "app.key", pair.key.private_bytes(PEM, PKCS8, PLAIN))}


def unneeded_password(pair, folder):
    return {**two_pem(pair, folder), "KEY_PASSWORD": PASSWORD}


LAYOUTS = [one_pem, one_pem_key_first, one_pem_encrypted, two_pem, two_pem_encrypted, two_der, der_and_pem, pfx,
           pfx_encrypted, pfx_unneeded_password, chain_and_key, unneeded_password]


def each(cases, tmp_path, monkeypatch):
    """Every case in a folder and with settings of its own. One test holds them all, because each test of this
    suite starts by seeding a catalog."""
    for case in cases:
        folder = tmp_path / case.__name__
        folder.mkdir()
        with monkeypatch.context() as patch:
            yield case, folder, patch


def test_a_certificate_and_its_key_sign_in_from_one_file_or_two(monkeypatch, tmp_path, pair):
    for layout, folder, patch in each(LAYOUTS, tmp_path, monkeypatch):
        entra = Entra(certificate=pair.certificate)
        principal(patch, entra, **layout(pair, folder))
        before = sorted(path.name for path in folder.iterdir())
        # Entra checked the signature with the certificate's public key: the key the app read is that certificate's.
        assert token() == "token-1" and len(entra.asked) == 1, layout.__name__
        assert "client_secret" not in entra.asked[0]
        assert azure_auth.describe() == {
            "mode": "service-principal", "tenant_id": TENANT, "client_id": CLIENT, "proof": "certificate",
            "thumbprint": pair.certificate.fingerprint(hashes.SHA1()).hex().upper(), "subject": "CN=catalog-test",
            "expires": pair.certificate.not_valid_after_utc.strftime("%Y-%m-%d")}, layout.__name__
        # Joined in memory: nothing was written beside the files.
        assert sorted(path.name for path in folder.iterdir()) == before
        assert azure_auth.expiry_warning() is None


def test_a_client_secret_signs_in_and_is_shown_nowhere(monkeypatch):
    entra = Entra(secret=SECRET)
    principal(monkeypatch, entra, SECRET=SECRET)
    assert token() == "token-1"
    assert entra.asked[0]["client_secret"] == SECRET and "client_assertion" not in entra.asked[0]
    found = azure_auth.credential("service-principal")
    assert azure_auth.describe() == {"mode": "service-principal", "tenant_id": TENANT, "client_id": CLIENT,
                                     "proof": "client secret"}
    assert SECRET not in repr(found) + repr(vars(found)) + repr(azure_auth.describe())
    # One credential for the process, so the source and the store share one token and one sign-in.
    assert azure_auth.credential("service-principal") is found
    assert token() == "token-1" and len(entra.asked) == 1


def test_what_holds_a_private_key_does_not_print_it(monkeypatch, tmp_path, pair):
    principal(monkeypatch, Entra(certificate=pair.certificate), **two_pem_encrypted(pair, tmp_path))
    found = azure_auth.credential("service-principal")
    printed = repr(found.certificate) + repr(found.shown) + str(azure_auth.describe())
    assert "PRIVATE KEY" not in printed and PASSWORD not in printed and "pem=" not in printed
    assert found.certificate.thumbprint in printed


def no_key(pair, folder):
    return {"CERTIFICATE": write(folder / "app.crt", pair.certificate.public_bytes(PEM))}, "without its private key"


def another_key(pair, folder):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return {**two_pem(pair, folder), "KEY": write(folder / "other.key", other.private_bytes(PEM, PKCS8, PLAIN))}, \
        "does not belong to the certificate"


def elliptic_key(pair, folder):
    key = ec.generate_private_key(ec.SECP256R1())
    return {"CERTIFICATE": write(folder / "ec.crt", certificate_for(key).public_bytes(PEM)),
            "KEY": write(folder / "ec.key", key.private_bytes(PEM, PKCS8, PLAIN))}, "not an RSA key"


def locked_key_without_password(pair, folder):
    settings = two_pem_encrypted(pair, folder)
    del settings["KEY_PASSWORD"]
    return settings, "is encrypted. Set CATALOG_AZURE_CLIENT_KEY_PASSWORD"


def wrong_password(pair, folder):
    return {**two_pem_encrypted(pair, folder), "KEY_PASSWORD": "not-the-password"}, \
        "Could not read the private key in CATALOG_AZURE_CLIENT_KEY. Check CATALOG_AZURE_CLIENT_KEY_PASSWORD"


def locked_pfx_without_password(pair, folder):
    settings = pfx_encrypted(pair, folder)
    del settings["KEY_PASSWORD"]
    return settings, "A .pfx protected by a password needs CATALOG_AZURE_CLIENT_KEY_PASSWORD"


def missing_file(pair, folder):
    return {"CERTIFICATE": folder / "absent.pem"}, "CATALOG_AZURE_CLIENT_CERTIFICATE names a file the app cannot read"


def missing_key_file(pair, folder):
    return {**two_pem(pair, folder), "KEY": folder / "absent.key"}, "CATALOG_AZURE_CLIENT_KEY names a file the app cannot read"


def not_a_certificate(pair, folder):
    return {"CERTIFICATE": write(folder / "notes.txt", b"private-file-content, not a certificate")}, "is not a PEM or DER certificate"


def key_only(pair, folder):
    return {"CERTIFICATE": write(folder / "app.key", pair.key.private_bytes(PEM, PKCS8, PLAIN))}, "no certificate in it"


def secret_and_certificate(pair, folder):
    return {**one_pem(pair, folder), "SECRET": SECRET}, "CATALOG_AZURE_CLIENT_SECRET or CATALOG_AZURE_CLIENT_CERTIFICATE, not both"


def no_proof(pair, folder):
    return {}, "needs a proof: set CATALOG_AZURE_CLIENT_SECRET"


def secret_with_a_key(pair, folder):
    return {"SECRET": SECRET, "KEY": folder / "app.key"}, "go with CATALOG_AZURE_CLIENT_CERTIFICATE"


def no_tenant(pair, folder):
    return {"SECRET": SECRET, "TENANT": ""}, "Set CATALOG_AZURE_TENANT_ID"


def no_client(pair, folder):
    return {"SECRET": SECRET, "CLIENT": ""}, "Set CATALOG_AZURE_CLIENT_ID"


REFUSED = [no_key, another_key, elliptic_key, locked_key_without_password, wrong_password, locked_pfx_without_password,
           missing_file, missing_key_file, not_a_certificate, key_only, secret_and_certificate, no_proof,
           secret_with_a_key, no_tenant, no_client]


def test_settings_that_cannot_work_are_refused_by_name_before_any_request(monkeypatch, tmp_path, pair):
    for case, folder, patch in each(REFUSED, tmp_path, monkeypatch):
        settings, expected = case(pair, folder)
        entra = Entra(secret=SECRET, certificate=pair.certificate)
        principal(patch, entra, **settings)
        with pytest.raises(ValueError) as refusal:
            token()
        said = str(refusal.value)
        assert expected in said, case.__name__
        # Entra was never asked, and the refusal repeats neither a secret nor what a file holds.
        assert not entra.asked, case.__name__
        assert SECRET not in said and "not-the-password" not in said and "private-file-content" not in said


def test_a_certificate_outside_its_dates_is_refused_with_the_date_and_not_sent(monkeypatch, tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for starts, expires, expected in ((-30, -2, "expired on "), (2, 30, "is not valid before ")):
        found = SimpleNamespace(key=key, certificate=certificate_for(key, starts=starts, expires=expires))
        entra = Entra(certificate=found.certificate)
        principal(monkeypatch, entra, **one_pem(found, tmp_path))
        # The settings are well formed, so the app starts; it is the sign-in that is refused, each time.
        assert azure_auth.describe()["proof"] == "certificate"
        with pytest.raises(ValueError, match=expected) as refusal:
            token()
        assert found.certificate.fingerprint(hashes.SHA1()).hex().upper() in str(refusal.value) and not entra.asked
    assert "expired on" in azure_auth.expiry_warning("service-principal", datetime.now(timezone.utc) + timedelta(days=60))


def test_whoever_starts_the_app_is_told_of_a_certificate_about_to_expire(monkeypatch, tmp_path, capsys):
    from catalog_api import cli
    from ihub_semantic import config

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    soon = SimpleNamespace(key=key, certificate=certificate_for(key, expires=10))
    principal(monkeypatch, Entra(certificate=soon.certificate), **two_pem(soon, tmp_path))
    monkeypatch.setattr(config, "VENDOR", "azure-sql")
    cli._check_sign_in()
    told = capsys.readouterr().err
    assert "expires on " + soon.certificate.not_valid_after_utc.strftime("%Y-%m-%d") in told
    assert soon.certificate.fingerprint(hashes.SHA1()).hex().upper() in told
    # A source that signs in another way is not this check's business.
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "cli")
    cli._check_sign_in()
    assert capsys.readouterr().err == ""


def test_what_entra_refuses_names_the_setting_to_check_and_repeats_nothing_it_said(monkeypatch):
    for described, expected in (
            ("AADSTS7000215: Invalid client secret provided.", "the client secret is wrong"),
            ("AADSTS7000222: The provided client secret keys are expired.", "the client secret has expired"),
            ("AADSTS700027: Client assertion contains an invalid signature.", "not one the app registration lists"),
            ("AADSTS700016: Application with identifier was not found in the directory.", "no such application"),
            ("AADSTS90002: Tenant not found.", "no such directory. Check CATALOG_AZURE_TENANT_ID"),
            ("AADSTS1234567: Something new.", "(AADSTS1234567). Check CATALOG_AZURE_TENANT_ID")):
        entra = Entra(secret=SECRET, refuse=described)
        principal(monkeypatch, entra, SECRET=SECRET)
        with pytest.raises(ValueError, match="Microsoft Entra refused the service principal's sign-in") as refusal:
            token()
        said = str(refusal.value)
        assert expected in said and entra.asked, described
        assert "private-provider-detail" not in said and SECRET not in said and described.split(": ")[1] not in said


def test_the_wrong_secret_and_an_unlisted_certificate_are_refused_by_entra(monkeypatch, tmp_path, pair):
    principal(monkeypatch, Entra(secret="another-secret"), SECRET=SECRET)
    with pytest.raises(ValueError, match="the client secret is wrong"):
        token()
    monkeypatch.delenv(azure_auth.SECRET)
    listed = certificate_for(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    principal(monkeypatch, Entra(certificate=listed), **two_pem(pair, tmp_path))
    with pytest.raises(ValueError, match="not one the app registration lists"):
        token()


def test_entra_out_of_reach_says_so_and_points_at_the_proxy_settings(monkeypatch):
    entra = Unreachable()
    principal(monkeypatch, entra, SECRET=SECRET)
    with pytest.raises(ValueError, match="Could not reach Microsoft Entra") as refusal:
        token()
    assert "HTTPS_PROXY" in str(refusal.value) and "private-provider-detail" not in str(refusal.value)
    # Three tries and no more: a request does not wait minutes on a network that cannot reach Microsoft.
    assert len(entra.asked) == 1 + azure_auth.PATIENCE["retry_total"]


class Platform(HttpTransport):
    """The identity endpoint Azure gives an app's container: it answers for the resource's identities."""

    def __init__(self):
        self.asked = []

    def open(self):
        pass

    def close(self):
        pass

    def __exit__(self, *args):
        pass

    def send(self, request, **kwargs):
        assert request.method == "GET" and request.url.startswith("http://identity.test/token?")
        assert request.headers["X-IDENTITY-HEADER"] == "given-by-the-platform"
        assert "resource=https://database.windows.net" in request.url
        self.asked.append(request.url)
        expires = int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())
        return Reply(request, 200, {"access_token": f"identity-token-{len(self.asked)}", "expires_on": str(expires),
                                    "resource": "https://database.windows.net", "token_type": "Bearer"})


def test_a_managed_identity_signs_in_with_nothing_kept(monkeypatch):
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "managed-identity")
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://identity.test/token")
    monkeypatch.setenv("IDENTITY_HEADER", "given-by-the-platform")
    # The identity Azure gave the resource itself, then one assigned to it and named by its client ID.
    for client, shown in (("", "system-assigned"), (CLIENT, f"user-assigned, client ID {CLIENT}")):
        azure = Platform()
        monkeypatch.setenv(azure_auth.CLIENT, client)
        azure_auth.use_transport(azure)
        assert token("managed-identity") == "identity-token-1"
        assert (f"client_id={CLIENT}" in azure.asked[0]) is bool(client)
        assert azure_auth.describe() == {"mode": "managed-identity", "identity": shown}
        assert azure_auth.expiry_warning() is None


def test_a_managed_identity_takes_no_proof_and_says_where_it_works(monkeypatch):
    from azure.identity import CredentialUnavailableError

    monkeypatch.setenv("CATALOG_AZURE_AUTH", "managed-identity")
    monkeypatch.setenv(azure_auth.SECRET, SECRET)
    with pytest.raises(ValueError, match="uses no proof of its own. Remove CATALOG_AZURE_CLIENT_SECRET") as refusal:
        azure_auth.credential("managed-identity")
    assert SECRET not in str(refusal.value)
    nobody = Mock()
    nobody.get_token.side_effect = CredentialUnavailableError("no response from private-provider-detail")
    with pytest.raises(ValueError, match="works on an Azure resource that has an identity assigned") as refusal:
        azure_auth.token_attributes(nobody, auth="managed-identity")
    assert "choose service-principal" in str(refusal.value) and "private-provider-detail" not in str(refusal.value)
    # The library reports an endpoint that did not answer either way: as unavailable, or as a failed request.
    unanswered = ClientAuthenticationError("Authentication failed: private-provider-detail")
    unanswered.__cause__ = ServiceRequestError("no route to private-provider-detail")
    for raised in (unanswered, ServiceRequestError("no route to private-provider-detail")):
        nobody.get_token.side_effect = raised
        with pytest.raises(ValueError, match="No managed identity answered here") as refusal:
            azure_auth.token_attributes(nobody, auth="managed-identity")
        assert "HTTPS_PROXY" not in str(refusal.value) and "private-provider-detail" not in str(refusal.value)
    nobody.get_token.side_effect = ClientAuthenticationError("identity not found private-provider-detail")
    with pytest.raises(ValueError, match="Azure gave no Azure SQL token for the managed identity") as refusal:
        azure_auth.token_attributes(nobody, auth="managed-identity")
    assert "private-provider-detail" not in str(refusal.value)


def test_a_mode_nobody_knows_is_refused_with_the_ones_there_are(monkeypatch):
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "password")
    with pytest.raises(ValueError, match="CATALOG_AZURE_AUTH must be one of dsn, cli, browser, service-principal, "
                                         "managed-identity"):
        AzureSqlSource("blank", "dbo").make_engine(write=False)
    monkeypatch.delenv("CATALOG_AZURE_AUTH")
    assert azure_auth.mode() == "dsn"
    with pytest.raises(ValueError, match="fetches no token"):
        azure_auth.credential("dsn")


def connections(engine, count=2):
    """The tokens `count` new physical connections of an engine would be opened with."""
    carried = []
    for _ in range(count):
        params = {}
        engine.dialect.dispatch.do_connect(engine.dialect, None, [engine.url.query["odbc_connect"]], params)
        packed = params["attrs_before"][azure_auth.SQL_COPT_SS_ACCESS_TOKEN]
        carried.append(packed[4:].decode("utf-16-le"))
    return carried


def test_the_source_and_the_store_open_every_connection_with_entras_token(monkeypatch, tmp_path, pair):
    import pyodbc

    monkeypatch.setattr(pyodbc, "drivers", lambda: ["ODBC Driver 18 for SQL Server"])
    entra = Entra(certificate=pair.certificate)
    principal(monkeypatch, entra, **two_pem(pair, tmp_path))
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:source.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "source-db")
    # A connection string left over from signing in through the driver has no effect.
    monkeypatch.setenv("CATALOG_SOURCE_DSN", "UID=unexpected;PWD=unexpected;Authentication=ActiveDirectoryServicePrincipal")
    source = AzureSqlSource("blank", "dbo").make_engine(write=False)
    kept = StoreSettings.from_env({"CATALOG_STORE": "azure-sql", "CATALOG_STORE_SCHEMA": "ihub_t_signin",
                                   "CATALOG_STORE_AZURE_AUTH": "service-principal",
                                   "CATALOG_STORE_AZURE_SERVER": "tcp:store.database.windows.net,1433",
                                   "CATALOG_STORE_AZURE_DATABASE": "store-db"})
    store = store_engine.server_engine(kept)
    try:
        for engine, server, database in ((source, "source", "source-db"), (store, "store", "store-db")):
            written = engine.url.query["odbc_connect"]
            # The string names where to connect and that the channel is encrypted. Who connects is the token's.
            assert written == (f"Driver={{ODBC Driver 18 for SQL Server}};Server={{tcp:{server}.database.windows.net,1433}};"
                               f"Database={{{database}}};Encrypt=yes;TrustServerCertificate=no;")
            assert connections(engine) == ["token-1", "token-1"]
        # One sign-in served both: Entra's library keeps the token until it is about to expire.
        assert len(entra.asked) == 1
        assert kept.describe() == {"kind": "azure-sql", "schema": "ihub_t_signin",
                                   "host": "tcp:store.database.windows.net,1433", "database": "store-db"}
    finally:
        source.dispose()
        store.dispose()


@pytest.mark.parametrize("auth", ["service-principal", "dsn"])
@pytest.mark.parametrize("opened", ["source", "store"])
def test_sqlalchemy_alone_keeps_connections(monkeypatch, opened, auth):
    """pyodbc reads `pooling` once, at its first call into ODBC, and asking for the installed drivers is one. Turned
    off after that, the driver manager still keeps connections, and gives back one the server has closed as new."""
    import pyodbc

    pooling = []

    def call(*connection, **options):
        pooling.append(pyodbc.pooling)
        if connection:
            raise pyodbc.OperationalError("08001", "A test reaches no server")
        return ["ODBC Driver 18 for SQL Server"]

    monkeypatch.setattr(pyodbc, "pooling", True)  # as pyodbc starts
    monkeypatch.setattr(pyodbc, "drivers", call)
    monkeypatch.setattr(pyodbc, "connect", call)
    principal(monkeypatch, Entra(secret=SECRET), SECRET=SECRET)
    monkeypatch.setenv("CATALOG_AZURE_AUTH", auth)
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:source.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "source-db")
    monkeypatch.setenv("CATALOG_SOURCE_DSN", "Server=source.test")
    if opened == "source":
        engine = AzureSqlSource("blank", "dbo").make_engine(write=False)
    else:
        engine = store_engine.server_engine(StoreSettings.from_env({
            "CATALOG_STORE": "azure-sql", "CATALOG_STORE_SCHEMA": "ihub_t_pool", "CATALOG_STORE_AZURE_AUTH": auth,
            "CATALOG_STORE_DSN": "Server=store.test", "CATALOG_STORE_AZURE_DATABASE": "store-db",
            "CATALOG_STORE_AZURE_SERVER": "tcp:store.database.windows.net,1433"}))
    with pytest.raises(sa.exc.OperationalError, match="reaches no server"):
        engine.connect()
    assert pooling == [False] * (1 if auth == "dsn" else 2)  # the connection, after the drivers where a token signs in


def test_the_store_takes_the_same_modes_and_needs_its_own_server_and_database():
    for auth in azure_auth.UNATTENDED:
        with pytest.raises(ValueError, match="CATALOG_STORE_AZURE_SERVER"):
            StoreSettings.from_env({"CATALOG_STORE": "azure-sql", "CATALOG_STORE_AZURE_AUTH": auth})
    with pytest.raises(ValueError, match="service-principal, managed-identity"):
        StoreSettings.from_env({"CATALOG_STORE": "azure-sql", "CATALOG_STORE_AZURE_AUTH": "password"})
    with pytest.raises(ValueError, match="CATALOG_STORE_AZURE_AUTH to service-principal, managed-identity"):
        StoreSettings.from_env({"CATALOG_STORE": "azure-sql"})


def test_a_managed_identity_opens_the_sources_connections(monkeypatch):
    import pyodbc

    monkeypatch.setattr(pyodbc, "drivers", lambda: ["ODBC Driver 18 for SQL Server"])
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "managed-identity")
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://identity.test/token")
    monkeypatch.setenv("IDENTITY_HEADER", "given-by-the-platform")
    monkeypatch.setenv("CATALOG_AZURE_SERVER", "tcp:source.database.windows.net,1433")
    monkeypatch.setenv("CATALOG_AZURE_DATABASE", "source-db")
    azure_auth.use_transport(Platform())
    engine = AzureSqlSource("blank", "dbo").make_engine(write=False)
    try:
        assert "UID=" not in engine.url.query["odbc_connect"] and "Authentication=" not in engine.url.query["odbc_connect"]
        assert connections(engine) == ["identity-token-1", "identity-token-1"]
    finally:
        engine.dispose()


def test_check_source_says_how_the_app_signed_in(monkeypatch, tmp_path, pair):
    from catalog_api.cli import check_source

    principal(monkeypatch, Entra(certificate=pair.certificate), **two_pem_encrypted(pair, tmp_path))
    source = SimpleNamespace(vendor="azure-sql", scale=lambda: {"tables": 7}, discovery_status=lambda: {"state": "ready"},
                             query=lambda sql, dialect: {"columns": ["database_name"], "rows": [["db"]], "truncated": False})
    told = json.dumps(check_source(source))
    assert json.loads(told)["sign_in"]["thumbprint"] == pair.certificate.fingerprint(hashes.SHA1()).hex().upper()
    assert json.loads(told)["sign_in"]["proof"] == "certificate"
    assert PASSWORD not in told and "PRIVATE KEY" not in told


def test_login_asks_entra_for_a_token_and_opens_no_window(monkeypatch):
    entra = Entra(secret=SECRET)
    principal(monkeypatch, entra, SECRET=SECRET)
    launched = Mock()
    monkeypatch.setattr(azure_auth.subprocess, "run", launched)
    azure_auth.login()
    assert len(entra.asked) == 1 and not launched.called
    with pytest.raises(ValueError, match="nobody to enter a device code"):
        azure_auth.login(device_code=True)


def serve(tmp_path, **settings):
    """`catalog serve` in a process of its own, as a container's start: only what it says and how it ended."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("CATALOG_", "IHUB_"))}
    env.update(CATALOG_HOME=str(tmp_path), CATALOG_DATA_DIR=os.environ["CATALOG_DATA_DIR"], CATALOG_TESTING="1",
               CATALOG_PROFILE="blank", CATALOG_SOURCE="azure-sql", CATALOG_AZURE_AUTH="service-principal",
               CATALOG_AZURE_TENANT_ID=TENANT, CATALOG_AZURE_CLIENT_ID=CLIENT, **settings)
    return subprocess.run([sys.executable, "-m", "catalog_api.cli", "serve", "--port", "1"], env=env,
                          capture_output=True, text=True, timeout=60)


def test_the_server_does_not_start_on_sign_in_settings_that_cannot_work(tmp_path, pair):
    ended = serve(tmp_path)
    assert ended.returncode == 1 and "needs a proof: set CATALOG_AZURE_CLIENT_SECRET" in ended.stderr
    assert "Traceback" not in ended.stderr
    files = two_pem(pair, tmp_path)
    ended = serve(tmp_path, CATALOG_AZURE_CLIENT_SECRET=SECRET, CATALOG_AZURE_CLIENT_CERTIFICATE=str(files["CERTIFICATE"]))
    assert ended.returncode == 1 and "not both" in ended.stderr and SECRET not in ended.stdout + ended.stderr
    ended = serve(tmp_path, CATALOG_AZURE_CLIENT_CERTIFICATE=str(files["CERTIFICATE"]))
    assert ended.returncode == 1 and "without its private key" in ended.stderr


def test_a_database_that_refuses_the_identity_points_at_its_user_and_grants(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import OperationalError

    from catalog_api.app import app
    from ihub_semantic import technical

    def refused(*_, **__):
        raise OperationalError("private-query", {}, RuntimeError("Login failed for user private-driver-detail"))

    monkeypatch.setattr(technical, "table_page", refused)
    monkeypatch.setenv("CATALOG_AZURE_AUTH", "service-principal")
    monkeypatch.setenv(azure_auth.SECRET, SECRET)
    with TestClient(app) as client:
        response = client.get("/api/technical/tables")
        assert response.status_code == 503
        detail = response.json()["detail"]
        assert "FROM EXTERNAL PROVIDER" in detail and "catalog login" not in detail
        assert "private-" not in response.text
        # Nor does the status page repeat a setting that holds a secret.
        assert SECRET not in client.get("/api/status").text
