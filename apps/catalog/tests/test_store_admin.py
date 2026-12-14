"""`catalog store` creates, checks and fills the place the app keeps its own state.

A workspace is made on SQLite files in a process of its own, then copied into an empty store of the kind the
suite runs on: another data directory on SQLite, a schema of its own on PostgreSQL or Azure SQL."""

import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from catalog_api.app import app

ROOT = Path(__file__).resolve().parents[3]
KIND = os.environ["CATALOG_STORE"]

# A published sample catalog with an open change set, two answers asked in one conversation and their runs.
AUTHOR = """
from fastapi.testclient import TestClient
from catalog_api.app import app
from ihub_semantic import store

DEV = {"X-User": "j.doe", "X-Role": "developer"}
with TestClient(app) as http:
    licenses = http.get("/api/model/dataset/licenses").json()["body"]
    edit = http.post("/api/edit", headers=DEV, json={"kind": "dataset", "element_id": "licenses",
                                                     "after": {**licenses, "description": "Copied with its draft"}})
    assert edit.status_code == 200, edit.text
    for turn, question in enumerate(("How many licenses are there?", "now by status"), 1):
        asked = http.post("/api/ask", headers=DEV, json={"domain": "producer_licensing", "question": question,
                                                         "session": "copied", "turn": str(turn)})
        assert asked.status_code == 200, asked.text
    store.add_decision("dataset:licenses", "note", "Kept through the copy", author="j.doe")
"""

# What a workspace holds, read the way the app reads it. With `--write`, also what the next write is numbered.
READ = """
import json, sys
from ihub_semantic import conversation_store, run_store, store

model = store.published_model()
found = {
    "version": model.version,
    "objects": [(kind, body.get("name")) for kind in sorted(model.elements) for body in model.all(kind)],
    "change_sets": [(cs["id"], cs["title"], cs["status"]) for cs in store.list_change_sets()],
    "draft": [store.get_model(cs["id"]).dataset("licenses")["description"]
              for cs in store.list_change_sets("open")],
    "decisions": [(d["element"], d["text"]) for d in store.list_decisions()],
    "runs": sorted((run["id"], run["agent"], run["status"]) for run in run_store.list_runs(limit=50)["runs"]),
    "turns": [turn.question for turn in
              conversation_store.current().earlier("j.doe", "answering", "copied", limit=10)[0]],
}
if "--write" in sys.argv:
    store.add_decision("dataset:licenses", "note", "Written after the copy", author="j.doe")
    found["newest"] = store.list_decisions(limit=1)[0]["text"]
print(json.dumps(found))
"""


