"""Check the application's image by running it the way compose.yaml does.

    uv run tools/container_check.py                    build the image, then check it on the sample
    uv run tools/container_check.py production-like    check it on SQL Server instead (deploy/compose.production-like.yaml)
    uv run tools/container_check.py all                both
    uv run tools/container_check.py --no-build         check the image that is already built
    uv run tools/container_check.py --keep             leave the containers running afterwards, to look at

It works with Docker or Podman (CONTAINER_ENGINE, or whichever is installed) and uses the engine's `compose`
command. The ports must be free on this machine, so stop a running sample first: 8080 for the sample, 8081 and
8082 for production-like. The check has compose projects of its own (ihub-check, ihub-check-production-like)
and removes them when it ends: the sample's catalog and any other container are not touched. The build reads
this machine's .env.build as tools/image.py does, and --sources and --secret are passed to it.

What is checked:

  context       what a build is sent holds no .env, data, database, key or dependency folder of this checkout
  image         not root, labelled with its commit, nothing in it that only one engine reads
  driver        Microsoft's ODBC driver is there, with the library it fetches a Microsoft Entra token through;
                an image built without it (MICROSOFT_PACKAGES=none) says so when Azure SQL is asked for
  sign-in       a service principal's certificate and key are read from two files, as the user the image runs
                as; with no network a sign-in says within seconds that Microsoft Entra is out of reach, and a
                managed identity that no Azure resource is here
  baked         with no network and nothing writable but /tmp, tokens are counted with the tokenizer, the
                embedding model inside the app embeds a text and the Copilot runtime starts; a part the build
                left out (TOKENIZER_SOURCE, MODEL_SOURCE or COPILOT_RUNTIME_SOURCE is none) is not there, and
                the app estimates, or says that it has no runtime
  unconfigured  started with nothing configured, the app is up and refuses every API request
  sample        compose.yaml: the app becomes healthy, its port is published to this machine only, the UI
                loads, a question is answered over a stream, nothing but /data and /tmp can be written, and an
                edit is still there after the containers are removed and started again

  production-like   deploy/compose.production-like.yaml: two apps started together on a store that does not
                exist yet publish the sample's catalog once; a question is answered in T-SQL through the ODBC
                driver; an edit made through one app is read through the other; the login the app reads the
                source with can read it and can neither change it nor see the store; the database is on no
                port of this machine
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import image  # noqa: E402  (tools/image.py)

ROOT = image.ROOT
PROJECT = "ihub-check"
PORT = 8080
BASE = f"http://127.0.0.1:{PORT}"
DEVELOPER = {"X-User": "j.doe", "X-Role": "developer"}
# Paths that must never be sent to a build, whatever a checkout holds.
PRIVATE = re.compile(
    r"(^|/)\.env(\.[^/]*)?$"                                   # settings and keys
    r"|^(data|data_reference_artefacts)/"                       # catalogs and material that is not in git
    r"|(^|/)(\.git|\.venv|node_modules|dist|tests|__pycache__)/"
    r"|\.(db|db-wal|db-shm|sqlite|sqlite3|pem|key|pfx|p12)$"
    r"|(^|/)model-profiles[^/]*$"
    r"|(^|/)\.private-words$")                                  # the words this repository must never hold
NEEDED = ("uv.lock", "pyproject.toml", "apps/catalog/src/catalog_api/app.py", "apps/catalog/ui/package-lock.json",
          "tools/container/microsoft-2025.asc", "tools/container/microsoft-prod.sources",
          "tools/container/system_packages.sh", "tools/container/odbc_driver.py")


# What a build bakes into the image, by the source of each: "none" there builds an image without that part.
BAKED = ("TOKENIZER_SOURCE", "MODEL_SOURCE", "COPILOT_RUNTIME_SOURCE")


class Failed(Exception):
    """A check did not hold. The message says which, and what was seen."""


def passed(text: str) -> None:
    print(f"  ok  {text}", flush=True)


def expect(holds, text: str) -> None:
    if not holds:
        raise Failed(text)


def sh(*command, check: bool = True, timeout: int = 900) -> subprocess.CompletedProcess:
    command = [str(word) for word in command]
    run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if check and run.returncode:
        raise Failed(f"{shlex.join(command)} ended with {run.returncode}:\n{(run.stdout + run.stderr)[-3000:]}")
    return run


def request(method: str, path: str, body=None, headers=None, timeout: int = 60, port: int = PORT):
    """(status, headers, text) of one request to a published port. An HTTP error is an answer, not an exception."""
    sent = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                  data=None if body is None else json.dumps(body).encode(),
                                  headers={**({} if body is None else {"Content-Type": "application/json"}),
                                           **(headers or {})})
    try:
        with urllib.request.urlopen(sent, timeout=timeout) as answer:
            return answer.status, answer.headers, answer.read().decode()
    except urllib.error.HTTPError as answer:
        return answer.code, answer.headers, answer.read().decode()


def listening(host: str = "127.0.0.1", port: int = PORT) -> bool:
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex((host, port)) == 0


def wait_ready(seconds: int = 120, port: int = PORT) -> float:
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        try:
            if request("GET", "/readyz", timeout=5, port=port)[0] == 200:
                return time.monotonic() - began
        except OSError:
            pass  # not listening yet
        time.sleep(1)
    raise Failed(f"GET /readyz on port {port} did not answer 200 within {seconds} s")


def ask(question: str, port: int = PORT) -> tuple[dict, int]:
    """The answer to a question asked over a stream, and how many progress events came before it."""
    status, headers, text = request("POST", "/api/ask", {"question": question},
                                    {**DEVELOPER, "Accept": "text/event-stream"}, port=port)
    sent = events(text)
    results = [data for kind, data in sent if kind == "result"]
    expect(status == 200 and headers.get("content-type", "").startswith("text/event-stream") and len(results) == 1
           and any(kind == "progress" for kind, _ in sent), f"POST /api/ask did not stream an answer: {text[:300]}")
    return results[0], len(sent) - 1


def events(stream: str) -> list[tuple[str, dict]]:
    """The (event, data) pairs of a server-sent event stream; comment lines, which keep a stream open, are dropped."""
    found = []
    for block in stream.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        kind = next((line[7:] for line in lines if line.startswith("event: ")), None)
        if kind:
            found.append((kind, json.loads("".join(line[6:] for line in lines if line.startswith("data: ")))))
    return found


def private_paths(paths: list[str]) -> list[str]:
    return sorted(path for path in paths if PRIVATE.search(path))


# ---------------------------------------------------------------- the checks

def check_context(engine: str, python_image: str) -> None:
    """Copy everything a build is sent into a throwaway image, and read the list back."""
    tag = f"{PROJECT}-context:{os.getpid()}"
    with tempfile.TemporaryDirectory() as scratch:
        listing = Path(scratch) / "Dockerfile"
        listing.write_text("ARG PYTHON_IMAGE\nFROM ${PYTHON_IMAGE}\nCOPY . /context\n")
        sh(engine, "build", "--quiet", "--file", listing, "--build-arg", f"PYTHON_IMAGE={python_image}", "--tag", tag, ".")
    try:
        found = sh(engine, "run", "--rm", "--network", "none", tag, "sh", "-c",
                   "cd /context && find . -type f -o -type l").stdout.split("\n")
    finally:
        sh(engine, "rmi", tag, check=False)
    paths = sorted(path[2:] for path in found if path.startswith("./"))
    expect(not private_paths(paths), f"A build is sent files it must not be: {private_paths(paths)[:20]}")
    expect(all(path in paths for path in NEEDED), f"A build is not sent {[p for p in NEEDED if p not in paths]}")
    passed(f"context: a build is sent {len(paths)} files, none of them settings, data, keys or dependency folders")


def check_image(engine: str, tag: str, built: bool) -> None:
    described = json.loads(sh(engine, "image", "inspect", tag).stdout)[0]
    config = described.get("Config") or {}
    settings = dict(item.split("=", 1) for item in config.get("Env") or [])
    labels = config.get("Labels") or {}
    revision = labels.get("org.opencontainers.image.revision", "")
    expect(config.get("User") == "10001:0", f"The image runs as {config.get('User')!r}, not as 10001:0")
    expect(settings.get("CATALOG_IDENTITY_MODE") == "trusted_proxy",
           "The image does not set CATALOG_IDENTITY_MODE=trusted_proxy, so it would not refuse unknown callers")
    expect(not (config.get("Healthcheck") or described.get("HealthCheck") or described.get("Healthcheck")),
           "The image declares a health check, which Podman's image format drops")
    # GPG_KEY is the base image's own: the public fingerprint its Python release was checked against.
    credentials = {"KEY", "TOKEN", "PASSWORD", "SECRET", "DSN", "CREDENTIALS"}
    kept = sorted(name for name in settings if credentials & set(name.split("_")) and name != "GPG_KEY")
    expect(not kept, f"The image carries settings that look like credentials: {kept}")
    if built:
        expect(revision == image.revision(), f"The image is labelled {revision!r}, this checkout is {image.revision()!r}")
    passed(f"image: {tag} runs as 10001:0, refuses unknown callers by default, revision {revision or 'not labelled'}")


def check_driver(engine: str, tag: str, chosen: str = "") -> None:
    """Azure SQL takes a service principal's sign-in from the ODBC driver, which loads libcurl for it when it is
    asked to and hangs until its timeout when it cannot. No other check signs in that way: SQL Server in a
    container knows only passwords. `chosen` is what the image's build was told of the driver
    (MICROSOFT_PACKAGES): an image built without one has to say so, and not that something should be synced."""
    load = ("import ctypes, pyodbc\n"
            "ctypes.CDLL('libcurl.so.4')\n"
            "print([name for name in pyodbc.drivers() if name == 'ODBC Driver 18 for SQL Server'])")
    alone = [engine, "run", "--rm", "--network", "none", tag, "python", "-c"]
    told = sh(*alone, load, check=False)
    there = told.returncode == 0 and "ODBC Driver 18 for SQL Server" in told.stdout
    if chosen == "none" and not there:
        ask = ("from ihub_semantic import azure_auth\n"
               "try:\n    azure_auth.odbc()\nexcept ValueError as refusal:\n    print('refused:', refusal)")
        said = sh(*alone, ask, check=False)
        expect(said.returncode == 0 and "refused:" in said.stdout and "MICROSOFT_PACKAGES=none" in said.stdout,
               f"An image built without the ODBC driver does not say so: {(said.stdout + said.stderr)[-400:]}")
        passed("driver: left out of this image (MICROSOFT_PACKAGES=none), which says so when Azure SQL is asked for")
        return
    expect(there, "The image lacks the ODBC driver or the library it signs in to Microsoft Entra through: "
                  f"{(told.stdout + told.stderr)[-400:]}")
    passed("driver: ODBC Driver 18 is there, with the library it fetches a Microsoft Entra token through")


def check_sign_in(engine: str, tag: str) -> None:
    """The app's own sign-in to Azure SQL runs in the image as far as it can with nobody to sign in to. It reads a
    certificate and its key, made here, and with no network it gives up in seconds and says why. No check signs
    in to Microsoft Entra itself: `catalog check-source` does, on a database of one's own."""
    script = """
import datetime, os, pathlib, time
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from ihub_semantic import azure_auth

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "check")])
now = datetime.datetime.now(datetime.timezone.utc)
made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=90)).sign(key, hashes.SHA256()))
folder = pathlib.Path("/tmp/certs")
folder.mkdir()
(folder / "app.crt").write_bytes(made.public_bytes(serialization.Encoding.PEM))
(folder / "app.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
os.environ.update(CATALOG_AZURE_AUTH="service-principal", CATALOG_AZURE_TENANT_ID="00000000-0000-0000-0000-000000000000",
                  CATALOG_AZURE_CLIENT_ID="00000000-0000-0000-0000-000000000000",
                  CATALOG_AZURE_CLIENT_CERTIFICATE=str(folder / "app.crt"), CATALOG_AZURE_CLIENT_KEY=str(folder / "app.key"))
shown = azure_auth.describe()
print("read", shown["proof"], shown["thumbprint"] == made.fingerprint(hashes.SHA1()).hex().upper())
for auth in azure_auth.UNATTENDED:
    os.environ["CATALOG_AZURE_AUTH"] = auth
    if auth == "managed-identity":
        for name in (azure_auth.CERTIFICATE, azure_auth.KEY, azure_auth.CLIENT):
            del os.environ[name]
    began = time.monotonic()
    try:
        azure_auth.login()
        print(auth, "signed in, with no network")
    except ValueError as refusal:
        print(auth, "refused in", round(time.monotonic() - began), "s:", refusal)
"""
    told = sh(engine, "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", tag, "python", "-c", script,
              check=False)
    said = told.stdout + told.stderr
    expect(told.returncode == 0 and "read certificate True" in said,
           f"The image did not read a service principal's certificate and key: {said[-600:]}")
    waits = {mode: int(seconds) for mode, seconds in re.findall(r"^(\S+) refused in (\d+) s:", said, re.M)}
    expect("service-principal refused" in said and "Could not reach Microsoft Entra" in said,
           f"With no network a service principal's sign-in did not say that Entra is out of reach: {said[-600:]}")
    expect("managed-identity refused" in said and "No managed identity answered here" in said,
           f"With no network a managed identity's sign-in did not say that no Azure resource is here: {said[-600:]}")
    expect(all(seconds <= 60 for seconds in waits.values()),
           f"A sign-in that could reach nobody held on too long: {waits}")
    passed("sign-in: a certificate and its key are read from two files, and with no network a service principal "
           f"and a managed identity say so, within {max(waits.values())} s")


