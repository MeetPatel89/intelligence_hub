"""tools/check.py: the stages a laptop and a pipeline both run, and what running none of them by name means."""
import importlib.util
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"ihub_tool_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load_tool("check")


@pytest.fixture
def ran(monkeypatch):
    """The commands a stage would run, instead of running them."""
    commands = []
    monkeypatch.setattr(check, "run", lambda *args, env=None, cwd=None: commands.append((" ".join(map(str, args)), env)))
    monkeypatch.delenv("IHUB_CHECK_REPORTS", raising=False)
    return commands


def test_with_no_stage_named_everything_a_change_must_pass_runs_in_the_order_it_always_did(ran):
    assert check.main([]) == 0
    uv = f"uv run --python {sys.version_info.major}.{sys.version_info.minor} --frozen"
    lines = [line for line, _ in ran]
    assert lines[:4] == ["uv lock --check", f"{uv} --all-packages ruff check .",
                         f"{sys.executable} tools/private_words.py", f"{uv} --all-packages lint-imports --no-cache"]
    tested = [re.search(r"--package (\S+)", line)[1] + (" numpy" if "--extra numpy" in line else "")
              for line in lines[4:-1]]
    # Each library on its own, then the application, which is the long one.
    assert tested == ["ihub-assets", "ihub-copilot", "ihub-core", "ihub-fastembed", "ihub-observability",
                      "ihub-providers", "ihub-retrieval", "ihub-retrieval numpy", "ihub-semantic",
                      "ihub-vectorstore", "ihub-vectorstore numpy", "catalog-app"]
    assert all("--isolated --no-editable --no-dev" in line and "--with pytest==" in line for line in lines[4:-1])
    assert ran[-1] == (f"{uv} --all-packages --all-extras python -m pytest -q", {"IHUB_SCALE": "reference"})


def test_named_stages_run_alone_and_in_the_order_given(ran):
    assert check.main(["contracts", "lint"]) == 0
    assert [line.split()[-2] for line, _ in ran] == ["lint-imports", "lock", "check"]
    ran.clear()
    assert check.main(["app"]) == 0
    assert len(ran) == 1 and "--package catalog-app" in ran[0][0] and ran[0][0].endswith("apps/catalog/tests")
    with pytest.raises(SystemExit):
        check.main(["unit"])
    assert len(ran) == 1  # nothing ran for a stage that does not exist


def test_every_stage_is_run_by_a_pipeline_or_is_for_a_person_alone():
    assert set(check.FAST).isdisjoint(check.SLOW)
    # Left to a person: the browser suite on a checkout (pipelines run it on the image), and publishing.
    assert set(check.FAST) | set(check.SLOW) | {"browser", "publish"} == set(check.STAGES)
    # What a change must pass before it is committed is what pipelines run too.
    assert set(check.DEFAULT) <= set(check.FAST) | set(check.SLOW)
    # Every push builds the image and runs it; nothing on a push needs a database server.
    assert "image" in check.FAST and not [name for name in check.FAST if name.startswith("stores")]
    # The comparison with a machine's private words is part of both, and passes where there is no list.
    assert "private" in check.DEFAULT and "private" in check.FAST


def test_a_pipeline_gets_a_report_of_each_test_run(ran, monkeypatch, tmp_path):
    monkeypatch.setenv("IHUB_CHECK_REPORTS", str(tmp_path / "reports"))
    check.main(["packages", "suite"])
    reports = [re.search(r"--junitxml=(\S+)", line)[1] for line, _ in ran]
    assert len(reports) == len(ran) == len(set(reports)) and (tmp_path / "reports").is_dir()
    assert Path(reports[-1]) == tmp_path / "reports" / "suite.xml"


def test_a_connection_string_is_not_printed_with_the_command_it_is_given_to(monkeypatch, capsys):
    monkeypatch.setattr(check.subprocess, "run", lambda *args, **kwargs: None)
    check.run("pytest", env={"CATALOG_TEST_STORE": "postgresql",
                             "CATALOG_TEST_STORE_POSTGRES_DSN": "postgresql://postgres:not-printed@127.0.0.1/t"})
    assert capsys.readouterr().out == "+ CATALOG_TEST_STORE=postgresql pytest\n"


