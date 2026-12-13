import os
import tempfile

os.environ["CATALOG_DATA_DIR"] = tempfile.mkdtemp(prefix="catalog-test-")
os.environ["CATALOG_PROFILE"] = "licensing"
os.environ["CATALOG_SOURCE"] = "sqlite"
# Empty exported selectors also override developer-machine settings loaded from .env.
for key in ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL", "LLM_MODEL", "EMBEDDING_MODEL",
            "IHUB_CAPTURE_CONTENT", "IHUB_RUN_RETENTION_DAYS", "IHUB_RUN_RESULT_ROWS",
            "IHUB_CONVERSATION_RETENTION_DAYS",
            *(f"{agent}_HISTORY_{key}" for agent in ("ASSISTANT", "ANSWERING") for key in ("TURNS", "TURN_TOKENS", "TOKENS"))):
    os.environ[key] = ""

# Where the suite keeps the app's own state: SQLite files in the temporary directory, or with
# CATALOG_TEST_STORE=postgresql|azure-sql a schema of its own in the database CATALOG_TEST_STORE_POSTGRES_DSN or
# CATALOG_TEST_STORE_MSSQL_DSN names, dropped when the run ends. Use a database kept for tests.
STORE = os.environ.get("CATALOG_TEST_STORE") or "sqlite"
for key in ("CATALOG_STORE_DSN", "CATALOG_STORE_SCHEMA", "CATALOG_STORE_AZURE_AUTH", "CATALOG_STORE_AZURE_SERVER",
            "CATALOG_STORE_AZURE_DATABASE"):
    os.environ[key] = ""
os.environ["CATALOG_STORE"] = STORE
if STORE != "sqlite":
    import atexit
    import secrets

    source = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}[STORE]
    if not os.environ.get(source):
        raise SystemExit(f"CATALOG_TEST_STORE={STORE} needs {source}, the test database to make a schema in.")
    os.environ["CATALOG_STORE_DSN"] = os.environ[source]
    os.environ["CATALOG_STORE_SCHEMA"] = "ihub_t_" + secrets.token_hex(5)

    def drop_schema():
        from ihub_semantic import storage
        storage.drop_schema()

    atexit.register(drop_schema)

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from ihub_semantic import config, seed  # noqa: E402

# Every test here empties and reseeds the catalog it is configured with. The settings above apply only when this
# file is read before anything imports `ihub_semantic`: `pytest packages apps` reads it too late, and the suite
# would then reset the catalog `.env` names. Stop before any test when that happened.
if config.PROFILE != "licensing" or config.BASE_DIR.resolve() != Path(os.environ["CATALOG_DATA_DIR"]).resolve():
    pytest.exit(f"These tests would reset the catalog in {config.DATA_DIR}: ihub_semantic was configured before "
                "the suite's own settings applied. Run pytest with no path, or name apps/catalog/tests.", returncode=4)


@pytest.fixture(autouse=True)
def fresh_catalog(monkeypatch):
    # Exercise local codec framing without downloading a vocabulary in offline tests.
    class FixtureEncoding:
        def encode_ordinary(self, text):
            return range((len(text) + 3) // 4)

    monkeypatch.setattr("ihub_providers.counting.load_encoding", lambda model, profile: FixtureEncoding())
    seed.reset()
    yield
