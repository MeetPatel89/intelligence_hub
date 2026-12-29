"""The files an image is built from keep their promises: the build file names no address and a machine gives
each by a listed name, nothing private can enter a build, and one file builds under Docker and Podman."""
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
import types

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = (ROOT / "Dockerfile").read_text()
PACKAGES = (ROOT / "tools/container/system_packages.sh").read_text()  # the step that installs system packages
URL = re.compile(r"https?://[^\s\"'`<>)\]]+")


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"ihub_tool_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


image = load_tool("image")
check = load_tool("container_check")
ARGUMENTS = image.arguments()  # what a machine may tell a build, each with the Dockerfile's default
BASES = image.bases({})        # the image each stage starts from, when a machine says nothing
# Each name's public default, as the example of a machine's file shows it.
SHOWN = dict(re.findall(r"^# ([A-Z_]+)=(\S.*)$", (ROOT / image.EXAMPLE).read_text(), re.M))


@pytest.fixture(autouse=True)
def no_build_settings_of_this_machine(monkeypatch):
    monkeypatch.delenv("IHUB_BUILD_SOURCES", raising=False)
    monkeypatch.delenv("IHUB_BUILD_SECRETS", raising=False)
    # Nor the file a developer keeps in the checkout: a test reads the one it wrote, or none.
    monkeypatch.setattr(image, "MACHINE", ".env.build.of-no-machine")


def strings(value):
    """Every key and value of a parsed YAML document that is text."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def instructions(text):
    """A Dockerfile's instructions, comments dropped and continued lines joined."""
    kept = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [line.strip() for line in re.sub(r"\\\n", " ", "\n".join(kept)).splitlines() if line.strip()]


def stages(text):
    """The instructions of each stage of a Dockerfile, by the stage's name."""
    found, name = {}, None
    for line in instructions(text):
        if started := re.fullmatch(r"FROM \S+ AS (\w+)", line):
            name = started[1]
            found[name] = []
        elif name:
            found[name].append(line)
    return found


def test_the_build_file_names_no_address_and_a_machine_gives_each_by_a_listed_name():
    # What the image is built from is the Dockerfile's to say, and where that is fetched is a machine's. So
    # nothing a build reads names an address, but the apt source of Microsoft's repository, which no tool
    # knows by itself.
    read = [ROOT / "Dockerfile", *sorted(path for path in (ROOT / "tools/container").iterdir()
                                         if path.is_file() and path.suffix != ".asc")]
    named = {path.name: URL.findall(path.read_text()) for path in read}
    assert {name: found for name, found in named.items() if found} == {
        "microsoft-prod.sources": [f"{SHOWN['MICROSOFT_PACKAGES']}/debian/13/prod"]}
    assert len(read) >= 7  # the build file, its helpers and the apt source are still what is looked at
    # An image the build starts from has its public name for a default, and a choice its usual way. Every
    # other source has none: left out, the tool that fetches from it uses its own.
    defaults = {name: default for name, default in ARGUMENTS.items() if default}
    assert set(defaults) == {*image.IMAGES, *image.CHOICES}
    assert [defaults[name].split("/")[0] for name in image.IMAGES] == ["docker.io", "docker.io", "ghcr.io"]
    assert all(defaults[name] == ways[0] for name, ways in image.CHOICES.items())
    assert {name for name, default in ARGUMENTS.items() if not default} == {
        "NPM_REGISTRY", "PYTHON_INDEX", "DEBIAN_MIRROR", "MICROSOFT_PACKAGES", "TOKENIZER_SOURCE", "MODEL_SOURCE",
        "COPILOT_RUNTIME_SOURCE"}
    # The example lists each of them, and the two lines that are for the tools, with its public default.
    assert set(SHOWN) == set(ARGUMENTS) | set(image.OWN)
    assert all(SHOWN[name] == default for name, default in ARGUMENTS.items() if default)
    # Copied as it is, the example changes nothing: each of its lines is a comment.
    assert image.read(ROOT / image.EXAMPLE) == {}


def test_the_public_defaults_the_example_shows_are_the_ones_the_tools_use():
    # No build is told these addresses: each tool has its own. The example shows them so that someone behind
    # a proxy knows what to stand in for, and these are the places that say the same.
    assert f'registry = "{SHOWN["PYTHON_INDEX"]}"' in (ROOT / "uv.lock").read_text()
    packages = json.loads((ROOT / "apps/catalog/ui/package-lock.json").read_text())["packages"]
    fetched = [entry["resolved"] for entry in packages.values() if "resolved" in entry]
    assert fetched and all(address.startswith(SHOWN["NPM_REGISTRY"]) for address in fetched)
    encodings = pytest.importorskip("tiktoken_ext.openai_public")
    assert f'"{SHOWN["TOKENIZER_SOURCE"]}/encodings/' in inspect.getsource(encodings)


def load_helper(name):
    spec = importlib.util.spec_from_file_location(f"container_{name}", ROOT / "tools/container" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_proxy_of_the_tokenizer_source_is_asked_for_the_same_path(monkeypatch):
    pytest.importorskip("tiktoken")
    helper = load_helper("bake_tokenizer")
    public = f"{SHOWN['TOKENIZER_SOURCE']}/encodings/o200k_base.tiktoken"
    asked = []
    monkeypatch.setattr(helper.load, "read_file", lambda address: asked.append(address) or b"")
    # tiktoken asks for an encoding at its public address, whatever reads the file.
    monkeypatch.setattr(helper.tiktoken, "get_encoding", lambda name: helper.load.read_file(public))
    monkeypatch.delenv("TOKENIZER_SOURCE", raising=False)
    helper.main(["o200k_base"])
    monkeypatch.setenv("TOKENIZER_SOURCE", "")  # what a build that was given no source passes
    helper.main(["o200k_base"])
    monkeypatch.setenv("TOKENIZER_SOURCE", "https://packages.example.test/tokenizers/")
    helper.main(["o200k_base"])
    assert asked == [public, public, "https://packages.example.test/tokenizers/encodings/o200k_base.tiktoken"]


def test_a_proxy_of_the_model_source_is_told_who_asks_with_the_builds_password_as_a_token(tmp_path, monkeypatch):
    fetcher = pytest.importorskip("ihub_fastembed.__main__")
    helper = load_helper("bake_model")
    fetched = []

    def fetch(arguments):
        fetched.append((arguments, os.environ.get("HF_ENDPOINT"), os.environ.get("HF_TOKEN")))

    monkeypatch.setattr(fetcher, "main", fetch)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("MODEL_SOURCE", "HF_ENDPOINT", "HF_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    # With no source the client is left to Hugging Face, and is given no token of anyone's.
    helper.main(["/opt/fastembed"])
    monkeypatch.setenv("MODEL_SOURCE", "")
    helper.main(["/opt/fastembed"])
    assert fetched == [(["--fetch", "--to", "/opt/fastembed"], None, None)] * 2
    # A proxy without a login is asked, and still given no token.
    monkeypatch.setenv("MODEL_SOURCE", "https://packages.example.test/models/hub/")
    helper.main(["/opt/fastembed"])
    assert fetched[-1][1:] == ("https://packages.example.test/models/hub", None)
    # The client reads no .netrc, so the build's password for that host is its token: for that host alone.
    secret = tmp_path / ".netrc"
    secret.write_text("machine other.example.test login build password for-another-host\n")
    secret.chmod(0o600)
    monkeypatch.delenv("HF_ENDPOINT")
    helper.main(["/opt/fastembed"])
    assert fetched[-1][2] is None
    secret.write_text("machine other.example.test login build password for-another-host\n"
                      "machine packages.example.test login build password the-builds-token\n")
    helper.main(["/opt/fastembed"])
    assert fetched[-1][1:] == ("https://packages.example.test/models/hub", "the-builds-token")
    # The image is built with this helper, and with the credentials it reads.
    (step,) = [line for line in instructions(DOCKERFILE) if "bake_model.py /opt/fastembed" in line]
    assert "--mount=type=secret,id=netrc,target=/root/.netrc" in step and 'MODEL_SOURCE="${MODEL_SOURCE}"' in step


def test_a_part_a_build_leaves_out_is_an_empty_folder_and_the_app_is_told_to_download_none(tmp_path, monkeypatch, capsys):
    # A build that reaches no tokenizer source, no model source or no Copilot releases says "none" for it. Each
    # step then fetches nothing and leaves its folder there, empty, for the image to copy.
    def fetched(*arguments, **options):
        raise AssertionError("a part that was left out was asked for")

    tokenizer = load_helper("bake_tokenizer")
    monkeypatch.setattr(tokenizer.tiktoken, "get_encoding", fetched)
    monkeypatch.setattr(pytest.importorskip("ihub_fastembed.__main__"), "main", fetched)
    monkeypatch.setattr(pytest.importorskip("ihub_copilot"), "Runtime", fetched)
    for name in image.WITHOUT:
        monkeypatch.setenv(name, "none")
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "tiktoken"))
    monkeypatch.setenv("COPILOT_CLI_EXTRACT_DIR", str(tmp_path / "copilot"))
    tokenizer.main(["o200k_base", "cl100k_base"])
    load_helper("bake_model").main([str(tmp_path / "fastembed")])
    load_helper("bake_copilot").main()
    for folder in ("tiktoken", "fastembed", "copilot"):
        assert (tmp_path / folder).is_dir() and not list((tmp_path / folder).iterdir())
        assert f"COPY --from=build /opt/{folder} /opt/{folder}" in instructions(DOCKERFILE)
    said = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in said] == ["TOKENIZER_SOURCE=none", "MODEL_SOURCE=none",
                                                     "COPILOT_RUNTIME_SOURCE=none"]

    # A container cannot keep what it downloads, so the image tells the app to download neither part: it
    # estimates token counts, and offers Copilot to nobody, where the build left them out.
    told = [line for line in instructions(DOCKERFILE) if line.startswith("ENV PATH=")][0].split()
    assert {"TIKTOKEN_CACHE_DIR=/opt/tiktoken", "TIKTOKEN_OFFLINE=1", "COPILOT_CLI_EXTRACT_DIR=/opt/copilot",
            "COPILOT_SKIP_CLI_DOWNLOAD=1", "FASTEMBED_CACHE_PATH=/opt/fastembed"} <= set(told)
    # Another fastembed model is still downloaded to a folder a deployment gives, so that is not turned off.
    assert not any(word.startswith(("FASTEMBED_OFFLINE", "HF_HUB_OFFLINE")) for word in told)

    # The build says what its image is without, in the words of whoever will run it.
    assert set(image.WITHOUT) == {name for name, words in image.WORDS.items() if "none" in words}
    assert image.left_out({}) == image.left_out({"MODEL_SOURCE": "https://packages.example.test/models"}) == []
    assert image.left_out({"COPILOT_RUNTIME_SOURCE": "none", "TOKENIZER_SOURCE": "none", "UV_FROM": "base"}) == [
        "without tokenizer files: token counts are estimates (TOKENIZER_SOURCE=none)",
        "without the Copilot runtime: nobody is offered their own Copilot (COPILOT_RUNTIME_SOURCE=none)"]
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    mine = tmp_path / "build.env"
    mine.write_text("MODEL_SOURCE=none\nMICROSOFT_PACKAGES=none\n")
    assert image.main(["--print", "--sources", str(mine)]) == 0
    printed = capsys.readouterr().out
    assert "--build-arg MODEL_SOURCE=none" in printed
    assert "  without an embedding model: fastembed:default finds no files in it (MODEL_SOURCE=none)\n" in printed
    assert "  without the ODBC driver: it reaches no Azure SQL or SQL Server (MICROSOFT_PACKAGES=none)\n" in printed
    # The check of an image is told the same lines, and expects of each part what the build was told.
    assert set(check.BAKED) == set(image.WITHOUT) - {"MICROSOFT_PACKAGES"}