def test_the_ui_dependencies_are_installed_only_when_they_are_not_what_the_lock_says(ran, monkeypatch, tmp_path):
    ui = tmp_path / check.UI
    (ui / "node_modules").mkdir(parents=True)
    locked = {"": {"name": "ui"}, "node_modules/react": {"version": "18.3.1"},
              "node_modules/@rollup/rollup-win32-x64-msvc": {"version": "4.0.0", "optional": True}}
    (ui / "package-lock.json").write_text(json.dumps({"packages": locked}))
    monkeypatch.setattr(check, "ROOT", tmp_path)

    check.node_modules()  # nothing installed yet
    assert [line for line, _ in ran] == [f"npm --prefix {check.UI} ci --no-audit --no-fund"]
    ran.clear()
    # npm's record of what it installed: the same version, without the package of another platform.
    record = ui / "node_modules" / ".package-lock.json"
    record.write_text(json.dumps({"packages": {"node_modules/react": {"version": "18.3.1"}}}))
    check.node_modules()
    assert ran == []
    record.write_text(json.dumps({"packages": {"node_modules/react": {"version": "18.2.0"}}}))
    check.node_modules()
    assert len(ran) == 1


def test_dependencies_behind_a_link_are_never_emptied(ran, monkeypatch, tmp_path):
    # A git worktree may link node_modules to the checkout's. `npm ci` empties the folder before it installs.
    theirs = tmp_path / "checkout" / "node_modules"
    theirs.mkdir(parents=True)
    (theirs / ".package-lock.json").write_text(json.dumps({"packages": {"node_modules/react": {"version": "18.2.0"}}}))
    ui = tmp_path / "worktree" / check.UI
    ui.mkdir(parents=True)
    (ui / "package-lock.json").write_text(json.dumps({"packages": {"node_modules/react": {"version": "18.3.1"}}}))
    (ui / "node_modules").symlink_to(theirs, target_is_directory=True)
    monkeypatch.setattr(check, "ROOT", tmp_path / "worktree")
    with pytest.raises(SystemExit, match="is a link to"):
        check.node_modules()
    assert ran == [] and (theirs / ".package-lock.json").exists()


def test_a_machine_is_given_the_key_microsoft_signs_its_packages_with():
    # Microsoft signs the repositories it has created since April 2025 with a newer key, and the earlier ones
    # with the key they always had. With the wrong one apt stops at "Missing key" and installs no driver.
    older, newer = "microsoft.asc", "microsoft-2025.asc"
    assert [check.microsoft_key("ubuntu", version) for version in ("22.04", "24.04", "25.04")] == [older] * 3
    assert [check.microsoft_key("ubuntu", version) for version in ("25.10", "26.04")] == [newer] * 2
    assert check.microsoft_key("debian", "12") == older and check.microsoft_key("debian", "13") == newer
    assert check.microsoft_key("linuxmint", "22") == older  # a system this does not know is given what it had
    for key in (older, newer):
        assert "BEGIN PGP PUBLIC KEY BLOCK" in (ROOT / "tools/keys" / key).read_text()
    # The keys are for the machine that runs the tests. No image build is sent them: its driver is a wheel.
    assert 'ROOT / "tools/keys" / microsoft_key(system, version)' in (ROOT / "tools/check.py").read_text()
    assert not list((ROOT / "tools/container").glob("*.asc"))


def test_a_bare_machine_is_given_the_library_node_needs_to_start(ran, monkeypatch):
    # Node.js 26's own builds load libatomic, which Ubuntu installs with a compiler and not otherwise. Without
    # it `node` stops before it runs anything, so --setup has to see to it before the first npm command.
    started = type("Started", (), {"returncode": 127, "stdout": "", "stderr": "node: error while loading shared "
                                   "libraries: libatomic.so.1: cannot open shared object file"})()
    monkeypatch.setattr(check.shutil, "which", lambda name: f"/opt/node/bin/{name}")
    monkeypatch.setattr(check.subprocess, "run", lambda *args, **kwargs: started)
    monkeypatch.setattr(check.os, "geteuid", lambda: 0)
    check.setup_node()
    assert [line for line, _ in ran] == ["apt-get update", "apt-get install -y --no-install-recommends libatomic1"]
    ran.clear()
    started.returncode, started.stderr = 0, ""
    check.setup_node()
    assert ran == []  # a Node.js that starts needs nothing
    monkeypatch.setattr(check.shutil, "which", lambda name: None)
    check.setup_node()
    assert ran == []  # and one that is not installed is the stage's to report
    assert check.STAGES["ui"][1] is check.setup_node


