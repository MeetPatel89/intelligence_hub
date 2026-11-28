import os
import tempfile

os.environ["CATALOG_DATA_DIR"] = tempfile.mkdtemp(prefix="catalog-test-")
os.environ["CATALOG_PROFILE"] = "licensing"
os.environ["CATALOG_SOURCE"] = "sqlite"
# Empty exported selectors also override developer-machine settings loaded from .env.
for key in ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL", "LLM_MODEL", "EMBEDDING_MODEL"):
    os.environ[key] = ""

import pytest  # noqa: E402

from ihub_semantic import seed  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_catalog():
    seed.reset()
    yield