def test_each_step_finds_the_builds_credentials_in_its_own_home():
    # A tool looks for its credentials in its home. A step that is given another home, and the credentials in
    # the first one, asks a proxy without them and is refused. Nor is root's home the same in every image, so
    # a stage that reads a secret there says where that is.
    looked = []
    for name, steps in stages(DOCKERFILE).items():
        said = [line.split("=", 1)[1] for line in steps if line.startswith("ENV HOME=")]
        for step in steps:
            for secret, kept in (("netrc", ".netrc"), ("npmrc", ".npmrc")):
                mounted = re.search(rf"--mount=type=secret,id={secret},target=(\S+)", step)
                if mounted and not mounted[1].startswith("/etc/apt/"):  # apt is told its own way, and has no home
                    home = re.search(r"\bHOME=(\S+)", step)
                    assert home or said == ["/root"], name
                    assert steps.index(step) > steps.index("ENV HOME=/root") > steps.index("USER 0:0"), name
                    looked.append((mounted[1], f"{home[1] if home else said[0]}/{kept}"))
    assert len(looked) >= 6 and all(mounted == read for mounted, read in looked), looked
    assert ("/root/.npmrc", "/root/.npmrc") in looked
    assert ("/tmp/.netrc", "/tmp/.netrc") in looked  # the Copilot runtime's step, which is given a home


