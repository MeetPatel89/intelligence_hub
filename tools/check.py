"""Check the workspace: one stage, several, or everything a change must pass.

    uv run tools/check.py                    lint, private, contracts, packages, app and suite, in that order
    uv run tools/check.py ui image           the stages named, in the order given
    uv run tools/check.py app:1/2            one of two parts of a long stage, each with half of its test files
    uv run tools/check.py --list             every stage, what it checks and what it needs
    uv run tools/check.py --setup stores-sqlserver
                                             first install what the stage needs on this machine

A pipeline runs these same stages (.github/workflows/ci.yml and azure-pipelines.yml, through tools/ci.sh).
The pipeline files say only when to run and on what machine, so a stage that passes here passes there, and
moving to another pipeline product changes no check. FAST is what they run for every push and pull request,
SLOW what they run on a schedule and on demand.

Stages that start containers use Docker or Podman (CONTAINER_ENGINE, here or in .env.build, or whichever is
installed) and remove what they started. --setup is for a pipeline's machine, which starts with nothing: it
installs system packages (Chromium's libraries, the ODBC driver, the library Node.js 26 starts with) and
needs root or sudo. IHUB_CHECK_REPORTS names a directory to write JUnit reports of the test runs to, for a
pipeline to publish.
"""

import argparse
import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

ROOT = Path(__file__).resolve().parent.parent
UI = "apps/catalog/ui"
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
UV = ("uv", "run", "--python", PYTHON, "--frozen")
EVERYTHING = (*UV, "--all-packages", "--all-extras", "python", "-m", "pytest", "-q")
# The password of the databases a stage starts for itself, on a port of this machine only, and removes.
LOCAL_PASSWORD = "Local-only-2022"
STORE_TESTS = ("packages/ihub-semantic/tests/test_storage.py", "packages/ihub-semantic/tests/test_fulltext.py",
               "packages/ihub-semantic/tests/test_source_grants.py")
# The stages long enough to be run in parts, for a job with a time limit: `app:1/2` and `app:2/2` together
# run what `app` runs.
SPLIT = ("app", "suite", "stores-postgresql", "stores-sqlserver")
PART = None  # (k, n) while a stage runs as part k of n


def read_toml(path):
    with path.open("rb") as stream:
        return tomllib.load(stream)


def run(*args, env=None, cwd=ROOT):
    print("+", *(f"{k}={v}" for k, v in (env or {}).items() if "DSN" not in k), " ".join(map(str, args)), flush=True)
    subprocess.run([str(arg) for arg in args], cwd=cwd, check=True, env=dict(os.environ, **(env or {})))


def report(name):
    """Where a test run writes its JUnit report, when a pipeline asked for reports."""
    directory = os.environ.get("IHUB_CHECK_REPORTS")
    if not directory:
        return ()
    Path(directory).mkdir(parents=True, exist_ok=True)
    part = f"-{PART[0]}of{PART[1]}" if PART else ""
    return (f"--junitxml={Path(directory).resolve() / (name + part + '.xml')}",)


def selected(*directories):
    """What a test run is given: the directories, or for part k of n every nth test file in them from the kth."""
    if PART is None:
        return directories
    k, n = PART
    files = sorted(str(path.relative_to(ROOT)) for directory in directories
                   for path in (ROOT / directory).rglob("test_*.py"))
    return tuple(files[k - 1::n])


def tool(name):
    """A script beside this one, as a module (tools/image.py is `tool("image")`)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        return __import__(name)
    finally:
        sys.path.pop(0)


# ---------------------------------------------------------------- the code

def check_core():
    package = ROOT / "packages/ihub-core"
    if read_toml(package / "pyproject.toml")["project"]["dependencies"]:
        raise ValueError("ihub-core must have no runtime dependencies")
    allowed = sys.stdlib_module_names | {"ihub_core"}
    for path in (package / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            else:
                continue
            if any(name.split(".")[0] not in allowed for name in names):
                raise ValueError(f"{path.relative_to(ROOT)}:{node.lineno} imports outside the standard library")


def lint():
    run("uv", "lock", "--check")
    run(*UV, "--all-packages", "ruff", "check", ".")
    check_core()


def private():
    """No tracked file, file name or commit not yet pushed holds a word of this machine's private list."""
    run(sys.executable, "tools/private_words.py")