def check_baked(engine: str, tag: str, given: dict[str, str]) -> None:
    """What the app would otherwise download at someone's first request is in the image, and runs there. A
    part the build was told to leave out is not there, and the app does without it and asks nobody."""
    alone = [engine, "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", tag]
    tokenizer, model, runtime = (given.get(name) != "none" for name in BAKED)
    told_app = (json.loads(sh(engine, "image", "inspect", tag).stdout)[0].get("Config") or {}).get("Env") or []
    expect({"TIKTOKEN_OFFLINE=1", "COPILOT_SKIP_CLI_DOWNLOAD=1"} <= set(told_app),
           "The image does not tell the app to download no tokenizer file and no Copilot runtime "
           "(TIKTOKEN_OFFLINE=1, COPILOT_SKIP_CLI_DOWNLOAD=1)")
    seen = []

    count = ("from ihub_core import ModelProfile\n"
             "from ihub_providers.counting import LocalCounter\n"
             "for encoding in ('o200k_base', 'cl100k_base'):\n"
             "    counter = LocalCounter('a-model', ModelProfile(encoding=encoding))\n"
             "    print(encoding, counter.method, counter.text('Which producers hold a licence in Ohio?'))")
    told, how = sh(*alone, "python", "-c", count, check=False), "tokenizer" if tokenizer else "heuristic"
    expect(told.returncode == 0 and re.findall(r"^(\w+) (\w+) [1-9]\d*$", told.stdout, re.M)
           == [("o200k_base", how), ("cl100k_base", how)],
           f"With no network the image did not count tokens by {how}: {(told.stdout + told.stderr)[-600:]}")
    seen.append("tokens are counted with the tokenizer" if tokenizer else
                "tokens are estimated, the image holding no tokenizer file (TOKENIZER_SOURCE=none)")

    if model:
        told = sh(*alone, "python", "-m", "ihub_fastembed", "--fetch", check=False)
        expect(told.returncode == 0 and "384 numbers a text, kept in /opt/fastembed" in told.stdout,
               f"With no network the embedding model in the image did not embed a text: {(told.stdout + told.stderr)[-600:]}")
        seen.append("the in-process model embeds")
    else:
        told = sh(*alone, "python", "-c", "import os; print(os.listdir(os.environ['FASTEMBED_CACHE_PATH']))", check=False)
        expect(told.returncode == 0 and told.stdout.strip() == "[]",
               f"An image built without an embedding model keeps something where one would be: {(told.stdout + told.stderr)[-600:]}")
        seen.append("no embedding model is there (MODEL_SOURCE=none)")

    start = ("from ihub_copilot import runtime_missing, server_runtime\n"
             "print('missing:', runtime_missing())\n"
             "if runtime_missing() is None:\n"
             "    runtime = server_runtime()\n"
             "    runtime.run(runtime.client(), timeout=120)\n"
             "    print('started', runtime.run(runtime.status(), timeout=30)['signed_in'])\n"
             "    runtime.close()")
    told = sh(*alone, "python", "-c", start, check=False)
    if runtime:
        expect(told.returncode == 0 and "missing: None" in told.stdout and "started False" in told.stdout,
               f"With no network the Copilot runtime in the image did not start: {(told.stdout + told.stderr)[-600:]}")
        seen.append("the Copilot runtime starts, signed in to nothing")
    else:
        expect(told.returncode == 0 and "COPILOT_SKIP_CLI_DOWNLOAD" in told.stdout and "started" not in told.stdout,
               "An image built without the Copilot runtime did not say that it has none: "
               f"{(told.stdout + told.stderr)[-600:]}")
        seen.append("the app says that it holds no Copilot runtime (COPILOT_RUNTIME_SOURCE=none)")
    passed(f"baked: with no network and a read-only root, {', '.join(seen)}")


