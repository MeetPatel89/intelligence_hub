"""A test process cannot reach a real store, and nothing empties one unasked.

On 13 December 2026 `pytest packages apps` reset the catalog a developer's `.env` named: the library fixed its
settings when the tests under `packages` first imported it, before the app suite's conftest had set its own,
and every app test then ran `seed.reset()`. Tests are no longer kept off real data by the order things are
imported in. These hold the rules of `ihub_semantic.scratch`.

A "real" directory here is one outside the temporary directory and without a marker. The checks that need one
give a child process, or this one, another temporary directory, so a `tmp_path` counts as real.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import pytest

from ihub_semantic import config, scratch, storage, store
from ihub_semantic.storage.engine import server_engine

ROOT = Path(__file__).resolve().parents[3]


def _real(tmp_path, monkeypatch=None) -> Path:
    """A directory that is not disposable: the temporary directory is moved elsewhere for whoever looks."""
    (tmp_path / "tmp").mkdir()
    if monkeypatch is not None:
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    real = tmp_path / "real"
    real.mkdir()
    return real


def _child_env(tmp_path, **extra) -> dict:
    """The environment of a developer's shell: none of the suite's settings, and a temporary directory under
    which the "real" one is not."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CATALOG_", "PYTEST_")) and key not in ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL")}
    env.update(TMPDIR=str(tmp_path / "tmp"), IHUB_CHAT_MODEL="", IHUB_EMBEDDING_MODEL="", **extra)
    return env


def _python(code: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)


def test_the_root_conftest_and_the_library_name_the_same_marker():
    assert f'MARKER = "{scratch.MARKER}"' in (ROOT / "conftest.py").read_text(encoding="utf-8")


def test_this_run_is_on_a_directory_made_for_tests():
    assert scratch.testing()
    assert (config.BASE_DIR / scratch.MARKER).is_file()
    assert store.catalog_database().disposable


# ------------------------------------------------------------ what a test process reads


def test_a_test_process_never_reads_the_checkouts_env_file(monkeypatch):
    read = []
    monkeypatch.setattr(config, "load_dotenv", lambda *args, **kwargs: read.append(args))
    monkeypatch.delenv("CATALOG_DATA_DIR")
    paths = config.CatalogPaths.from_env()
    assert read == []
    assert (paths.data / scratch.MARKER).is_file() and paths.data != paths.home / "data"


def test_a_test_reads_the_env_file_of_a_home_it_names(tmp_path, monkeypatch):
    read = []
    monkeypatch.setattr(config, "load_dotenv", lambda path, **kwargs: read.append(path))
    monkeypatch.delenv("CATALOG_DATA_DIR")
    monkeypatch.setenv("CATALOG_HOME", str(tmp_path))
    paths = config.CatalogPaths.from_env()
    assert read == [tmp_path / ".env"] and paths.data == tmp_path / "data"


def test_a_test_process_stops_on_a_real_data_directory(tmp_path, monkeypatch):
    real = _real(tmp_path, monkeypatch)
    monkeypatch.setenv("CATALOG_DATA_DIR", str(real))
    with pytest.raises(scratch.NotDisposable, match="was not made for tests"):
        config.CatalogPaths.from_env()
    scratch.mark(real)
    assert config.CatalogPaths.from_env().data == real


# ------------------------------------------------------------ what a test process opens


def test_a_test_process_cannot_open_a_real_sqlite_store(tmp_path, monkeypatch):
    real = _real(tmp_path, monkeypatch)
    with pytest.raises(scratch.NotDisposable):
        storage.sqlite_database(real / "catalog.db")
    assert list(real.iterdir()) == []


def test_a_test_process_cannot_open_a_real_server_schema():
    # Refused before any connection is tried: nothing listens at this address.
    with pytest.raises(scratch.NotDisposable, match="ihub_t_"):
        server_engine(storage.StoreSettings("postgresql", "postgresql://nobody@127.0.0.1:1/none", "ihub"))


def test_only_a_schema_named_for_tests_is_dropped(tmp_path):
    database = storage.sqlite_database(tmp_path / "any.db")
    database.schema = "ihub"
    with pytest.raises(scratch.NotDisposable):
        database.drop_schema()


# ------------------------------------------------------------ what is emptied


SEED = "from ihub_semantic import seed; seed.ensure_seeded()"