def contracts():
    run(*UV, "--all-packages", "lint-imports", "--no-cache")


def members():
    """Each distribution of the workspace: its directory and its project table."""
    config = read_toml(ROOT / "pyproject.toml")
    for pattern in config["tool"]["uv"]["workspace"]["members"]:
        for member in sorted(ROOT.glob(pattern)):
            project = read_toml(member / "pyproject.toml")["project"]
            if project["version"] != config["project"]["version"]:
                raise ValueError(f"{project['name']} version differs from the workspace")
            yield member, project


def isolated(member, project):
    """A distribution's tests with only what it declares installed, as a wheel and not as a link to the source."""
    pytest = next(p["version"] for p in read_toml(ROOT / "uv.lock")["package"] if p["name"] == "pytest")
    alone = (*UV, "--isolated", "--no-editable", "--no-dev", "--package", project["name"], "--with", f"pytest=={pytest}")
    tests = ("python", "-m", "pytest", "-q", *selected(str(member.relative_to(ROOT) / "tests")))
    run(*alone, *tests, *report(project["name"]))
    if project["name"] in ("ihub-vectorstore", "ihub-retrieval"):
        run(*alone, "--extra", "numpy", *tests, *report(project["name"] + "-numpy"))


def packages():
    for member, project in members():
        if project["name"] != "catalog-app":
            isolated(member, project)


def app():
    for member, project in members():
        if project["name"] == "catalog-app":
            isolated(member, project)


def suite():
    # The isolated passes run the scale checks on a 1,200-table schema; the full suite on the reference one.
    paths = selected(*read_toml(ROOT / "pyproject.toml")["tool"]["pytest"]["ini_options"]["testpaths"]) if PART else ()
    run(*EVERYTHING, *paths, *report("suite"), env={"IHUB_SCALE": "reference"})


# ---------------------------------------------------------------- the UI

def node_modules():
    """Install the UI's locked dependencies, unless what is installed is already what the lock says."""
    folder = ROOT / UI / "node_modules"
    locked = json.loads((ROOT / UI / "package-lock.json").read_text())["packages"]
    try:
        # npm's own record of what it put in the folder.
        installed = json.loads((folder / ".package-lock.json").read_text())["packages"]
    except (OSError, ValueError):
        installed = None
    if installed is not None and all(
            entry.get("optional") or installed.get(name, {}).get("version") == entry.get("version")
            for name, entry in locked.items() if name):
        return
    if folder.is_symlink():
        # `npm ci` empties the folder first, and here that is someone else's: a worktree's link to a checkout.
        raise SystemExit(f"{folder} is a link to {folder.resolve()}, and what is installed there is not what "
                         "package-lock.json says. Run npm ci where it points, then run this again.")
    run("npm", "--prefix", UI, "ci", "--no-audit", "--no-fund")


def ui():
    node_modules()
    run("npm", "--prefix", UI, "run", "build")


def playwright(env=None):
    reports = os.environ.get("IHUB_CHECK_REPORTS")
    extra = {"PLAYWRIGHT_JUNIT_OUTPUT_FILE": str(Path(reports).resolve() / "browser.xml")} if reports else {}
    run("npx", "playwright", "install", "chromium", cwd=ROOT / UI)
    run("npx", "playwright", "test", *(("--reporter=line,junit",) if reports else ()), cwd=ROOT / UI,
        env={**extra, **(env or {})})


def browser():
    ui()  # the server it starts serves the built UI
    playwright()


def browser_image():
    """The same browser suite, against the image: the server is a container on the suite's own synthetic source."""
    node_modules()
    image = tool("image")
    engine, name, port = image.engine(), f"ihub-check-browser-{os.getpid()}", 18421
    run(sys.executable, "tools/image.py")
    sys.path.insert(0, str(ROOT))
    from samples.producer_licensing.studio_demo import prepare
    with tempfile.TemporaryDirectory(prefix="ihub-browser-") as scratch:
        fixture = prepare(Path(scratch) / "source")
        # The app's user in the container is not this one, and only reads the file.
        fixture.parent.chmod(0o755)
        fixture.chmod(0o644)
        run(engine, "run", "--detach", "--name", name, "--publish", f"127.0.0.1:{port}:8080", "--read-only",
            "--tmpfs", "/tmp", "--volume", "/data", "--volume", f"{fixture.parent}:/source:ro,z",
            "--env", "CATALOG_PROFILE=local", "--env", "CATALOG_SOURCE=sqlite",
            "--env", f"CATALOG_SQLITE_PATH=/source/{fixture.name}", "--env", "CATALOG_IDENTITY_MODE=demo",
            "--env", "CATALOG_COPILOT=off", image.IMAGE)
        try:
            playwright({"IHUB_E2E_BASE_URL": f"http://127.0.0.1:{port}"})
        except BaseException:
            subprocess.run([engine, "logs", "--tail", "60", name], cwd=ROOT)  # what the server said, last
            raise
        finally:
            subprocess.run([engine, "rm", "--force", "--volumes", name], cwd=ROOT, capture_output=True)


