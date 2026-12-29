"""Put the GitHub Copilot runtime in the image, so a container starts it without the internet.

The Copilot SDK downloads the runtime it was built for the first time a client starts, from GitHub Releases,
and checks it against the release's published hashes. Run at build time, this starts a client once: the SDK
fetches the runtime from the public address or from a proxy of it (COPILOT_RUNTIME_SOURCE) into
COPILOT_CLI_EXTRACT_DIR, and the build fails here if the runtime does not start on this base image. Nothing is
signed in and no model is called.

The SDK downloads with urllib, which does not read .netrc: the build's credentials for the source's host, when
it has any, are given to urllib for this process.

COPILOT_RUNTIME_SOURCE=none is for a build that reaches neither: the directory is made and left empty, and the
app, which the image tells to download no runtime (COPILOT_SKIP_CLI_DOWNLOAD), offers Copilot to nobody.
"""
import netrc
import os
import sys
from urllib.parse import urlsplit
import urllib.request


def main() -> None:
    source = (os.environ.get("COPILOT_RUNTIME_SOURCE") or "").rstrip("/")
    if source == "none":
        os.makedirs(os.environ["COPILOT_CLI_EXTRACT_DIR"], exist_ok=True)  # there for the image to copy, and empty
        print("COPILOT_RUNTIME_SOURCE=none: no Copilot runtime is baked, and nobody is offered their own Copilot",
              flush=True)
        return
    if source:
        os.environ["COPILOT_CLI_DOWNLOAD_BASE_URL"] = source
        try:
            found = netrc.netrc().authenticators(urlsplit(source).hostname or "")
        except (OSError, netrc.NetrcParseError):
            found = None
        if found:
            passwords = urllib.request.HTTPPasswordMgrWithPriorAuth()
            passwords.add_password(None, source, found[0], found[2], is_authenticated=True)
            urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(passwords)))

    from ihub_copilot import Runtime

    runtime = Runtime(None, env=os.environ)
    try:
        runtime.run(runtime.client(), timeout=900)
    finally:
        runtime.close()
    kept = os.environ["COPILOT_CLI_EXTRACT_DIR"]
    size = sum(os.path.getsize(os.path.join(folder, name)) for folder, _, names in os.walk(kept) for name in names)
    print(f"baked the Copilot runtime in {kept}: {size / 1e6:.0f} MB, and it starts", flush=True)


if __name__ == "__main__":
    sys.exit(main())
