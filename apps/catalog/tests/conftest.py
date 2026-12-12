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

import pytest  # noqa: E402

from ihub_semantic import seed  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_catalog(monkeypatch):
    # Exercise local codec framing without downloading a vocabulary in offline tests.
    class FixtureEncoding:
        def encode_ordinary(self, text):
            return range((len(text) + 3) // 4)

    monkeypatch.setattr("ihub_providers.counting.load_encoding", lambda model, profile: FixtureEncoding())
    seed.reset()
    yield