# ---------------------------------------------------------------- the image

def image():
    run(sys.executable, "tools/container_check.py", "sample")


def production_like():
    run(sys.executable, "tools/container_check.py", "production-like")


def publish():
    """Push the image built from this commit to the repository IHUB_PUBLISH_IMAGE names, tagged with the commit.

    Off unless that is set. It does not sign in: whoever turns it on signs the engine in first, with a
    credential that only a run on the main branch is given."""
    repository = os.environ.get("IHUB_PUBLISH_IMAGE", "").strip()
    if not repository:
        print("Publishing is off: IHUB_PUBLISH_IMAGE names no image repository.", flush=True)
        return
    image = tool("image")
    engine, commit = image.engine(), image.revision()
    if commit == "unknown" or commit.endswith("-dirty"):
        raise SystemExit("The files an image is built from are not exactly a commit, so nothing is published.")
    label = '{{ index .Config.Labels "org.opencontainers.image.revision" }}'
    built = subprocess.run([engine, "image", "inspect", "--format", label, image.IMAGE], capture_output=True, text=True)
    if built.stdout.strip() != commit:
        raise SystemExit(f"{image.IMAGE} was not built from {commit}. Run the image stage first: what is "
                         "published is what was checked.")
    run(engine, "tag", image.IMAGE, f"{repository}:{commit}")
    run(engine, "push", f"{repository}:{commit}")


# ---------------------------------------------------------------- the app's state on a database server

def wait_for(engine, name, *probe, seconds=180):
    began = time.monotonic()
    while subprocess.run([engine, "exec", name, *probe], capture_output=True).returncode != 0:
        if time.monotonic() - began > seconds:
            raise RuntimeError(f"{name} did not answer within {seconds} s")
        time.sleep(2)


@contextmanager
def test_database(kind):
    """A database of this kind in a container, for tests alone: on a free port of this machine only, capped
    in memory, and removed with what it held when the block ends. Yields the setting that names it."""
    engine = tool("image").engine()
    name = f"ihub-check-{kind}-{os.getpid()}"
    try:
        if kind == "postgresql":
            image = os.environ.get("IHUB_TEST_POSTGRES_IMAGE", "docker.io/library/postgres:17")
            run(engine, "run", "--detach", "--name", name, "--memory", "1g", "--publish", "127.0.0.1::5432",
                "--env", f"POSTGRES_PASSWORD={LOCAL_PASSWORD}", "--env", "POSTGRES_DB=ihub_test", image)
            # Over TCP: the server also answers on its socket while it is still setting itself up.
            wait_for(engine, name, "pg_isready", "--host", "127.0.0.1", "--username", "postgres", "--dbname", "ihub_test")
            run(engine, "exec", name, "psql", "--username", "postgres", "--dbname", "ihub_test", "--quiet",
                "--command", "CREATE EXTENSION IF NOT EXISTS pg_trgm")
            port = published(engine, name, 5432)
            yield {"CATALOG_TEST_STORE_POSTGRES_DSN": f"postgresql://postgres:{LOCAL_PASSWORD}@127.0.0.1:{port}/ihub_test"}
        else:
            # Word search on SQL Server needs Full-Text Search, which the official image leaves out.
            image = os.environ.get("IHUB_TEST_MSSQL_IMAGE")
            if not image:
                image = "ihub-mssql-fts:2022"
                if subprocess.run([engine, "image", "inspect", image], capture_output=True).returncode != 0:
                    run(engine, "build", "--tag", image, "tools/sqlserver-fulltext")
            run(engine, "run", "--detach", "--name", name, "--memory", "3g", "--publish", "127.0.0.1::1433",
                "--env", "ACCEPT_EULA=Y", "--env", f"MSSQL_SA_PASSWORD={LOCAL_PASSWORD}",
                "--env", "MSSQL_MEMORY_LIMIT_MB=2048", image)
            sqlcmd = ("/opt/mssql-tools18/bin/sqlcmd", "-S", "localhost", "-U", "sa", "-P", LOCAL_PASSWORD, "-C", "-b", "-Q")
            wait_for(engine, name, *sqlcmd, "SELECT 1")
            run(engine, "exec", name, *sqlcmd,
                "CREATE DATABASE ihub_test; ALTER DATABASE ihub_test SET ALLOW_SNAPSHOT_ISOLATION ON;")
            port = published(engine, name, 1433)
            yield {"CATALOG_TEST_STORE_MSSQL_DSN":
                   f"Driver={{ODBC Driver 18 for SQL Server}};Server=127.0.0.1,{port};Database=ihub_test;UID=sa;"
                   f"PWD={LOCAL_PASSWORD};Encrypt=yes;TrustServerCertificate=yes"}
    finally:
        subprocess.run([engine, "rm", "--force", "--volumes", name], cwd=ROOT, capture_output=True)