def test_a_pipeline_fetches_the_uv_the_image_is_built_with():
    script = (ROOT / "tools/ci.sh").read_text()
    built_with = load_tool("image").bases({})["uv_image"]
    assert re.search(r"^UV_VERSION=(\S+)$", script, re.M)[1] == built_with.rsplit(":", 1)[1]
    # It hands over to the stages and holds no check of its own.
    assert script.rstrip().endswith('exec uv run --frozen tools/check.py "$@"')


def test_nothing_is_published_unless_a_repository_is_named_and_the_image_is_this_commit(ran, monkeypatch, capsys):
    image = check.tool("image")
    monkeypatch.delenv("IHUB_PUBLISH_IMAGE", raising=False)
    assert check.main(["publish"]) == 0
    assert ran == [] and "Publishing is off" in capsys.readouterr().out

    monkeypatch.setenv("IHUB_PUBLISH_IMAGE", "registry.example.com/team/ihub-catalog")
    monkeypatch.setattr(image, "engine", lambda: "docker")
    commit, labelled = "0123456789abcdef0123456789abcdef01234567", []
    monkeypatch.setattr(check.subprocess, "run", lambda *args, **kwargs: type("Run", (), {"stdout": labelled[0]})())
    # Files that differ from the commit, or an image built from another commit, are not what was checked.
    for revision, label in ((commit + "-dirty", commit + "-dirty"), ("unknown", "unknown"), (commit, "another")):
        monkeypatch.setattr(image, "revision", lambda revision=revision: revision)
        labelled[:] = [label + "\n"]
        with pytest.raises(SystemExit):
            check.main(["publish"])
    assert ran == []
    monkeypatch.setattr(image, "revision", lambda: commit)
    labelled[:] = [commit + "\n"]
    assert check.main(["publish"]) == 0
    target = f"registry.example.com/team/ihub-catalog:{commit}"
    assert [line for line, _ in ran] == [f"docker tag {image.IMAGE} {target}", f"docker push {target}"]


def test_the_parts_of_a_stage_together_run_every_test_file_once(ran, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def database(kind):
        yield {"CATALOG_TEST_STORE_POSTGRES_DSN": "postgresql://test"}

    monkeypatch.setattr(check, "test_database", database)
    every = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "apps/catalog/tests").glob("test_*.py"))
    given = []
    for part in ("1/3", "2/3", "3/3"):
        ran.clear()
        assert check.main([f"stores-postgresql:{part}"]) == 0
        # The store's own tests run once, with the first part.
        assert [check.STORE_TESTS[0] in line for line, _ in ran] == ([True, False] if part == "1/3" else [False])
        line, env = ran[-1]
        assert env["CATALOG_TEST_STORE"] == "postgresql"
        given.append([word for word in line.split() if word.startswith("apps/catalog/tests/")])
    assert sorted(file for files in given for file in files) == every and len(every) > 50
    assert max(map(len, given)) - min(map(len, given)) <= 1
    assert check.PART is None  # a part is for the stage it was named with

    ran.clear()
    check.main(["suite:2/2", "app:1/2"])
    whole, isolated = ran[0][0].split(), ran[1][0].split()
    # The suite's parts take the test files of every package and of the application.
    assert any(word.startswith("packages/") for word in whole) and any(word.startswith("apps/") for word in whole)
    assert "packages" not in whole and "apps/catalog/tests" not in whole
    assert "--package" in isolated and every[0] in isolated and every[1] not in isolated


def test_a_part_is_refused_for_a_stage_that_has_none_and_for_a_number_out_of_range(ran):
    for words in (["lint:1/2"], ["app:3/2"], ["app:0/2"], ["suite:half"], ["app:1"], ["image:1/1"]):
        with pytest.raises(SystemExit):
            check.main(words)
    assert ran == []


def test_a_report_is_named_for_its_part(ran, monkeypatch, tmp_path):
    monkeypatch.setenv("IHUB_CHECK_REPORTS", str(tmp_path))
    check.main(["suite:1/2", "suite:2/2"])
    assert [re.search(r"--junitxml=\S+/(\S+)", line)[1] for line, _ in ran] == ["suite-1of2.xml", "suite-2of2.xml"]