def _catalog_id(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT value FROM meta WHERE key = 'catalog_id'").fetchone()[0]
    finally:
        conn.close()


def test_a_real_workspace_is_reset_only_for_an_operator_and_kept_first(tmp_path):
    real = _real(tmp_path)
    env = _child_env(tmp_path, CATALOG_HOME=str(real), CATALOG_PROFILE="licensing", CATALOG_SOURCE="sqlite")
    made = _python(SEED, env)
    assert made.returncode == 0, made.stderr
    catalog = real / "data" / "catalog.db"
    before, identity = catalog.read_bytes(), _catalog_id(catalog)

    for emptied in ("seed.reset()", "store.clear()", "run_store.clear()", "seed.seed_catalog()"):
        refused = _python(f"from ihub_semantic import run_store, seed, store; {emptied}", env)
        assert refused.returncode != 0 and "NotDisposable" in refused.stderr, (emptied, refused.stderr)
        assert catalog.read_bytes() == before, emptied

    asked = _python("from ihub_semantic import seed; seed.reset(operator=True)", env)
    assert asked.returncode == 0, asked.stderr
    assert _catalog_id(catalog) != identity
    kept = sorted(catalog.parent.glob("catalog.db.before-reset-*.bak"))
    assert len(kept) == 1 and _catalog_id(kept[0]) == identity
    assert list(catalog.parent.glob("runs.db.before-reset-*.bak"))


def test_a_reset_keeps_the_newest_copies_only(tmp_path):
    path = tmp_path / "catalog.db"
    sqlite3.connect(path).close()
    for stamp in ("20260101T000000Z", "20260102T000000Z", "20260103T000000Z"):
        path.with_name(f"catalog.db.before-reset-{stamp}.bak").write_bytes(b"")
    made = storage.keep_copies([path, tmp_path / "absent.db"])
    assert len(made) == 1
    kept = sorted(p.name for p in tmp_path.glob("catalog.db.before-reset-*.bak"))
    assert len(kept) == storage.COPIES_KEPT and "catalog.db.before-reset-20260101T000000Z.bak" not in kept


def test_a_shared_server_store_is_reset_only_when_named(tmp_path, monkeypatch):
    from ihub_semantic import seed

    class Shared:
        disposable, path, schema = False, None, "ihub"

    monkeypatch.setattr(store, "catalog_database", lambda: Shared())
    monkeypatch.setattr(seed, "_reset", lambda: pytest.fail("the store was emptied"))
    with pytest.raises(scratch.NotDisposable):
        seed.reset()
    with pytest.raises(scratch.NotDisposable, match="--reset-store ihub"):
        seed.reset(operator=True)
    with pytest.raises(scratch.NotDisposable):
        seed.reset(operator=True, schema="other")
    done = []
    monkeypatch.setattr(seed, "_reset", lambda: done.append(True))
    seed.reset(operator=True, schema="ihub")
    assert done == [True]


# ------------------------------------------------------------ the run that erased a catalog


def test_probe():
    """Run by the two tests below in a pytest of their own: says where that run kept its catalog."""
    target = os.environ.get("IHUB_ISOLATION_PROBE")
    if not target:
        pytest.skip("run inside a nested pytest")
    Path(target).write_text(json.dumps({"data": str(config.BASE_DIR), "profile": config.PROFILE,
                                        "marked": (config.BASE_DIR / scratch.MARKER).is_file(),
                                        "seeded": store.exists()}), encoding="utf-8")


def _workspace(tmp_path) -> tuple[Path, bytes]:
    """A developer's home: an `.env` naming a blank workspace, and a catalog that holds work."""
    real = _real(tmp_path)
    (real / ".env").write_text(f"CATALOG_DATA_DIR={real / 'data'}\nCATALOG_PROFILE=blank\nCATALOG_SOURCE=azure-sql\n",
                               encoding="utf-8")
    catalog = real / "data" / "blank" / "catalog.db"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(b"work that must survive")
    return real, catalog.read_bytes()


def _nested(tmp_path, *args: str, **env) -> subprocess.CompletedProcess:
    probe = "apps/catalog/tests/test_isolation.py::test_probe"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args, probe],
                          env=_child_env(tmp_path, IHUB_ISOLATION_PROBE=str(tmp_path / "probe.json"), **env),
                          cwd=ROOT, capture_output=True, text=True, timeout=300)


def _untouched(real: Path, content: bytes) -> bool:
    files = sorted(p.relative_to(real).as_posix() for p in real.rglob("*") if p.is_file())
    return files == [".env", "data/blank/catalog.db"] and (real / "data/blank/catalog.db").read_bytes() == content


def test_library_tests_collected_before_the_app_suite_leave_a_real_catalog_alone(tmp_path):
    """The order that erased a catalog: tests under `packages` import the library, then an app test resets."""
    real, content = _workspace(tmp_path)
    run = _nested(tmp_path, "packages/ihub-semantic/tests/test_cards.py",
                  CATALOG_HOME=str(real), CATALOG_DATA_DIR=str(real / "data"), CATALOG_PROFILE="blank")
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]
    probe = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert probe["profile"] == "licensing" and probe["marked"] and probe["seeded"]
    assert Path(probe["data"]).parent == tmp_path / "tmp"
    assert _untouched(real, content)


def test_without_the_conftest_a_test_run_stops_at_a_real_catalog(tmp_path):
    """Nothing set the suite's settings, and the environment names real work: the library refuses it."""
    real, content = _workspace(tmp_path)
    for env in ({"CATALOG_HOME": str(real)},  # the home's .env names the data directory
                {"CATALOG_DATA_DIR": str(real / "data"), "CATALOG_PROFILE": "blank", "CATALOG_SOURCE": "azure-sql"}):
        run = _nested(tmp_path, "--noconftest", **env)
        assert run.returncode != 0 and "NotDisposable" in run.stdout + run.stderr, run.stdout[-3000:]
        assert not (tmp_path / "probe.json").exists()
        assert _untouched(real, content)