def check_unconfigured(engine: str, tag: str) -> None:
    """No settings at all: the process must come up, and every API request must be refused, personas included."""
    name = f"{PROJECT}-unconfigured-{os.getpid()}"
    ask = ("import json, urllib.request as u, urllib.error as e\n"
           "def status(path, **headers):\n"
           "    try: return u.urlopen(u.Request('http://127.0.0.1:8080' + path, headers=headers), timeout=5).status\n"
           "    except e.HTTPError as answer: return answer.code\n"
           "    except OSError: return 0\n"
           "print(json.dumps([status('/healthz'), status('/api/status'), "
           "status('/api/status', **{'X-User': 'j.doe', 'X-Role': 'developer'})]))")
    sh(engine, "run", "--detach", "--name", name, "--read-only", "--tmpfs", "/tmp", "--volume", "/data", tag)
    try:
        seen = None
        for _ in range(60):
            seen = json.loads(sh(engine, "exec", name, "python", "-c", ask).stdout)
            if seen[0] == 200:
                break
            time.sleep(1)
        expect(seen == [200, 403, 403], "With nothing configured GET /healthz, /api/status and /api/status as a "
                                       f"persona answered {seen}, not [200, 403, 403]")
    finally:
        sh(engine, "rm", "--force", "--volumes", name, check=False)
    passed("unconfigured: the app is up and answers 403 to every API request, a chosen persona included")


