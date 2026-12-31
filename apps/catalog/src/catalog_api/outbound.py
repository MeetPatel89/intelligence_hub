"""How the app's own requests to another server go out: through the proxy, and trusting the certificates, that the
deployment names. Models have transports of their own (`ihub_providers`)."""
from __future__ import annotations

import os
import ssl

import httpx


def client(timeout: float, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """A client that follows no redirect. `transport` answers in place of the network: a test's stand-in.

    A setting that cannot be used raises a ValueError that names it and repeats nothing of it: the address of a
    proxy can hold a password."""
    if transport is not None:
        return httpx.Client(transport=transport, timeout=timeout)
    try:
        trusted = ssl.create_default_context(cafile=(os.environ.get("IHUB_CA_BUNDLE") or "").strip() or None)
    except OSError:  # ssl.SSLError among them
        raise ValueError("IHUB_CA_BUNDLE names a file that cannot be read as certificates.") from None
    try:
        return httpx.Client(timeout=timeout, proxy=(os.environ.get("IHUB_HTTP_PROXY") or "").strip() or None, verify=trusted)
    except (ValueError, ImportError, httpx.InvalidURL):
        raise ValueError("IHUB_HTTP_PROXY is not the address of a proxy this app can use.") from None


def untrusted(error: BaseException | None) -> str:
    """Why the certificate a server showed is not trusted, in OpenSSL's words, or "" for a request that failed for
    another reason."""
    while error is not None:
        if isinstance(error, ssl.SSLCertVerificationError):
            return (getattr(error, "verify_message", "") or "it cannot be verified").rstrip(".")
        error = error.__cause__ or error.__context__  # the client's own layers keep either
    return ""