def published(engine, name, port):
    """The port of this machine that a container's port was given."""
    return subprocess.run([engine, "port", name, str(port)], capture_output=True, text=True,
                          check=True).stdout.split()[0].rsplit(":", 1)[1]


def stores(kind):
    """What the app stores holds on this database: the store and word index tests (and, on SQL Server, what a
    source user's grants let the app read), then the whole app suite with its state there instead of in SQLite files."""
    with test_database(kind) as named:
        if PART is None or PART[0] == 1:
            run(*EVERYTHING, *STORE_TESTS, *report(f"stores-{kind}"), env=named)
        run(*EVERYTHING, *selected("apps/catalog/tests"), *report(f"app-on-{kind}"),
            env={**named, "CATALOG_TEST_STORE": kind})


def stores_postgresql():
    stores("postgresql")


def stores_sqlserver():
    stores("azure-sql")


# ---------------------------------------------------------------- what a bare machine lacks

def sudo(*command):
    run(*(() if os.geteuid() == 0 else ("sudo",)), *command)


def setup_node():
    """The library Node.js 26 loads when it starts, on Debian or Ubuntu. Its own builds need libatomic, which a
    machine with no compiler installed does not have, and without it no stage that runs npm starts."""
    node = shutil.which("node")
    if not node:
        return  # a stage that needs Node.js says so itself
    started = subprocess.run([node, "--version"], capture_output=True, text=True)
    if started.returncode != 0 and "libatomic" in started.stderr:
        sudo("apt-get", "update")
        sudo("apt-get", "install", "-y", "--no-install-recommends", "libatomic1")


def setup_browser():
    setup_node()
    node_modules()
    # Chromium and the system libraries it needs; Playwright asks for root itself where it has to.
    run("npx", "playwright", "install", "--with-deps", "chromium", cwd=ROOT / UI)


def microsoft_key(system, version):
    """The file of the key Microsoft signs a distribution's packages with. The repositories it has created since
    April 2025 (Debian 13 and Ubuntu 25.10 onwards) have a newer key than the ones before them."""
    since = {"debian": (13,), "ubuntu": (25, 10)}
    release = tuple(int(part) for part in version.split(".") if part.isdigit())
    return "microsoft-2025.asc" if system in since and release >= since[system] else "microsoft.asc"