def container_health(engine: str, compose: list[str]) -> str:
    identifier = sh(*compose, "ps", "--quiet", "app").stdout.split()[0]
    state = json.loads(sh(engine, "inspect", identifier).stdout)[0]["State"]
    return ((state.get("Health") or state.get("Healthcheck") or {}).get("Status") or "").lower()


def other_address() -> str | None:
    """An address of this machine that is not loopback, to see that the port is not published on it."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # reserved for documentation: nothing is sent, the route is asked
            address = probe.getsockname()[0]
        return None if address.startswith("127.") else address
    except OSError:
        return None


def check_sample(engine: str, keep: bool) -> None:
    compose = [engine, "compose", "--project-name", PROJECT, "--file", "compose.yaml"]
    expect(not listening(), f"Port {PORT} on this machine is in use, perhaps by the sample. Stop it first "
                            "(docker compose down) and run the check again.")
    try:
        sh(*compose, "up", "--detach", "--no-build")
        passed(f"sample: ready {wait_ready():.0f} s after compose up")

        began = time.monotonic()
        while (health := container_health(engine, compose)) != "healthy":
            expect(time.monotonic() - began < 90, f"The container's health check says {health!r} after 90 s")
            time.sleep(2)
        passed("sample: the compose health check, which asks GET /readyz, says healthy")

        published = sh(*compose, "port", "app", PORT).stdout.strip()
        expect(published == f"127.0.0.1:{PORT}", f"The port is published as {published!r}, not 127.0.0.1:{PORT}")
        outside = other_address()
        if outside:
            expect(not listening(outside), f"The app answers on {outside}:{PORT}, beyond this machine")
        passed(f"sample: published on 127.0.0.1:{PORT} only" + (f" (nothing listens on {outside})" if outside else ""))

        status, _, page = request("GET", "/")
        script = re.search(r'src="(/assets/[^"]+\.js)"', page)
        expect(status == 200 and 'id="root"' in page and script, f"GET / answered {status} without the UI's page")
        status, _, bundle = request("GET", script[1])
        expect(status == 200 and len(bundle) > 10_000, f"GET {script[1]} answered {status}, {len(bundle)} characters")
        passed(f"sample: the UI and its script load ({len(bundle) // 1024} KB)")

        status, _, text = request("GET", "/api/status")
        told = json.loads(text)
        expect(status == 200 and told["store"]["kind"] == "sqlite" and told["version"] >= 1
               and not told["llm"]["configured"], f"GET /api/status answered {status}: {text[:300]}")
        version = told["version"]

        answer, progress = ask("How many active licenses are there by state?")
        expect(answer["planner"] == "rules" and answer["row_count"] >= 1 and answer["dialect"] == "sqlite",
               f"The streamed answer has no rows: {json.dumps(answer)[:300]}")
        passed(f"sample: a question is answered over a stream ({progress} progress events, "
               f"{answer['row_count']} rows, no model)")

        inside = sh(*compose, "exec", "-T", "app", "sh", "-c",
                    "id -u; for place in /app /opt/venv /usr/local /home; do touch $place/written 2>/dev/null "
                    "&& echo wrote $place; done; touch /data/written /tmp/written && echo data-and-tmp").stdout.split("\n")
        expect(inside[0] == "10001" and "data-and-tmp" in inside and not [line for line in inside if line.startswith("wrote")],
               f"The container is not user 10001 writing only under /data and /tmp: {inside}")
        passed("sample: user 10001, and only /data and /tmp can be written")

        place = {"licenses": {"x": 12.0, "y": 34.0}}
        status, _, text = request("PUT", "/api/layout/producer_licensing", {"positions": place}, DEVELOPER)
        expect(status == 200, f"PUT /api/layout/producer_licensing answered {status}: {text[:300]}")
        sh(*compose, "down")  # the containers go, the volume stays
        expect(not listening(), "The app still answers after compose down")
        sh(*compose, "up", "--detach", "--no-build")
        wait_ready()
        kept = json.loads(request("GET", "/api/layout/producer_licensing", headers=DEVELOPER)[2])
        again = json.loads(request("GET", "/api/status")[2])["version"]
        expect(kept["positions"] == place and kept["updated_by"] == "j.doe" and again == version,
               f"After new containers the catalog is not what it was: layout {kept}, version {again} (was {version})")
        passed("sample: an edit and the catalog's version are still there after the containers were removed")

        logs = sh(*compose, "logs", "--no-color", "app").stdout
        expect("Traceback (most recent call last)" not in logs, f"The app logged an error:\n{logs[-3000:]}")
        expect("/readyz" not in logs and "/healthz" not in logs, "Answered probes are written to the access log")
        passed("sample: nothing failed in the log, and the probes are not in it")
    except Failed:
        print(sh(*compose, "logs", "--no-color", "--tail", "60", check=False).stdout[-6000:], file=sys.stderr)
        raise
    finally:
        if keep:
            print(f"Left running at {BASE}. Remove it with: {shlex.join([*compose, 'down', '--volumes'])}")
        else:
            sh(*compose, "down", "--volumes", "--remove-orphans", check=False)


# What the login the app reads the source with may do. Run inside the app's container, with its own settings.
READER = """
import json, os, pyodbc
connection = pyodbc.connect(os.environ["CATALOG_SOURCE_DSN"], timeout=10)
told = {"rows": connection.execute("SELECT COUNT(*) FROM clinvar_sample.variants").fetchone()[0], "allowed": []}
for statement in ("CREATE TABLE clinvar_sample.written (id INT)", "DELETE FROM clinvar_sample.variants",
                  "UPDATE clinvar_sample.variants SET gene = gene", "SELECT COUNT(*) FROM ihub.meta"):
    try:
        connection.execute(statement)
        told["allowed"].append(statement)
    except pyodbc.Error:
        pass
    connection.rollback()
