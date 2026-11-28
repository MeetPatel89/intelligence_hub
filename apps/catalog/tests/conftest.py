import os
import tempfile

os.environ["CATALOG_DATA_DIR"] = tempfile.mkdtemp(prefix="catalog-test-")
os.environ["CATALOG_PROFILE"] = "licensing"
os.environ["CATALOG_SOURCE"] = "sqlite"
os.environ.pop("LLM_BASE_URL", None)
os.environ.pop("EMBEDDING_BASE_URL", None)
os.environ.pop("EMBEDDING_MODEL", None)

import pytest  # noqa: E402

from ihub_semantic import seed  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_catalog():
    seed.reset()
    yield