def run(env, *command, check=True):
    done = subprocess.run([sys.executable, *command], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    shown = done.stdout + done.stderr
    # Whatever happens, the connection string stays out of what a command prints.
    assert not env.get("CATALOG_STORE_DSN") or env["CATALOG_STORE_DSN"] not in shown
    if check:
        assert done.returncode == 0, shown[-3000:]
    return done


def store_command(env, *args, check=True):
    return run(env, "-m", "catalog_api.cli", "store", *args, check=check)


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    directory = tmp_path_factory.mktemp("copy-from")
    env = dict(os.environ, CATALOG_STORE="sqlite", CATALOG_DATA_DIR=str(directory))
    run(env, "-c", AUTHOR)
    return directory, json.loads(run(env, "-c", READ).stdout)


@pytest.fixture
def target(tmp_path):
    """The settings of an empty store of the suite's kind, removed afterwards."""
    env = dict(os.environ, CATALOG_DATA_DIR=str(tmp_path / "to"))
    if KIND != "sqlite":
        env["CATALOG_STORE_SCHEMA"] = "ihub_t_" + secrets.token_hex(5)
    yield env
    if KIND != "sqlite":
        run(env, "-c", "from ihub_semantic import storage; storage.drop_schema()")


def test_a_workspace_is_copied_whole_and_reads_the_same(source, target):
    directory, held = source
    assert held["version"] == 1 and held["objects"] and len(held["runs"]) == 2 and len(held["turns"]) == 2
    assert held["draft"] == ["Copied with its draft"]

    before = json.loads(store_command(target, "check").stdout)
    assert before["store"]["kind"] == KIND and not before["problems"]
    assert not any(found["created"] for found in before["stores"].values())

    report = json.loads(store_command(target, "copy", "--from", str(directory)).stdout)
    assert all(found["copied"] for found in report["stores"].values()) and report["to"]["kind"] == KIND
    rows = report["stores"]["catalog"]["rows"]
    assert rows["elements"] == len(held["objects"]) and rows["change_sets"] == 2 and rows["decisions"] >= 1
    assert report["stores"]["runs"]["rows"]["agent_runs"] == 2

    after = json.loads(store_command(target, "check").stdout)
    assert all(found["created"] for found in after["stores"].values())
    assert after["stores"]["catalog"]["rows"] == {**before["stores"]["catalog"].get("rows", {}), **rows}
    # The catalog keeps its identity, so the search index built for it is still its index.
    with sqlite3.connect(directory / "catalog.db") as con:
        assert after["stores"]["catalog"]["catalog_id"] == con.execute(
            "SELECT value FROM meta WHERE key='catalog_id'").fetchone()[0]

    arrived = json.loads(run(target, "-c", READ, "--write").stdout)
    # The next row is numbered after the copied ones: it is the newest of its list.
    assert arrived.pop("newest") == "Written after the copy"
    assert arrived == held

    again = store_command(target, "copy", "--from", str(directory), check=False)
    assert again.returncode == 1 and "already holds rows" in again.stderr
    assert json.loads(run(target, "-c", READ).stdout)["change_sets"] == held["change_sets"]


def test_some_stores_can_be_left_out(source, target):
    directory, held = source
    report = json.loads(store_command(target, "copy", "--from", str(directory), "--stores", "catalog").stdout)
    assert list(report["stores"]) == ["catalog"]
    arrived = json.loads(run(target, "-c", READ).stdout)
    assert arrived["change_sets"] == held["change_sets"] and arrived["runs"] == [] and arrived["turns"] == []


def test_a_copy_that_cannot_be_whole_is_refused_before_anything_is_written(source, target, tmp_path):
    directory, _ = source
    missing = store_command(target, "copy", "--from", str(tmp_path / "nowhere"), check=False)
    assert missing.returncode == 1 and "not a data directory" in missing.stderr
    unknown = store_command(target, "copy", "--from", str(directory), "--stores", "catalog,vectors", check=False)
    assert unknown.returncode == 1 and "Unknown store 'vectors'" in unknown.stderr

    old = tmp_path / "old"
    old.mkdir()
    with sqlite3.connect(directory / "catalog.db") as con, sqlite3.connect(old / "catalog.db") as kept:
        con.backup(kept)
        kept.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    refused = store_command(target, "copy", "--from", str(old), check=False)
    assert refused.returncode == 1 and "catalog migrate" in refused.stderr

    found = json.loads(store_command(target, "check").stdout)["stores"]["catalog"]
    assert not found.get("rows", {}).get("elements")


def test_init_creates_an_empty_store_and_can_be_repeated(target):
    assert json.loads(store_command(target, "check").stdout)["search"]["created"] is False  # a check makes nothing
    first = json.loads(store_command(target, "init").stdout)
    assert all(found["created"] for found in first["stores"].values()) and not first["problems"]
    # The word index is made with the stores, empty: searches and the indexer fill it.
    assert first["search"]["created"] is True and first["search"]["texts"] == 0
    assert first["stores"]["catalog"]["format"] == first["stores"]["catalog"]["current_format"]
    assert first["stores"]["runs"]["layout"] == first["stores"]["runs"]["current_layout"]
    assert json.loads(store_command(target, "init").stdout) == first


@pytest.mark.skipif(KIND == "sqlite", reason="older formats are upgraded where they exist, in SQLite catalogs")
def test_migrate_says_where_older_formats_are_upgraded(target):
    refused = run(target, "-m", "catalog_api.cli", "migrate", check=False)
    assert refused.returncode == 1 and "catalog store copy" in refused.stderr


def test_status_names_the_store_and_never_its_credentials():
    with TestClient(app) as http:
        shown = http.get("/api/status").json()["store"]
    assert shown["kind"] == KIND and set(shown) <= {"kind", "schema", "host", "database"}