print(json.dumps(told))
"""


def check_production_like(engine: str, keep: bool) -> None:
    first, second = 8081, 8082
    compose = [engine, "compose", "--project-name", f"{PROJECT}-production-like",
               "--file", "deploy/compose.production-like.yaml", "--profile", "second"]
    for port in (first, second):
        expect(not listening(port=port), f"Port {port} on this machine is in use. Stop what holds it and run again.")
    try:
        # Builds the SQL Server image with Full-Text Search when it is not there yet, which takes some minutes.
        sh(*compose, "up", "--detach", timeout=3600)
        waited = [wait_ready(300, port) for port in (first, second)]
        passed(f"production-like: two apps ready {max(waited):.0f} s after SQL Server, its logins and the sample were")

        told = [json.loads(request("GET", "/api/status", port=port)[2]) for port in (first, second)]
        expect(all(one["store"] == {"kind": "azure-sql", "schema": "ihub", "host": "sqlserver,1433", "database": "ihub"}
                   for one in told), f"The apps do not keep their state in the SQL Server: {[one['store'] for one in told]}")
        sets = json.loads(request("GET", "/api/changesets", headers=DEVELOPER, port=first)[2])
        expect([one["version"] for one in told] == [1, 1] and sets["total"] == 1
               and sets["items"][0]["status"] == "published",
               f"Two apps started together did not publish the sample once: versions "
               f"{[one['version'] for one in told]}, change sets {[(s['id'], s['status']) for s in sets['items']]}")
        passed("production-like: started together on a store that did not exist, the apps published the sample once")

        answer, progress = ask("Which variants have conflicting classifications for cystic fibrosis?", first)
        expect(answer["dialect"] == "tsql" and answer["row_count"] >= 1,
               f"The question was not answered from SQL Server: {json.dumps(answer)[:300]}")
        passed(f"production-like: a question is answered in T-SQL through the ODBC driver ({answer['row_count']} row)")

        place = {"variants": {"x": 5.0, "y": 6.0}}
        status, _, text = request("PUT", "/api/layout/clinvar", {"positions": place}, DEVELOPER, port=first)
        expect(status == 200, f"PUT /api/layout/clinvar answered {status}: {text[:300]}")
        read = json.loads(request("GET", "/api/layout/clinvar", headers=DEVELOPER, port=second)[2])
        expect(read["positions"] == place, f"The second app does not read the first one's edit: {read}")
        passed("production-like: an edit made through one app is read through the other")

        reader = json.loads(sh(*compose, "exec", "-T", "app", "python", "-c", READER).stdout)
        expect(reader["rows"] >= 1 and reader["allowed"] == [],
               f"The login the app reads the source with can do more than read it: {reader}")
        passed("production-like: the source login reads the sample, and can neither change it nor see the store")

        ports = sh(*compose, "port", "sqlserver", "1433", check=False)
        expect(ports.returncode != 0 or not ports.stdout.strip() or ports.stdout.strip().endswith(":0"),
               f"The SQL Server is published on this machine: {ports.stdout.strip()}")
        for service, port in (("app", first), ("second", second)):
            published = sh(*compose, "port", service, PORT).stdout.strip()
            expect(published == f"127.0.0.1:{port}", f"{service} is published as {published!r}, not 127.0.0.1:{port}")
        passed("production-like: the apps are published on 127.0.0.1 only, and the database on no port at all")

        logs = sh(*compose, "logs", "--no-color", "app", "second").stdout
        expect("Traceback (most recent call last)" not in logs, f"An app logged an error:\n{logs[-3000:]}")
        passed("production-like: nothing failed in the apps' logs")
    except Failed:
        print(sh(*compose, "logs", "--no-color", "--tail", "40", check=False).stdout[-8000:], file=sys.stderr)
        raise
    finally:
        if keep:
            print(f"Left running at http://127.0.0.1:{first} and http://127.0.0.1:{second}. "
                  f"Remove it with: {shlex.join([*compose, 'down', '--volumes'])}")
        else:
            sh(*compose, "down", "--volumes", "--remove-orphans", check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario", nargs="?", default="sample", choices=("sample", "production-like", "all"),
                        help="What to run the image on (default: sample)")
    parser.add_argument("--no-build", action="store_true", help=f"Check {image.IMAGE} as it is, without building it")
    parser.add_argument("--keep", action="store_true", help="Leave the containers running when the check ends")
    parser.add_argument("--sources", type=Path, metavar="FILE", help="Passed to the build: see tools/image.py")
    parser.add_argument("--secret", action="append", default=[], metavar="NAME=FILE",
                        help="Passed to the build: see tools/image.py")
    args = parser.parse_args(argv)
    engine, began = image.engine(args.sources), time.monotonic()
    given = image.sources(args.sources)  # what the image's build is told, which is what it may leave out
    print(f"Checking {image.IMAGE} with {engine}", flush=True)
    try:
        expect(args.scenario == "sample" or given.get("MICROSOFT_PACKAGES") != "none",
               "production-like reads SQL Server through the ODBC driver, and this image is built without it "
               "(MICROSOFT_PACKAGES=none)")
        if not args.no_build:
            arguments = [*(["--sources", str(args.sources)] if args.sources else []),
                         *(word for secret in args.secret for word in ("--secret", secret))]
            expect(image.main(arguments) == 0, "The image did not build")
        check_context(engine, image.bases(given)["base"])
        check_image(engine, image.IMAGE, built=not args.no_build)
        check_driver(engine, image.IMAGE, given.get("MICROSOFT_PACKAGES", ""))
        check_sign_in(engine, image.IMAGE)
        check_baked(engine, image.IMAGE, given)
        check_unconfigured(engine, image.IMAGE)
        if args.scenario in ("sample", "all"):
            check_sample(engine, args.keep)
        if args.scenario in ("production-like", "all"):
            check_production_like(engine, args.keep)
    except Failed as failure:
        print(f"\nFAILED  {failure}", file=sys.stderr)
        return 1
    print(f"Container check passed in {time.monotonic() - began:.0f} s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
