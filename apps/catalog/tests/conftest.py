"""The app suite: every test starts from a freshly seeded licensing catalog.

The settings it runs with are the repository's `conftest.py`, loaded before anything is collected."""
import os
from pathlib import Path

import pytest

from ihub_semantic import config, seed, storage

if os.environ["CATALOG_STORE"] != "sqlite":
    import atexit

    atexit.register(storage.drop_schema)  # the schema the root conftest named for this run

# Every test here empties and reseeds the catalog it is configured with. `ihub_semantic.scratch` already stops
# a test process on a real store. This also stops one whose settings are not the suite's own, as when a plugin
# imported the library before the root conftest ran.
if config.PROFILE != "licensing" or config.BASE_DIR.resolve() != Path(os.environ["CATALOG_DATA_DIR"]).resolve():
    pytest.exit(f"The app tests are configured for {config.DATA_DIR} ({config.PROFILE}), not the suite's own "
                "temporary directory: ihub_semantic was imported before the repository's conftest.py ran.",
                returncode=4)


@pytest.fixture(autouse=True)
def fresh_catalog(monkeypatch):
    # Exercise local codec framing without downloading a vocabulary in offline tests.
    class FixtureEncoding:
        def encode_ordinary(self, text):
            return range((len(text) + 3) // 4)

    monkeypatch.setattr("ihub_providers.counting.load_encoding", lambda model, profile: FixtureEncoding())
    seed.reset()
    yield