def setup_odbc():
    """Microsoft ODBC Driver 18, which the tests reach SQL Server through, on Debian or Ubuntu. This is the
    driver of the machine that runs the tests, as Microsoft's system package: the image has its own, a wheel."""
    if shutil.which("odbcinst") and "ODBC Driver 18" in subprocess.run(["odbcinst", "-q", "-d"], capture_output=True,
                                                                         text=True).stdout:
        return
    release = dict(line.rstrip().split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    system, version, codename = (release[key].strip('"') for key in ("ID", "VERSION_ID", "VERSION_CODENAME"))
    source = os.environ.get("MICROSOFT_PACKAGES", "https://packages.microsoft.com").rstrip("/")
    repository = f"{source}/{system}/{version}/prod"
    lists = [Path("/etc/apt/sources.list"), *Path("/etc/apt/sources.list.d").glob("*")]
    # A machine that already names this repository keeps its own entry: a second one with another key is
    # an error to apt, not a duplicate.
    if not any(repository in path.read_text(errors="ignore") for path in lists if path.is_file()):
        sudo("install", "-m", "0644", ROOT / "tools/keys" / microsoft_key(system, version),
             "/usr/share/keyrings/microsoft-prod.asc")
        line = f"deb [signed-by=/usr/share/keyrings/microsoft-prod.asc] {repository} {codename} main"
        sudo("sh", "-c", f"echo '{line}' > /etc/apt/sources.list.d/microsoft-prod.list")
    sudo("apt-get", "update")
    sudo("env", "ACCEPT_EULA=Y", "apt-get", "install", "-y", "--no-install-recommends", "msodbcsql18")


# name: (what runs, what a bare machine needs first, what it checks, what it needs)
STAGES = {
    "lint": (lint, None, "uv.lock is current, ruff passes, ihub-core imports only the standard library", ""),
    "private": (private, None, "no tracked file, file name or commit not yet pushed holds a word of this machine's "
                "private list (tools/private_words.py), where it has one", ""),
    "contracts": (contracts, None, "the import contracts between the packages hold", ""),
    "packages": (packages, None, "each library's tests, with only what it declares installed", ""),
    "app": (app, None, "the application's tests, installed as a deployment installs it", ""),
    "suite": (suite, None, "every test together, on the reference schema of 10,000 tables", ""),
    "ui": (ui, setup_node, "the UI's style check, TypeScript and build", "Node.js"),
    "image": (image, None, "the image builds, and runs on the sample as compose.yaml runs it",
              "Docker or Podman with compose"),
    "production-like": (production_like, None, "the image on SQL Server, with two apps on one store",
                        "Docker or Podman with compose, 4 GB of memory"),
    "stores-postgresql": (stores_postgresql, None, "the store tests and the application's tests with its state "
                          "on PostgreSQL", "Docker or Podman"),
    "stores-sqlserver": (stores_sqlserver, setup_odbc, "the store tests and the application's tests with its "
                         "state on SQL Server", "Docker or Podman, ODBC Driver 18, 4 GB of memory"),
    "browser": (browser, setup_browser, "the browser suite, on a server started from this checkout",
                "Node.js, Chromium"),
    "browser-image": (browser_image, setup_browser, "the browser suite, on the image", "Node.js, Chromium, "
                      "Docker or Podman"),
    "publish": (publish, None, "nothing: it pushes the image the image stage built, where IHUB_PUBLISH_IMAGE says",
                "the image stage, and an engine signed in to that registry"),
}
DEFAULT = ("lint", "private", "contracts", "packages", "app", "suite")
FAST = ("lint", "private", "contracts", "packages", "app", "ui", "image")
SLOW = ("suite", "stores-postgresql", "stores-sqlserver", "browser-image", "production-like")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stages", nargs="*", metavar="stage", help=f"Any of: {', '.join(STAGES)}")
    parser.add_argument("--list", action="store_true", help="Describe every stage and stop")
    parser.add_argument("--setup", action="store_true",
                        help="First install what the named stages need on a bare machine (root or sudo)")
    args = parser.parse_args(argv)
    if args.list:
        for name, (_, _, checks, needs) in STAGES.items():
            group = "every push" if name in FAST else "scheduled" if name in SLOW else "on request"
            print(f"{name:18} [{group}] {checks}." + (f" Needs {needs}." if needs else ""))
        return 0
    chosen = []
    for word in args.stages or DEFAULT:
        name, colon, part = word.partition(":")
        if name not in STAGES:
            parser.error(f"unknown stage {name}. Choose from: {', '.join(STAGES)}")
        k, _, n = part.partition("/")
        if colon and not (name in SPLIT and k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
            parser.error(f"{word}: a part is written K/N, as in app:1/2, and these stages have parts: {', '.join(SPLIT)}")
        chosen.append((word, name, (int(k), int(n)) if colon else None))
    global PART
    for word, name, part in chosen:
        stage, setup, _, _ = STAGES[name]
        print(f"== {word}", flush=True)
        began = time.monotonic()
        if args.setup and setup:
            setup()
        PART = part
        try:
            stage()
        finally:
            PART = None
        print(f"== {word} passed in {time.monotonic() - began:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
