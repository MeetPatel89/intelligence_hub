"""The settings every test run starts from, whatever path pytest was given.

pytest loads this file before it collects anything, for every path under the repository, so these settings are
in the environment before a test can import `ihub_semantic`. They used to be set by the app suite's own
conftest, which pytest loads first only when `apps/catalog/tests` itself is named: `pytest packages apps`
imported the library before it and the app tests then reset the catalog `.env` names.

This file is not what keeps tests off real data. `ihub_semantic.scratch` is: a test process cannot open a
store that was not made for tests, with or without this file. Standard library only, since every package's
isolated test run loads it.
"""
import atexit
import os
from pathlib import Path
import secrets
import shutil
import tempfile

# The same name as `ihub_semantic.scratch.MARKER`; `test_isolation.py` holds the two together.
MARKER = ".ihub-disposable"

DATA = Path(tempfile.mkdtemp(prefix="catalog-test-"))
(DATA / MARKER).write_text("Made for tests. Everything here may be deleted.\n", encoding="utf-8")
atexit.register(shutil.rmtree, DATA, ignore_errors=True)

os.environ.pop("CATALOG_HOME", None)  # a test that wants a home names a temporary one for its own subprocess
os.environ["CATALOG_TESTING"] = "1"
os.environ["CATALOG_DATA_DIR"] = str(DATA)
os.environ["CATALOG_PROFILE"] = "licensing"
os.environ["CATALOG_SOURCE"] = "sqlite"
# Empty exported selectors also override settings a developer's shell exports.
for key in ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL", "LLM_MODEL", "EMBEDDING_MODEL",
            "IHUB_CAPTURE_CONTENT", "IHUB_RUN_RETENTION_DAYS", "IHUB_RUN_RESULT_ROWS",
            "IHUB_REPOSITORIES_FILE", "CATALOG_GITHUB_TOKEN", "INVESTIGATION_READS", "INVESTIGATION_SECONDS",
            "IHUB_CONVERSATION_RETENTION_DAYS", "ANSWERING_SUMMARY", "CATALOG_ANSWER_ROWS", "CATALOG_ANSWER_MAX_ROWS",
            *(f"{agent}_HISTORY_{key}" for agent in ("ASSISTANT", "ANSWERING") for key in ("TURNS", "TURN_TOKENS", "TOKENS"))):
    os.environ[key] = ""

# Where the suite keeps the app's own state: SQLite files in the temporary directory, or with
# CATALOG_TEST_STORE=postgresql|azure-sql a schema of its own in the database CATALOG_TEST_STORE_POSTGRES_DSN or
# CATALOG_TEST_STORE_MSSQL_DSN names, dropped when the run ends (`apps/catalog/tests/conftest.py`). Use a
# database kept for tests.
STORE = os.environ.get("CATALOG_TEST_STORE") or "sqlite"
for key in ("CATALOG_STORE_DSN", "CATALOG_STORE_SCHEMA", "CATALOG_STORE_AZURE_AUTH", "CATALOG_STORE_AZURE_SERVER",
            "CATALOG_STORE_AZURE_DATABASE"):
    os.environ[key] = ""
os.environ["CATALOG_STORE"] = STORE
if STORE != "sqlite":
    source = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}.get(STORE)
    if not source or not os.environ.get(source):
        raise SystemExit(f"CATALOG_TEST_STORE={STORE} needs {source or 'postgresql or azure-sql'}"
                         + (", the test database to make a schema in." if source else "."))
    os.environ["CATALOG_STORE_DSN"] = os.environ[source]
    os.environ["CATALOG_STORE_SCHEMA"] = "ihub_t_" + secrets.token_hex(5)