def test_the_build_syncs_dependencies_before_source_and_exports_only_for_another_index(tmp_path):
    steps = stages(DOCKERFILE)["build"]
    dependencies, workspace = [step for step in steps if "uv sync" in step]
    assert "UV_PROJECT_ENVIRONMENT=/opt/venv" in DOCKERFILE
    assert steps.index(dependencies) < steps.index("COPY packages packages") < steps.index(workspace)
    assert steps.index(workspace) < steps.index("COPY plugins plugins")
    default, alternate = " ".join(dependencies.split()).split(" else ")
    assert 'if [ -z "${PYTHON_INDEX}" ]; then uv sync' in default
    assert "uv sync --frozen --no-dev --no-install-workspace --package catalog-app ${driver:-}" in default
    assert 'export UV_DEFAULT_INDEX="${PYTHON_INDEX}"' in alternate
    assert alternate.index("uv export") < alternate.index("uv pip install")
    assert "--require-hashes --no-deps --requirement /tmp/locked.txt" in alternate
    assert "uv sync --frozen --no-dev --no-editable --package catalog-app ${driver:-}" in workspace
    copied = [step for step in steps[:steps.index(dependencies)] if step.startswith("COPY ") and "--from=" not in step]
    assert copied == ["COPY pyproject.toml uv.lock ./", "COPY apps/catalog/pyproject.toml apps/catalog/"]
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    for name in ("pyproject.toml", "uv.lock", "apps/catalog/pyproject.toml"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())

    # Both commands must work with just these three files, before any library project is present.
    run = subprocess.run([uv, "sync", "--frozen", "--no-dev", "--no-install-workspace", "--package", "catalog-app",
                          "--extra", "odbc-driver", "--offline", "--dry-run", "--python", sys.executable],
                         cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr

    def pins(folder):
        run = subprocess.run([uv, "export", "--quiet", "--frozen", "--no-dev", "--no-emit-workspace", "--package",
                              "catalog-app", "--extra", "odbc-driver"], cwd=folder, capture_output=True, text=True)
        assert run.returncode == 0, run.stderr
        return [line for line in run.stdout.splitlines() if not line.startswith("#")]

    # The same pins and hashes as the whole checkout gives.
    assert pins(tmp_path) == pins(ROOT) and sum("==" in line for line in pins(tmp_path)) > 50


def test_the_copilot_runtime_is_read_from_where_the_locked_sdk_would_read_it(monkeypatch):
    # The SDK names GitHub's releases itself, and a build behind a proxy gives it another address in their
    # place. The example shows the SDK's own: a new SDK that moves its runtime fails here, not in that build.
    version = pytest.importorskip("copilot._cli_version")
    monkeypatch.delenv("COPILOT_CLI_DOWNLOAD_BASE_URL", raising=False)
    release = f"v{version.CLI_VERSION}"
    assert version.get_download_url(version.CLI_VERSION, "file") == f"{SHOWN['COPILOT_RUNTIME_SOURCE']}/{release}/file"
    # The image is told where each baked file is, and nothing else about either.
    assert re.search(r"^\s+FASTEMBED_CACHE_PATH=/opt/fastembed\b", DOCKERFILE, re.M)
    assert re.search(r"^\s+COPILOT_CLI_EXTRACT_DIR=/opt/copilot\b", DOCKERFILE, re.M)


def test_each_image_a_build_starts_from_is_an_argument_and_the_build_says_what_it_must_hold():
    started = [found[1] for line in instructions(DOCKERFILE) if (found := re.fullmatch(r"FROM (\S+) AS \w+", line))]
    built = stages(DOCKERFILE)
    assert len(started) == len(built) == sum(line.startswith("FROM ") for line in instructions(DOCKERFILE))
    # A stage starts from an earlier one, or from an image that is an argument and nothing more: a machine
    # whose registry holds that image under another name or tag says so, and this file does not change.
    picked = "uv_${UV_FROM}"
    assert [base for base in started if base not in built and base != picked] == [
        "${PYTHON_IMAGE}", "${UV_IMAGE}", "${NODE_IMAGE}"]
    assert picked in started and {f"uv_{way}" for way in image.CHOICES["UV_FROM"]} <= set(built)
    assert all(re.fullmatch(r"\w+", source) for source in re.findall(r"--from=(\S+)", DOCKERFILE))
    # Python is written once, for the stage that builds and the one that runs.
    assert BASES == {"base": ARGUMENTS["PYTHON_IMAGE"], "uv_image": ARGUMENTS["UV_IMAGE"], "ui": ARGUMENTS["NODE_IMAGE"]}
    for reference in BASES.values():
        # Podman does not guess a registry for a short name, and "latest" is a different image tomorrow.
        assert image.unnamed(reference) is None and not reference.endswith(":latest"), reference

    # An image's name no longer says what it holds, so the build does, with the versions the public images
    # have: it stops, and says why, on another Python, another Debian, another Node.js or an older uv.
    python, release = re.fullmatch(r".*/python:(\d+\.\d+)-slim-(\w+)", BASES["base"]).groups()
    debian = {"bookworm": "12", "trixie": "13"}[release]
    node = re.fullmatch(r".*/node:(\d+)-\w+-slim", BASES["ui"])[1]
    uv = BASES["uv_image"].rsplit(":", 1)[1]
    check = built["base"][1]  # before anything is installed on it, or built from it
    assert built["base"][0] == "USER 0:0" and "PYTHON_IMAGE holds Python ${python} on " in check
    assert (f'[ "${{python}}" != {python} ] || [ "${{ID:-}}" != debian ] || [ "${{VERSION_ID:-}}" != {debian} ]' in check
            and f"is built on Python {python} on Debian {debian}." in check and "exit 1" in check)
    check = next(line for line in built["ui"] if line.startswith("RUN"))
    assert (f"v{node}.*) ;;" in check and f"NODE_IMAGE holds Node.js ${{found}}. The UI is built with Node.js {node}." in check
            and "exit 1" in check)
    check = next(line for line in built["build"] if line.startswith("RUN"))
    assert built["build"].index(check) == built["build"].index("COPY --from=uv /uv /usr/local/bin/uv") + 1
    assert (f"printf '%s\\n' {uv} \"${{found}}\" | sort -V | head -n 1)\" != {uv} ]" in check
            and f"It needs uv {uv} or newer." in check and "exit 1" in check)
    # The Python that was checked is the one the environment is made for, wherever the image keeps it.
    assert 'uv venv --python "$(command -v python3)" /opt/venv' in DOCKERFILE and "python3 -c" in built["base"][1]

    # uv is the one of its own image, or the one a machine's Python image holds already. The stage that is not
    # picked is not built, so a machine that takes uv from its Python image never pulls another.
    assert built["uv_image"] == [] and built["uv"] == []
    assert built["uv_base"][-1].endswith('PYTHON_INDEX="${PYTHON_INDEX}" sh /tmp/uv_from_base.sh /tmp/uv.txt /uv')
    own = {"PYTHON_IMAGE": "registry.example.test/approved/python:3.14-slim", "UV_FROM": "base"}
    assert image.bases(own) == {"base": own["PYTHON_IMAGE"], "ui": ARGUMENTS["NODE_IMAGE"]}
    assert image.bases({"UV_IMAGE": "registry.example.test/tools/uv:0.10.8"})["uv_image"] == "registry.example.test/tools/uv:0.10.8"

    # The example and the guide show the public images, and no image of another version than they hold.
    for told in (ROOT / image.EXAMPLE, ROOT / "docs/workspace.md"):
        text = told.read_text()
        assert all(reference in text for reference in BASES.values()), told.name
        assert {tag.split("-")[0] for tag in re.findall(r"\bpython:(\d[\w.-]*)", text)} == {python}, told.name
        assert {tag.split("-")[0] for tag in re.findall(r"\bnode:(\d[\w.-]*)", text)} == {node}, told.name


def test_uv_from_the_python_image_is_the_one_it_holds_or_the_pinned_one_from_the_index(tmp_path):
    # A machine that takes uv from its Python image pulls no image of uv. Where that image holds none, or an
    # older one than the build is written for, its own pip installs that version from the Python index.
    steps = stages(DOCKERFILE)["uv_base"]
    assert steps[:3] == ["USER 0:0", "ENV HOME=/root", "ARG PYTHON_INDEX"] and len(steps) == 4
    for mounted in ("--mount=type=bind,source=tools/container/uv_from_base.sh,target=/tmp/uv_from_base.sh",
                    "--mount=type=bind,source=tools/container/uv.txt,target=/tmp/uv.txt",
                    "--mount=type=secret,id=netrc,target=/root/.netrc",
                    "--mount=type=secret,id=ca,target=/run/secrets/ca"):
        assert mounted in steps[3]
    # It is installed in a stage of its own: the image that runs starts from the Python image as it came.
    assert [name for name, lines in stages(DOCKERFILE).items() if any("uv_from_base.sh" in line for line in lines)] == ["uv_base"]
    # The version is the one of uv's own image, written with the hash of every file of it, so the file that
    # is installed is the one published, whichever index served it.
    version = BASES["uv_image"].rsplit(":", 1)[1]
    pinned = ROOT / "tools/container/uv.txt"
    requirement = [line for line in pinned.read_text().splitlines() if not line.startswith("#")]
    assert requirement[0] == f"uv=={version} \\" and len(requirement) > 2
    assert all(re.fullmatch(r"    --hash=sha256:[0-9a-f]{64}", line.removesuffix(" \\")) for line in requirement[1:])
    script = ROOT / "tools/container/uv_from_base.sh"
    text = script.read_text()
    assert subprocess.run(["sh", "-n", str(script)]).returncode == 0
    assert 'if [ -s /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi' in text

    # The script, run here with stand-ins for uv and for the image's Python, and with no other program of
    # this machine than the few it calls.
    tools, log = tmp_path / "bin", tmp_path / "pip.log"
    tools.mkdir()
    for name in ("sh", "sed", "cut", "sort", "head", "cp", "rm", "mktemp", "mkdir"):
        (tools / name).symlink_to(shutil.which(name))

    def program(path, body):
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    program(tmp_path / "installed", f'echo "uv {version}"')
    python = (f'echo "${{PIP_INDEX_URL:-}}|$*" >> {log}\n'
              'if [ "$3" = --version ]; then exit "${PIP_MISSING:-0}"; fi\n'
              'if [ -n "${INDEX_REFUSES:-}" ]; then exit 1; fi\n'
              'while [ $# -gt 1 ]; do\n'
              f'    if [ "$1" = --target ]; then mkdir "$2/bin"; cp {tmp_path / "installed"} "$2/bin/uv"; fi\n'
              '    shift\n'
              'done')
    program(tools / "python3", python)

    def run(held, **settings):
        (tools / "uv").unlink(missing_ok=True)
        if held:
            program(tools / "uv", f'echo "uv {held} (0123abc 2026-01-01)"')
        log.unlink(missing_ok=True)
        target = tmp_path / "uv"
        target.unlink(missing_ok=True)
        ran = subprocess.run(["sh", str(script), str(pinned), str(target)], capture_output=True, text=True,
                             env={"PATH": str(tools), **settings})
        got = subprocess.run([str(target)], capture_output=True, text=True).stdout.split()[1] if target.exists() else None
        return ran, got, log.read_text().splitlines() if log.exists() else []

    # The one it holds is used when it is that version or a newer one, and pip is not asked.
    for held in (version, "0.14.0", "1.2.0"):
        ran, got, asked = run(held)
        assert (ran.returncode, got, asked) == (0, held, []), ran.stderr
        assert ran.stdout == f"The Python image holds uv {held}, which the build uses.\n"
    # An older one, compared as a version and not as text, or none: the pinned one is installed, from pip's
    # own index when the build names none, with nothing accepted that is not written in the file.
    install = "-m pip install --quiet --no-input --no-deps --require-hashes --only-binary :all: --target "
    for held, said in (("0.9.5", f"holds uv 0.9.5, and the build needs {version} or newer."), (None, "holds no uv.")):
        ran, got, asked = run(held)
        assert (ran.returncode, got) == (0, version), ran.stderr
        assert ran.stdout.splitlines() == [f"The Python image {said}", f"Installing uv {version} from the Python index.",
                                           f"uv {version}"]
        assert asked[0] == "|-m pip --version" and asked[1].startswith(f"|{install}") and len(asked) == 2
        assert asked[1].endswith(f" --requirement {pinned}")
    ran, got, asked = run(None, PYTHON_INDEX="https://packages.example.test/pypi/simple")
    assert got == version and asked[1].startswith(f"https://packages.example.test/pypi/simple|{install}")
    # An index that refuses, as one behind a login does without it, stops the build with what to check.
    ran, got, asked = run(None, INDEX_REFUSES="1")
    assert ran.returncode == 1 and got is None and len(asked) == 2
    assert "check PYTHON_INDEX and the secrets it is reached with: netrc for its login, ca for its authority." in ran.stderr
    # An image with neither uv nor pip stops the build, which says what to give it instead.
    ran, got, asked = run(None, PIP_MISSING="1")
    assert ran.returncode == 1 and got is None and asked == ["|-m pip --version"]
    assert "which has none. Give the build an image of uv instead: UV_FROM=image, with UV_IMAGE." in ran.stderr


def test_the_build_file_keeps_to_what_docker_and_podman_both_do():
    assert not re.search(r"^#\s*syntax\s*=", DOCKERFILE, re.M)
    lines = instructions(DOCKERFILE)
    # The OCI image format has no health check: whatever runs a container asks GET /readyz.
    assert not any(line.startswith("HEALTHCHECK") for line in lines)
    # An image of a machine's own may run as a user of its own, so a stage that runs a step says who runs it
    # before anything else: root, while the image is built.
    built = stages(DOCKERFILE)
    for name, steps in built.items():
        if any(step.startswith("RUN") for step in steps):
            assert steps[0] == "USER 0:0", name
    # What runs is not root: by number, so an engine can tell without the image's passwd, and in group 0
    # with /data. Nothing is run after that is said.
    users = [(name, step) for name, steps in built.items() for step in steps if step.startswith("USER")]
    assert users[-1] == (list(built)[-1], "USER 10001:0") and {step for _, step in users[:-1]} == {"USER 0:0"}
    last = built[users[-1][0]]
    assert not [step for step in last[last.index("USER 10001:0"):] if step.startswith(("RUN", "COPY"))]
    assert any("chown 10001:0 /data" in line and "chmod 0770 /data" in line for line in lines)
    assert 'CMD ["catalog", "serve", "--host", "0.0.0.0", "--port", "8080"]' in lines
    # A base image may set NODE_ENV=production, which would leave out what the UI is built with.
    assert any(re.search(r"\bnpm ci --include=dev\b", line) for line in built["ui"])


def test_an_unconfigured_container_refuses_api_requests():
    # The app's own default lets any caller choose a role, which is right on a laptop and nowhere else.
    assert re.search(r"^\s+CATALOG_IDENTITY_MODE=trusted_proxy\b", DOCKERFILE, re.M)


def test_credentials_reach_a_build_only_as_secrets():
    lines = instructions(DOCKERFILE)
    mounted = set(re.findall(r"--mount=type=secret,id=(\w+)", DOCKERFILE))
    assert mounted == set(image.SECRETS)
    # A build argument or an image setting is readable by whoever has the image, so none is a credential.
    settings = [name for line in lines if line.startswith(("ARG ", "ENV "))
                for name in re.findall(r"(?:^\w+ |\s)(\w+)(?:=|$)", line)]
    assert "PYTHON_INDEX" in settings and "CATALOG_IDENTITY_MODE" in settings
    secret_words = {"TOKEN", "PASSWORD", "SECRET", "KEY", "CREDENTIAL", "CREDENTIALS", "NETRC", "AUTH", "USERNAME"}
    assert not [name for name in settings if secret_words & set(name.upper().split("_"))]


def packages_step():
    """The one step of the Dockerfile that installs system packages, which a script beside it carries out."""
    (step,) = [line for line in instructions(DOCKERFILE) if line.startswith("RUN") and "system_packages.sh" in line]
    return step


def test_system_packages_are_installed_by_one_step_that_a_machine_can_point_elsewhere():
    step = packages_step()
    assert not [line for line in instructions(DOCKERFILE) if "apt-get" in line]  # nowhere else
    assert subprocess.run(["sh", "-n", str(ROOT / "tools/container/system_packages.sh")]).returncode == 0
    for mounted in ("--mount=type=bind,source=tools/container/system_packages.sh,target=/tmp/system_packages.sh",
                    "--mount=type=bind,source=tools/container/microsoft-prod.sources,target=/tmp/microsoft-prod.sources",
                    "--mount=type=secret,id=netrc,target=/etc/apt/auth.conf.d/build.conf",
                    "--mount=type=secret,id=apt,target=/run/secrets/apt",
                    "--mount=type=secret,id=ca,target=/run/secrets/ca"):
        assert mounted in step
    assert step.endswith('MICROSOFT_PACKAGES="${MICROSOFT_PACKAGES}" DEBIAN_MIRROR="${DEBIAN_MIRROR}" sh /tmp/system_packages.sh')
    # A machine that keeps system packages in a repository of its own gives its sources file as a secret. apt
    # reads a file by its name, and that file alone; the lines that name another place are refused with it.
    assert "grep -q '^Types:' /run/secrets/apt; then own=/tmp/build-apt.sources; else own=/tmp/build-apt.list; fi" in PACKAGES
    assert 'options="-o Dir::Etc::sourcelist=${own} -o Dir::Etc::sourceparts=-"' in PACKAGES
    assert "Give it without DEBIAN_MIRROR and" in PACKAGES
    # Whether its packages are trusted without a signature is for that file to say, and never for this one.
    for text in (PACKAGES, DOCKERFILE):
        assert not re.search(r"trusted=|unauthenticated|insecure", text, re.I)
    # Nothing the base image holds already is replaced, and nothing of the step stays in the image.
    assert "apt-get ${options} install -y --no-install-recommends --no-upgrade ${wanted}" in PACKAGES
    left = re.search(r"^rm -rf (.+\\\n.+)$", PACKAGES, re.M)[1].split()
    assert {"/tmp/build-ca.pem", "/tmp/build-apt.sources", "/tmp/build-apt.list",
            "/etc/apt/sources.list.d/microsoft-prod.sources", "/var/lib/apt/lists/*"} <= set(left)
    assert "mv /tmp/debian.sources /etc/apt/sources.list.d/debian.sources" in PACKAGES


def test_apt_is_given_a_copy_of_the_authority_that_it_can_read():
    # apt fetches as its own user, which cannot read a build secret. Pointed at the secret itself, a build
    # behind a proxy with an authority of its own fails at the ODBC driver, and nowhere else.
    assert "CAInfo=/run/secrets/ca" not in PACKAGES
    assert "install -m 0644 /run/secrets/ca /tmp/build-ca.pem" in PACKAGES
    assert "Acquire::https::CAInfo=/tmp/build-ca.pem" in PACKAGES
    # Its own sources file is copied for the same reason, and both copies are gone when the step ends.
    assert 'install -m 0644 /run/secrets/apt "${own}"' in PACKAGES


def test_the_odbc_driver_is_given_the_library_it_signs_in_to_entra_through():
    # The driver's package does not depend on libcurl, and hangs without it when a service principal signs in.
    assert 'wanted="msodbcsql18 libgssapi-krb5-2 libcurl4"' in PACKAGES
    # Nor does Microsoft's wheel of the driver bring it, or the driver manager pyodbc is linked with: each is
    # installed where the base image has none.
    assert "for needed in libodbc.so.2=libodbc2 libgssapi_krb5.so.2=libgssapi-krb5-2 libcurl.so.4=libcurl4; do" in PACKAGES
    assert 'ldconfig -p | grep -q "[[:space:]]${needed%%=*} " || wanted="${wanted} ${needed##*=}"' in PACKAGES
    # However the driver came, a build stops when it or that library does not load on its base image.
    built = stages(DOCKERFILE)["runtime"]
    (checked,) = [line for line in built if line.startswith("RUN") and "odbc_driver.py" in line]
    assert built.index(checked) > built.index("COPY --from=build /opt/venv /opt/venv") > built.index(packages_step())
    assert checked.endswith('MICROSOFT_PACKAGES="${MICROSOFT_PACKAGES}" /opt/venv/bin/python -B /tmp/odbc_driver.py')
    assert 'for needed in (library, "libcurl.so.4"):' in (ROOT / "tools/container/odbc_driver.py").read_text()


def test_a_driver_from_the_python_index_is_registered_under_the_name_microsofts_package_gives_it(tmp_path, monkeypatch, capsys):
    # The wheel is an extra of the app, so its version and hashes are in the lockfile, and a build that is
    # told "index" installs it with the other locked packages.
    extras = tomllib.loads((ROOT / "apps/catalog/pyproject.toml").read_text())["project"]["optional-dependencies"]
    (pinned,) = extras["odbc-driver"]
    assert re.fullmatch(r"mssql-python-odbc==[\d.]+", pinned)
    assert f'name = "mssql-python-odbc"\nversion = "{pinned.split("==")[1]}"\n' in (ROOT / "uv.lock").read_text()
    # An exact sync would remove the extra if the second step forgot to select it.
    for step in stages(DOCKERFILE)["build"]:
        if "uv sync" in step:
            assert 'if [ "${MICROSOFT_PACKAGES}" = index ]; then driver="--extra odbc-driver"; fi' in step
    assert ("--no-emit-workspace --package catalog-app ${driver:-} --output-file /tmp/locked.txt"
            in " ".join(" ".join(instructions(DOCKERFILE)).split()))
    assert image.WORDS["MICROSOFT_PACKAGES"] == ("index", "none")

    helper = load_helper("odbc_driver")
    monkeypatch.setattr(helper, "REGISTERED", tmp_path / "odbcinst.ini")
    package = tmp_path / "site-packages/mssql_python_odbc"
    library = package / "libs/linux/debian_ubuntu/x86_64/lib/libmsodbcsql-18.7.so.2.1"
    for kept in (library, library.with_name("libodbcinst.so.2"),  # which the wheel keeps beside the driver
                 package / "libs/linux/rhel/x86_64/lib/libmsodbcsql-18.7.so.2.1"):
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(b"")
    wheel = types.SimpleNamespace(__file__=str(package / "__init__.py"), __version__="18.7.2.1")
    monkeypatch.setitem(sys.modules, "mssql_python_odbc", wheel)
    assert helper.from_the_index() == library
    helper.register(library)
    assert helper.REGISTERED.read_text() == (
        "[ODBC Driver 18 for SQL Server]\nDescription=Microsoft ODBC Driver 18 for SQL Server\n"
        f"Driver={library}\nUsageCount=1\n")
    # The name is the one a connection string asks for, so the string is the same however the driver came.
    assert f"Driver={{{helper.NAME}}};" in (ROOT / "deploy/compose.production-like.yaml").read_text()

    # The build then loads the driver, and the library it fetches a token through, or stops and says which
    # library is missing.
    pyodbc = pytest.importorskip("pyodbc")
    loaded = []
    monkeypatch.setattr(pyodbc, "drivers", lambda: [helper.NAME])
    monkeypatch.setattr(helper.ctypes, "CDLL", loaded.append)
    monkeypatch.setenv("MICROSOFT_PACKAGES", "")  # the driver came as Microsoft's package, which registers itself
    helper.main()
    assert loaded == [str(library), "libcurl.so.4"] and f"loads from {library}" in capsys.readouterr().out

    def missing(name):
        raise OSError("libkrb5.so.3: cannot open shared object file: No such file or directory")

    monkeypatch.setattr(helper.ctypes, "CDLL", missing)
    with pytest.raises(SystemExit, match="does not load on this base image: libkrb5.so.3"):
        helper.check()
    monkeypatch.setattr(pyodbc, "drivers", lambda: [])
    with pytest.raises(SystemExit, match="is not registered in"):
        helper.check()

    # A base image that registers the driver itself is not given a second one under the same name.
    monkeypatch.setenv("MICROSOFT_PACKAGES", "index")
    with pytest.raises(SystemExit, match="registers ODBC Driver 18 for SQL Server already"):
        helper.main()
    # Its other drivers stay, whether or not the file's last line ends.
    helper.REGISTERED.write_text("[PostgreSQL]\nDriver=psqlodbcw.so")
    helper.register(library)
    assert helper.REGISTERED.read_text().startswith("[PostgreSQL]\nDriver=psqlodbcw.so\n[ODBC Driver 18 for SQL Server]\n")
    # A wheel that keeps its files another way stops the build, as does a build that did not install it.
    library.with_name("libmsodbcsql-18.8.so.1.1").write_bytes(b"")
    with pytest.raises(SystemExit, match="2 files are named"):
        helper.from_the_index()
    monkeypatch.setitem(sys.modules, "mssql_python_odbc", None)
    with pytest.raises(SystemExit, match="the app's odbc-driver extra"):
        helper.from_the_index()
    # An image built without a driver is not looked at, and says what it has.
    monkeypatch.setenv("MICROSOFT_PACKAGES", "none")
    helper.REGISTERED.unlink()
    helper.main()
    assert "installed no ODBC driver. This image has none." in capsys.readouterr().out


def test_the_image_trusts_the_key_microsoft_signs_its_debian_release_with():
    # The base image's Debian release decides which of Microsoft's repositories the driver comes from, and so
    # which key its packages are checked against. A base on another release needs that release's source and key.
    name = re.search(r"python:[\d.]+-slim-(\w+)$", BASES["base"])[1]
    release = {"bookworm": "12", "trixie": "13"}[name]
    source = (ROOT / "tools/container/microsoft-prod.sources").read_text()
    assert f"\nURIs: {SHOWN['MICROSOFT_PACKAGES']}/debian/{release}/prod\nSuites: {name}\n" in source
    # What a proxy of that repository has to serve is said where a machine's file is described.
    told = (ROOT / image.EXAMPLE).read_text(), (ROOT / "docs/workspace.md").read_text()
    assert all(f"/debian/{release}/prod" in text for text in told)
    key = load_tool("check").microsoft_key("debian", release)
    assert f"COPY tools/container/{key} /usr/share/keyrings/microsoft-prod.asc" in instructions(DOCKERFILE)
    assert "\nSigned-By: /usr/share/keyrings/microsoft-prod.asc\n" in source and (ROOT / "tools/container" / key).is_file()
    # A build stops, and says why, when the source is for another release than the base image's.
    assert 'if ! grep -qx "Suites: ${VERSION_CODENAME}" /tmp/microsoft-prod.sources; then' in PACKAGES
    # The image keeps no source of Microsoft's: the file is there for the one step that installs the driver.
    assert "cp /tmp/microsoft-prod.sources /etc/apt/sources.list.d/microsoft-prod.sources" in PACKAGES
    # A proxy of either repository takes the place of the address and keeps the path under it.
    for given, file in (("mirror", "debian.sources"), ("microsoft", "microsoft-prod.sources")):
        assert (f'sed -i -E "s|^(URIs:) [a-z]+://[^/]+|\\1 ${{{given}%/}}|" '
                f"/etc/apt/sources.list.d/{file}") in PACKAGES
    assert 'microsoft="${MICROSOFT_PACKAGES:-}"' in PACKAGES and 'mirror="${DEBIAN_MIRROR:-}"' in PACKAGES


def test_nothing_private_can_enter_a_build():
    patterns = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                if line.strip() and not line.startswith("#")]
    assert patterns[0] == "*"  # nothing, then only what is named
    let_in = [pattern[1:] for pattern in patterns if pattern.startswith("!")]
    assert sorted(let_in) == ["apps", "packages", "plugins", "pyproject.toml", "tools", "tools/container", "uv.lock"]
    # tools/ is opened only to reach tools/container.
    assert patterns.index("tools/*") < patterns.index("!tools/container")
    # A later line wins, so these hold inside the directories let in as well.
    last_let_in = max(index for index, pattern in enumerate(patterns) if pattern.startswith("!"))
    for kept_out in ["**/.env", "**/.env.*", "**/node_modules", "**/dist", "**/tests", "**/.git"]:
        assert patterns.index(kept_out) > last_let_in


def test_a_machines_own_plugins_are_installed_and_nothing_is_resolved_for_them(tmp_path, monkeypatch, capsys):
    # The folder is there in every checkout, so the build's COPY finds it, and git keeps nothing in it.
    assert (ROOT / "plugins/.gitignore").is_file()
    lines = instructions(DOCKERFILE)
    (step,) = [line for line in lines if "plugins/*" in line]
    # After the workspace's own packages, which a plug-in is built on.
    assert lines.index("COPY plugins plugins") + 1 == lines.index(step) > lines.index("COPY packages packages")
    # A project folder or a wheel is installed, and anything else stops the build instead of being passed over.
    assert '[ -f "${entry}/pyproject.toml" ] || [ "${entry%.whl}" != "${entry}" ]' in step
    assert "is neither a project folder nor a wheel" in step and "exit 1" in step
    # The locked versions stand: nothing is resolved for a plug-in, whatever its own file says of its sources,
    # and the build stops when it needs a package that is not there.
    assert 'uv pip install --python /opt/venv/bin/python --no-deps --no-sources "$@" && uv pip check' in " ".join(step.split())
    # The tool says which plug-ins a build is given, after the command and never in its place.
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(image, "ROOT", tmp_path)
    monkeypatch.setattr(image, "revision", lambda: "0123abc")
    monkeypatch.setattr(image, "version", lambda: "0.1.0")
    monkeypatch.setattr(image, "sources", lambda given=None: {})
    assert image.plugins() == [] and image.main(["--print"]) == 0
    assert "plug-ins" not in capsys.readouterr().out
    for made in ("plugins/own-provider/pyproject.toml", "plugins/other-1.0-py3-none-any.whl", "plugins/.gitignore",
                 "plugins/notes/readme.txt"):
        (tmp_path / made).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / made).write_text("")
    assert image.plugins() == ["other-1.0-py3-none-any.whl", "own-provider"]
    assert image.main(["--print"]) == 0
    shown = capsys.readouterr().out.splitlines()
    assert shown[0].startswith("+ docker build ") and shown[1].endswith("plugins/: other-1.0-py3-none-any.whl, own-provider")


def test_a_machine_says_where_its_builds_fetch_from_in_one_file(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTAINER_ENGINE", raising=False)
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(image, "revision", lambda: "0123abc")
    labels = ["REVISION=0123abc", f"VERSION={image.version()}"]

    def build():
        made = image.command("ihub-catalog:test", image.sources(), image.secrets([]))
        return made, [made[i + 1] for i, word in enumerate(made) if word == "--build-arg"]

    # A machine with no file says nothing: the build is given its labels, and fetches from the public sources.
    made, arguments = build()
    assert image.machine() == {} and arguments == labels and "--secret" not in made
    assert made == ["docker", "build", "--file", "Dockerfile", "--tag", "ihub-catalog:test",
                    "--build-arg", labels[0], "--build-arg", labels[1], "."]

    # One with a file says only what differs there, and the same command builds.
    netrc = tmp_path / "netrc"
    netrc.write_text("machine packages.example.test login build password not-in-the-command\n")
    mine = tmp_path / ".env.build"
    approved = "registry.example.test/approved/python:3.14-slim"
    mine.write_text(f"# our own sources\nCONTAINER_ENGINE=podman\nPYTHON_IMAGE={approved}\nUV_FROM=base\n"
                    "PYTHON_INDEX=https://packages.example.test/api/pypi/pypi/simple\n"
                    f"\nIHUB_BUILD_SECRETS=netrc={netrc}\n")
    monkeypatch.setattr(image, "MACHINE", str(mine))
    made, arguments = build()
    assert made[:2] == ["podman", "build"] and made[-1] == "."
    assert arguments == [f"PYTHON_IMAGE={approved}", "UV_FROM=base",
                         "PYTHON_INDEX=https://packages.example.test/api/pypi/pypi/simple", *labels]
    assert made[made.index("--secret") + 1] == f"id=netrc,src={netrc}"
    assert "not-in-the-command" not in " ".join(made)
    # The Python image is pulled by the name the machine gives it, and with its uv no image of uv is pulled.
    assert image.bases(image.sources()) == {"base": approved, "ui": BASES["ui"]}

    # A line that no build reads is a mistake, not something to pass over.
    mine.write_text("PYPI=https://packages.example.test/simple\n")
    with pytest.raises(SystemExit, match="PYPI, which no build reads"):
        image.sources()
    # An image is named whole: Podman guesses no registry, and without a tag it is another image tomorrow.
    mine.write_text("PYTHON_IMAGE=python:3.14-slim\n")
    with pytest.raises(SystemExit, match="which names no registry"):
        image.sources()
    mine.write_text("NODE_IMAGE=registry.example.test/approved/node\n")
    with pytest.raises(SystemExit, match="which names no tag or digest"):
        image.sources()
    mine.write_text("NODE_IMAGE=registry.example.test:5000/approved/node@sha256:0123abc\n")
    assert image.sources() == {"NODE_IMAGE": "registry.example.test:5000/approved/node@sha256:0123abc"}
    # A choice is one of the ways the Dockerfile has, and two lines that cannot both hold are refused.
    mine.write_text("UV_FROM=python\n")
    with pytest.raises(SystemExit, match="UV_FROM is 'python'. Choose image or base"):
        image.sources()
    mine.write_text("UV_FROM=base\nUV_IMAGE=registry.example.test/tools/uv:0.10.8\n")
    with pytest.raises(SystemExit, match="Keep one of the two lines"):
        image.sources()
    mine.write_text("PYTHON_INDEX=https://build:t0ken@packages.example.test/simple\n")
    with pytest.raises(SystemExit, match="carries a user name or a token"):
        image.sources()
    mine.write_text(f"PYTHON_IMAGE=build:t0ken@{approved}\n")
    with pytest.raises(SystemExit, match="carries a user name or a token"):
        image.engine()  # whatever is asked of a file that cannot be used, it is refused
    mine.write_text("PYTHON_IMAGE\n")
    with pytest.raises(SystemExit, match="expected NAME=value"):
        image.machine()
    mine.write_text(f"PYTHON_IMAGE={approved}  # the approved one\n")
    with pytest.raises(SystemExit, match="A value has no spaces"):
        image.sources()
    # A value may stand in quotes, as people write one in a compose file's .env.
    mine.write_text(f'PYTHON_IMAGE="{approved}"\n'
                    f"IHUB_BUILD_SECRETS='netrc={netrc} ca={netrc}'\n")
    assert image.sources() == {"PYTHON_IMAGE": approved}
    assert image.secrets([]) == {"netrc": netrc, "ca": netrc}
    mine.write_text(f"IHUB_BUILD_SECRETS=password={netrc}\n")
    with pytest.raises(SystemExit, match="one of npmrc, netrc, ca"):
        image.secrets([])
    mine.write_text(f"IHUB_BUILD_SECRETS=ca={tmp_path / 'missing.pem'}\n")
    with pytest.raises(SystemExit, match="is not a file"):
        image.secrets([])


def test_a_source_is_an_address_or_one_of_the_words_a_build_knows(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(image, "revision", lambda: "0123abc")
    mine, sources = tmp_path / ".env.build", tmp_path / "apt.sources"
    sources.write_text("Types: deb\nURIs: https://packages.example.test/debian\nSuites: trixie\nComponents: main\n")
    monkeypatch.setattr(image, "MACHINE", str(mine))
    # The ODBC driver: from a proxy of Microsoft's repository, from the Python index as a wheel, or left out.
    for told in ("https://packages.example.test/microsoft", "index", "none"):
        mine.write_text(f"MICROSOFT_PACKAGES={told}\n")
        assert image.sources() == {"MICROSOFT_PACKAGES": told}
    mine.write_text("MICROSOFT_PACKAGES=pypi\n")
    with pytest.raises(SystemExit, match="MICROSOFT_PACKAGES is 'pypi'. Give an address that starts with https:// or "
                                         "http://, or index, or none\\."):
        image.sources()
    # A word is known for the source it is written for, and an address says how it is reached.
    for line in ("PYTHON_INDEX=index", "DEBIAN_MIRROR=none", "PYTHON_INDEX=packages.example.test/simple"):
        mine.write_text(line + "\n")
        with pytest.raises(SystemExit, match="Give an address that starts with https:// or http://\\."):
            image.sources()
    # What the image holds for the app to run with may be left out, each by itself, and comes from nowhere else.
    for name in ("TOKENIZER_SOURCE", "MODEL_SOURCE", "COPILOT_RUNTIME_SOURCE"):
        mine.write_text(f"{name}=none\n")
        assert image.sources() == {name: "none"}
        mine.write_text(f"{name}=index\n")
        with pytest.raises(SystemExit, match=f"{name} is 'index'. Give an address that starts with https:// or "
                                             "http://, or none\\."):
            image.sources()

    # A sources file of the machine's own is read by apt in place of every other source, so it goes with the
    # driver from the index, with no driver, or with nothing said, and never with a line it would pass over.
    def build():
        return image.command("ihub-catalog:test", image.sources(), image.secrets([f"apt={sources}"]))

    for line in ("", "MICROSOFT_PACKAGES=index\n", "MICROSOFT_PACKAGES=none\n"):
        mine.write_text(line + "PYTHON_INDEX=https://packages.example.test/simple\n")
        made = build()
        assert made[made.index("--secret") + 1] == f"id=apt,src={sources}"
    mine.write_text("DEBIAN_MIRROR=https://packages.example.test/debian\n")
    with pytest.raises(SystemExit, match="so DEBIAN_MIRROR would not be read. Keep the secret or the line"):
        build()
    mine.write_text("DEBIAN_MIRROR=https://packages.example.test/debian\n"
                    "MICROSOFT_PACKAGES=https://packages.example.test/microsoft\n")
    with pytest.raises(SystemExit, match="DEBIAN_MIRROR and MICROSOFT_PACKAGES would not be read. Keep the secret or the lines"):
        build()


def test_a_pipeline_names_its_file_and_an_option_or_the_environment_takes_a_lines_place(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTAINER_ENGINE", raising=False)
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    netrc, npmrc, ca = (tmp_path / name for name in ("netrc", "npmrc", "ca.pem"))
    for secret in (netrc, npmrc, ca):
        secret.write_text("kept out of the command\n")
    checkout, pipeline, other = (tmp_path / name for name in (".env.build", "pipeline.env", "other.env"))
    checkout.write_text("PYTHON_INDEX=https://checkout.example.test/simple\n")
    pipeline.write_text("CONTAINER_ENGINE=podman\nPYTHON_INDEX=https://packages.example.test/api/pypi/pypi/simple\n"
                        f"IHUB_BUILD_SECRETS=netrc={netrc} npmrc={npmrc}\n")
    other.write_text("NPM_REGISTRY=https://packages.example.test/api/npm/npm/\n")
    monkeypatch.setattr(image, "MACHINE", str(checkout))
    # A pipeline has no checkout to keep the file in, so it names one, which is read in place of .env.build.
    monkeypatch.setenv("IHUB_BUILD_SOURCES", str(pipeline))
    assert image.sources() == {"PYTHON_INDEX": "https://packages.example.test/api/pypi/pypi/simple"}
    assert image.secrets([]) == {"netrc": netrc, "npmrc": npmrc} and image.engine() == "podman"
    # A file named for one run takes the place of both, for everything it could have said.
    assert image.sources(other) == {"NPM_REGISTRY": "https://packages.example.test/api/npm/npm/"}
    assert image.secrets([], other) == {} and image.engine(other) == "docker"
    assert image.main(["--print", "--sources", str(other)]) == 0
    # The environment takes the place of the file's two lines for the tools, and an option of both.
    monkeypatch.setenv("IHUB_BUILD_SECRETS", f"ca={ca}")
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    assert image.secrets([]) == {"ca": ca} and image.engine() == "docker"
    assert image.secrets([f"npmrc={npmrc}"]) == {"npmrc": npmrc}
    monkeypatch.setenv("IHUB_BUILD_SECRETS", f"token={netrc}")
    with pytest.raises(SystemExit, match="one of npmrc, netrc, ca"):
        image.secrets([])
    # A file that was named and is not there is an error; a checkout without .env.build is not.
    monkeypatch.setenv("IHUB_BUILD_SOURCES", str(tmp_path / "missing.env"))
    with pytest.raises(SystemExit, match="is not a file"):
        image.sources()
    monkeypatch.delenv("IHUB_BUILD_SOURCES")
    checkout.unlink()
    assert image.machine() == {}


def test_the_engine_is_the_one_named_or_the_one_installed(monkeypatch):
    installed = {"podman"}
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}" if name in installed else None)
    monkeypatch.delenv("CONTAINER_ENGINE", raising=False)
    assert image.engine() == "podman"
    installed.add("docker")
    assert image.engine() == "docker"
    monkeypatch.setenv("CONTAINER_ENGINE", "podman")
    assert image.engine() == "podman"
    monkeypatch.setenv("CONTAINER_ENGINE", "nerdctl")
    with pytest.raises(SystemExit, match="Choose docker or podman"):
        image.engine()
    installed.clear()
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    with pytest.raises(SystemExit, match="docker is not installed"):
        image.engine()
    monkeypatch.delenv("CONTAINER_ENGINE")
    with pytest.raises(SystemExit, match="Neither docker nor podman"):
        image.engine()


def test_an_image_says_which_commit_it_is_and_whether_it_is_exactly_that(tmp_path, monkeypatch):
    def git(*arguments):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.test", *arguments],
                              cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    monkeypatch.setattr(image, "ROOT", tmp_path)
    assert image.revision() == "unknown"  # not a checkout
    git("init", "-q")
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/module.py").write_text("VALUE = 1\n")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    git("add", "-A")
    git("commit", "-q", "-m", "first")
    head = git("rev-parse", "HEAD")
    assert image.revision() == head
    (tmp_path / "notes.txt").write_text("not read by a build\n")
    assert image.revision() == head
    (tmp_path / "packages/module.py").write_text("VALUE = 2\n")
    assert image.revision() == f"{head}-dirty"
    git("checkout", "-q", "packages/module.py")
    (tmp_path / "packages/new.py").write_text("# not committed yet, and in the image all the same\n")
    assert image.revision() == f"{head}-dirty"
    # A machine that builds from an archive may have no git at all.
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-installed"))
    assert image.revision() == "unknown"


def test_printing_the_build_command_builds_nothing(monkeypatch, capsys):
    monkeypatch.setenv("CONTAINER_ENGINE", "docker")
    monkeypatch.setattr(image.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(image.subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    monkeypatch.setattr(image, "revision", lambda: "0123abc")
    assert image.main(["--print", "--tag", "ihub-catalog:shown"]) == 0
    assert capsys.readouterr().out.startswith("+ docker build --file Dockerfile --tag ihub-catalog:shown ")


# ---------------------------------------------------------------- running it

def test_the_sample_compose_file_cannot_pass_on_a_developers_settings():
    sample = yaml.safe_load((ROOT / "compose.yaml").read_text())
    # Compose fills a placeholder from the .env beside the file, which here is a developer's real one. With
    # no placeholder and no env_file, nothing of it reaches the container.
    assert not [text for text in strings(sample) if "$" in text]
    assert list(sample["services"]) == ["app"]
    app = sample["services"]["app"]
    assert "env_file" not in app
    assert app["environment"] == {"CATALOG_PROFILE": "licensing", "CATALOG_SOURCE": "sqlite",
                                  "CATALOG_IDENTITY_MODE": "demo", "CATALOG_COPILOT": "off"}
    assert app["image"] == image.IMAGE and app["build"] == "."
    # Its own project name, so the volume is not named after whatever directory the checkout is in.
    assert sample["name"] == "ihub-sample" and app["volumes"] == ["catalog:/data"] and "catalog" in sample["volumes"]


def test_the_sample_is_published_to_this_machine_only_and_runs_locked_down():
    app = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["app"]
    # Persona sign-in lets whoever reaches the port pick a role.
    assert app["ports"] == ["127.0.0.1:8080:8080"]
    assert app["read_only"] is True and app["tmpfs"] == ["/tmp"]
    assert app["cap_drop"] == ["ALL"] and app["security_opt"] == ["no-new-privileges:true"]
    assert "user" not in app and "privileged" not in app  # the image's own user, which is not root
    # The health check is here and not in the image, and asks the route made for it.
    assert "/readyz" in " ".join(app["healthcheck"]["test"]) and app["healthcheck"]["test"][0] == "CMD"


def test_no_argument_of_a_health_check_holds_a_space():
    # An older Compose in front of Podman hands a health check to the engine as one line and the engine cuts
    # it at each space, so an argument with a space in it arrives as two and the check never passes.
    checked = []
    for name in ("compose.yaml", "deploy/compose.workspace.yaml", "deploy/compose.production-like.yaml"):
        text = (ROOT / name).read_text()
        for test in re.findall(r"^\s+test: (\[.*\])$", text, re.M):
            arguments = json.loads(test)
            assert arguments[0] == "CMD" and not any(re.search(r"\s", argument) for argument in arguments), (name, test)
            checked.append(arguments)
        assert text.count("healthcheck:") == len(re.findall(r"^\s+test: \[", text, re.M)), name
    # Each app is asked the route made for it, and the database a query that needs no table.
    assert len(checked) == 4 and sum("/readyz" in argument for arguments in checked for argument in arguments) == 3
    assert checked[-1][-2:] == ["-Q", "SELECT(1)"]


def test_on_windows_a_build_with_secrets_runs_inside_the_podman_machine(tmp_path, monkeypatch, capsys):
    # Podman's client on Windows cannot send a secret file to a build. The machine it speaks to can read the
    # same file, under /mnt and the drive's letter, so the build is run there, from the checkout as it is there.
    build = ["podman", "build", "--file", "Dockerfile", "--tag", "ihub-catalog:local", "--build-arg",
             "PYTHON_INDEX=https://packages.example.test/pypi/simple", "--secret",
             "id=netrc,src=C:\\Users\\me\\ihub build\\netrc", "--secret", "id=apt,src=D:/build/apt.sources", "."]
    assert image.machine_path("C:\\Users\\me\\intelligence-hub") == "/mnt/c/Users/me/intelligence-hub"
    assert image.machine_path("d:/build//apt.sources") == "/mnt/d/build/apt.sources"
    for nowhere in ("\\\\server\\share\\netrc", "netrc", "/home/me/netrc"):
        with pytest.raises(SystemExit, match="is on no drive of this machine, so the Podman machine cannot read it"):
            image.machine_path(nowhere)
    inside = image.in_machine(build, "C:\\Users\\me\\intelligence-hub")
    assert inside[:3] == ["podman", "machine", "ssh"] and len(inside) == 4
    # One line for the machine's shell: quoted for it, with nothing else changed and no secret's content in it.
    assert inside[3] == ("cd /mnt/c/Users/me/intelligence-hub && podman build --file Dockerfile --tag ihub-catalog:local "
                         "--build-arg PYTHON_INDEX=https://packages.example.test/pypi/simple "
                         "--secret 'id=netrc,src=/mnt/c/Users/me/ihub build/netrc' "
                         "--secret id=apt,src=/mnt/d/build/apt.sources .")
    # Only that case: Docker sends secrets itself, a build without secrets needs no detour, and nowhere else
    # is there a machine between the client and the engine.
    assert image.through_machine(build, "win32")
    assert not image.through_machine(build, "linux") and not image.through_machine(build, "darwin")
    assert not image.through_machine(["docker", *build[1:]], "win32")
    assert not image.through_machine([word for word in build if not word.startswith(("--secret", "id="))], "win32")

    # Docker's builder is BuildKit unless this machine's environment already says which it is.
    ran = []
    monkeypatch.setattr(image.subprocess, "run", lambda command, **options: ran.append(options["env"]) or
                        subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(image, "command", lambda *arguments, **options: list(build))
    monkeypatch.setattr(image, "sources", lambda given=None: {})
    monkeypatch.setattr(image, "secrets", lambda given, file=None: {})
    monkeypatch.delenv("DOCKER_BUILDKIT", raising=False)
    assert image.main([]) == 0 and ran[-1]["DOCKER_BUILDKIT"] == "1"
    monkeypatch.setenv("DOCKER_BUILDKIT", "0")
    assert image.main([]) == 0 and ran[-1]["DOCKER_BUILDKIT"] == "0"
    assert "podman machine ssh" not in capsys.readouterr().out  # this machine is not Windows
    monkeypatch.setattr(image.sys, "platform", "win32")
    monkeypatch.setattr(image, "ROOT", "C:\\Users\\me\\intelligence-hub")
    monkeypatch.setattr(image, "plugins", lambda: [])
    monkeypatch.setattr(image, "through_machine", lambda build: build[0] == "podman" and "--secret" in build)
    assert image.main(["--print"]) == 0
    assert capsys.readouterr().out.startswith("+ podman machine ssh 'cd /mnt/c/Users/me/intelligence-hub && podman build ")


def test_the_check_knows_what_must_never_be_sent_to_a_build():
    private = [".env", ".env.container", ".env.build", "apps/catalog/.env.local", "data/blank/catalog.db", "scratch/runs.db",
               "data_reference_artefacts/producer_licensing_ddl.sql", "model-profiles.json", ".git/config",
               "apps/catalog/ui/node_modules/react/index.js", "apps/catalog/ui/dist/index.html", ".venv/bin/python",
               "packages/ihub-core/tests/test_tokens.py", "certs/root.pem", "packages/ihub-core/src/signing.key"]
    built_from = ["uv.lock", "tools/container/microsoft-prod.sources", "apps/catalog/src/catalog_api/app.py",
                  "packages/ihub-semantic/src/ihub_semantic/assets/clinvar/variants.csv",
                  "packages/ihub-semantic/src/ihub_semantic/storage/tables.py", "apps/catalog/ui/src/data/rows.ts"]
    assert check.private_paths(private + built_from) == sorted(private)


def test_the_check_reads_a_stream_as_the_app_writes_one():
    stream = (': keep-alive\n\n'
              'event: progress\ndata: {"type": "step", "id": 1, "state": "start"}\n\n'
              ': keep-alive\n\n'
              'event: result\ndata: {"row_count": 5,\ndata:  "planner": "rules"}\n\n')
    assert check.events(stream) == [("progress", {"type": "step", "id": 1, "state": "start"}),
                                    ("result", {"row_count": 5, "planner": "rules"})]


def test_the_production_like_file_publishes_no_database_and_gives_each_login_one_job():
    stack = yaml.safe_load((ROOT / "deploy/compose.production-like.yaml").read_text())
    assert not [text for text in strings(stack) if "$" in text]  # nothing is filled from a .env
    services = stack["services"]
    assert set(services) == {"sqlserver", "database", "sample", "app", "second"}
    assert not [name for name, service in services.items() if "env_file" in service]
    # Only these containers reach the database, and the apps are reached from this machine only.
    assert "ports" not in services["sqlserver"] and "ports" not in services["database"]
    assert services["app"]["ports"] == ["127.0.0.1:8081:8080"] and services["second"]["ports"] == ["127.0.0.1:8082:8080"]
    assert services["second"]["profiles"] == ["second"] and "profiles" not in services["app"]
    for name in ("app", "second"):
        app = services[name]
        assert app["image"] == image.IMAGE and app["read_only"] is True and app["cap_drop"] == ["ALL"]
        assert app["volumes"] == [f"{name}:/data"]  # each replica its own files, the store shared
        assert app["environment"]["CATALOG_STORE"] == "azure-sql"
        # The login the app reads the source with is not the one that owns its own state, nor an administrator.
        assert "UID=catalog_reader;" in app["environment"]["CATALOG_SOURCE_DSN"]
        assert "UID=catalog_store;" in app["environment"]["CATALOG_STORE_DSN"]
        assert "CATALOG_LOAD_DSN" not in app["environment"]
    assert "UID=catalog_loader;" in services["sample"]["environment"]["CATALOG_LOAD_DSN"]
    used = [value for service in services.values() for value in (service.get("environment") or {}).values()]
    assert not [value for value in used if "UID=sa;" in str(value)]
    # One throwaway password, written wherever it is used, since there is no placeholder to share it through.
    password = services["sqlserver"]["environment"]["MSSQL_SA_PASSWORD"]
    assert services["database"]["environment"] == {"LOCAL_PASSWORD": password}
    assert all(f"PWD={password};" in value for value in used if "Driver=" in str(value))

    setup = (ROOT / "deploy/production-like/setup.sql").read_text()
    granted = re.findall(r"^GRANT (.+) TO (\w+);$", setup, re.M)
    assert [what for what, who in granted if who == "catalog_reader"] == [
        "SELECT, VIEW DEFINITION ON SCHEMA::clinvar_sample"]
    assert {who for _, who in granted} == {"catalog_loader", "catalog_reader", "catalog_store"}


def test_the_workspace_file_takes_its_settings_from_one_named_file_and_holds_none_itself():
    stack = yaml.safe_load((ROOT / "deploy/compose.workspace.yaml").read_text())
    assert not [text for text in strings(stack) if "$" in text]
    app = stack["services"]["app"]
    # .env.container, because it is named; never the developer's .env.
    assert app["env_file"] == ["../.env.container"]
    # What the file decides whatever the settings file says: persona sign-in goes with a port published to
    # this machine only. How the app signs in to the database is the settings file's to say.
    fixed = app["environment"]
    # Nor does a container have a Copilot sign-in: people connect their own GitHub account there.
    assert fixed == {"CATALOG_PROFILE": "blank", "CATALOG_SOURCE": "azure-sql",
                     "CATALOG_IDENTITY_MODE": "demo", "CATALOG_COPILOT": "connect",
                     "IHUB_MODEL_PROFILES_FILE": "/config/model-profiles.json"}
    assert app["ports"] == ["127.0.0.1:8083:8080"]
    assert app["read_only"] is True and app["cap_drop"] == ["ALL"] and app["image"] == image.IMAGE
    certificates, profiles = [mount for mount in app["volumes"] if isinstance(mount, dict)]
    # A missing file is an error, not a directory the engine makes in the checkout.
    assert profiles == {"type": "bind", "source": "../model-profiles.json", "target": "/config/model-profiles.json",
                        "read_only": True, "bind": {"create_host_path": False}}
    # A service principal's certificate and key are read from a folder of the checkout, and only read.
    assert certificates == {"type": "bind", "source": "../certs", "target": "/certs", "read_only": True,
                            "bind": {"create_host_path": False}}
    assert (ROOT / "certs/.gitignore").is_file()  # so the folder is there in every checkout
    assert "workspace:/data" in app["volumes"] and stack["name"] == "ihub-workspace"

    example = (ROOT / ".env.container.example").read_text()
    lines = [line for line in example.splitlines() if line and not line.startswith("#")]
    settings = dict(line.split("=", 1) for line in lines)
    # A line for a setting the compose file fixes would be ignored, and so would mislead.
    assert not set(settings) & set(fixed)
    # Microsoft Entra signs the app in as a service principal, and no credential is written into a connection
    # string: there is none.
    assert settings["CATALOG_AZURE_AUTH"] == "service-principal"
    assert not [name for name in settings if name.endswith("_DSN")] and "PWD=" not in example and "UID=" not in example
    # One proof is set, and the other is shown commented out beside it.
    secret = settings["CATALOG_AZURE_CLIENT_SECRET"]
    assert secret.startswith("'") and secret.endswith("'")  # taken as written: a secret may hold $ or #
    assert "CATALOG_AZURE_CLIENT_CERTIFICATE" not in settings
    assert "# CATALOG_AZURE_CLIENT_CERTIFICATE=/certs/" in example and "# CATALOG_AZURE_CLIENT_KEY=/certs/" in example
    # Placeholders only.
    assert secret == "'your-client-secret'" and settings["CATALOG_AZURE_SERVER"] == "tcp:your-server.database.windows.net,1433"
    assert settings["CATALOG_AZURE_TENANT_ID"] == settings["CATALOG_AZURE_CLIENT_ID"] == "00000000-0000-0000-0000-000000000000"
    assert "OPENAI_API_KEY" not in settings


def test_git_ignores_the_settings_a_container_is_given_and_keeps_their_example():
    def ignored(path):
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0

    if subprocess.run(["git", "rev-parse", "--git-dir"], cwd=ROOT, capture_output=True).returncode != 0:
        pytest.skip("not a git checkout")
    assert ignored(".env.container") and ignored(".env") and ignored("model-profiles.json")
    assert not ignored(".env.container.example") and not ignored(".env.example")
    # Nor where a machine's builds fetch from, which names the addresses of a private network.
    assert ignored(".env.build") and not ignored(".env.build.example")
    # Nor a certificate or a private key put where the workspace's container reads them, whatever it is called.
    assert all(ignored(f"certs/{name}") for name in ("app.key", "app.crt", "app.pem", "app.pfx", "anything"))
    assert not ignored("certs/.gitignore")
    # Nor a provider plug-in of a machine's own, whatever it is called.
    assert all(ignored(f"plugins/{name}") for name in ("own-provider/pyproject.toml", "own-1.0-py3-none-any.whl"))
    assert not ignored("plugins/.gitignore")
    # Nor a deployment's own logo and its name, which the UI build reads from a folder of their own.
    assert all(ignored(f"apps/catalog/ui/brand/{name}") for name in ("logo.svg", "name.txt"))
    assert not ignored("apps/catalog/ui/brand/.gitignore")
