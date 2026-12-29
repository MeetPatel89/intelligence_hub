"""Resolve one deployment's logical sample profile and physical source."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from dotenv import load_dotenv

from . import scratch


@dataclass(frozen=True)
class CatalogPaths:
    home: Path
    data: Path

    @classmethod
    def from_env(cls):
        # An installed wheel can run in any deployment directory.
        checkout = next((p for p in Path(__file__).resolve().parents
                         if (p / "apps/catalog/pyproject.toml").is_file()), Path.cwd())
        given = os.environ.get("CATALOG_HOME")
        home = Path(given or checkout).resolve()
        # These values are fixed when this module is first imported, so a test's own settings count only if
        # they were in the environment by then. A test process therefore never depends on that: it does not
        # read the developer's `.env` (only that of a home a test names), it gets a new temporary data
        # directory when none was given, and it stops here if the one given is real. See `scratch`.
        testing = scratch.testing()
        if given or not testing:
            load_dotenv(home / ".env", override=False)
        data = os.environ.get("CATALOG_DATA_DIR")
        if data:
            data = Path(data)
        else:
            data = scratch.directory() if testing and not given else home / "data"
        scratch.require_test_path(data, "the data directory")
        return cls(home, data)


PATHS = CatalogPaths.from_env()
PROFILE = (os.environ.get("CATALOG_PROFILE") or "").strip() or "blank"
VENDOR = os.environ.get("CATALOG_SOURCE", "azure-sql" if PROFILE == "blank" else "sqlite")
if PROFILE not in ("licensing", "clinvar", "blank", "local"):
    raise ValueError(f"Unknown CATALOG_PROFILE {PROFILE!r}. Choose licensing, clinvar, local or blank.")
if PROFILE == "licensing" and VENDOR != "sqlite":
    raise ValueError("The licensing demo uses SQLite. Choose CATALOG_PROFILE=blank for an existing Azure SQL database.")
if PROFILE == "local" and (VENDOR != "sqlite" or not os.environ.get("CATALOG_SQLITE_PATH")):
    raise ValueError("A local workspace requires CATALOG_SOURCE=sqlite and CATALOG_SQLITE_PATH.")
if PROFILE == "blank" and VENDOR != "azure-sql":
    raise ValueError("The blank workspace requires CATALOG_SOURCE=azure-sql.")
SOURCE_SCHEMA = os.environ.get("CATALOG_SOURCE_SCHEMA", "dbo") if PROFILE in ("blank", "local") else "clinvar_sample"
if not SOURCE_SCHEMA or "." in SOURCE_SCHEMA:
    raise ValueError("CATALOG_SOURCE_SCHEMA must name one schema.")
BASE_DIR = PATHS.data
DATA_DIR = BASE_DIR if PROFILE == "licensing" else BASE_DIR / PROFILE
if PROFILE == "local":
    local_path = Path(os.environ["CATALOG_SQLITE_PATH"]).resolve()
    DATA_DIR = DATA_DIR / hashlib.sha256(str(local_path).encode()).hexdigest()[:20]
CATALOG_DB = DATA_DIR / "catalog.db"
# Recorded agent runs, with the prompts and tool results they captured. Kept apart from the catalog.
RUNS_DB = DATA_DIR / "runs.db"
# The earlier turns of conversations, which follow-up questions are read with. Kept apart from both.
CONVERSATIONS_DB = DATA_DIR / "conversations.db"
SOURCE_DB = DATA_DIR / ("demo_source.db" if PROFILE == "licensing" else "clinvar_source.db")
if PROFILE == "local":
    SOURCE_DB = local_path
CONNECTION = "demo" if PROFILE == "licensing" else PROFILE


def _setting(name: str, default, low, high, cast=float):
    """A bounded number from the environment; blank means the default. See docs/scale.md."""
    raw = (os.environ.get(name) or "").strip()
    try:
        value = cast(raw) if raw else default
    except ValueError:
        raise ValueError(f"{name} must be a number between {low} and {high}.") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}.")
    return value


# What one server process may keep of the word index in its memory, in megabytes, to answer searches without
# asking the store (`storage.fulltext.Mirror`). 0 keeps none. The reference catalog takes about 22.
SEARCH_MEMORY_MB = _setting("CATALOG_SEARCH_MEMORY_MB", 256.0, 0, 65536)
# Time limit of one source query, unless a caller asks for less.
QUERY_TIMEOUT_S = _setting("CATALOG_QUERY_TIMEOUT_S", 5.0, 0.5, 60)
# Discovery reflects the schema in batches of this many tables, each statement with its own time limit, on this
# many connections at once, and stops after the budget to resume later. A batch statement binds its names and up to
# three more values, so 400 keeps it under the 500-parameter rule. The defaults are the fastest measured on SQL
# Server at the reference scale (docs/scale.md); more connections were slower there.
DISCOVERY_BATCH = _setting("CATALOG_DISCOVERY_BATCH", 200, 1, 400, int)
DISCOVERY_STATEMENT_TIMEOUT_S = _setting("CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S", 30.0, 1, 600)
DISCOVERY_WORKERS = _setting("CATALOG_DISCOVERY_WORKERS", 1, 1, 16, int)
DISCOVERY_BUDGET_S = _setting("CATALOG_DISCOVERY_BUDGET_S", 1800.0, 10, 86_400)
# How often the server reads what changed in the source schema while it runs, besides at startup.
DISCOVERY_REFRESH_S = _setting("CATALOG_DISCOVERY_REFRESH_S", 600.0, 10, 86_400)
# An answer returns ANSWER_ROWS rows when its plan names no limit, and a plan may ask for ANSWER_MAX_ROWS at most.
# 50,000 is the ceiling of one source read (`SqlSource.query`): an answer is one statement and one response.
ANSWER_ROWS = _setting("CATALOG_ANSWER_ROWS", 200, 1, 50_000, int)
ANSWER_MAX_ROWS = _setting("CATALOG_ANSWER_MAX_ROWS", 50_000, 1, 50_000, int)
if ANSWER_ROWS > ANSWER_MAX_ROWS:
    raise ValueError("CATALOG_ANSWER_ROWS must be at most CATALOG_ANSWER_MAX_ROWS.")
# A data check (key uniqueness, mapped values, relationship cardinality) reads at most this many rows of a dataset.
CHECK_MAX_ROWS = _setting("CATALOG_CHECK_MAX_ROWS", 1_000_000, 1_000, 100_000_000, int)
# Reading a reference query measures each of its joins on the source. An answer of the source, figures or a
# refusal, is kept this long, so a query read again (after an accept, in a follow-up, on another instance) does
# not measure the same join again. Measuring on request always asks the source. 0 keeps nothing.
MEASURE_MAX_AGE_S = _setting("CATALOG_MEASURE_MAX_AGE_S", 600.0, 0, 86_400)
# Running checks on request ("Run checks", "Run tests") or before publishing stops starting new ones after this long;
# what is left stays pending.
CHECK_BUDGET_S = _setting("CATALOG_CHECK_BUDGET_S", 120.0, 5, 3_600)
# A page that shows one element's issues may run that element's data checks itself when they need no more than
# this many source statements; otherwise they wait for "Run checks". 0 runs none.
IMPLICIT_CHECKS = _setting("CATALOG_IMPLICIT_CHECKS", 8, 0, 50, int)


def _flag(name: str, default: bool) -> bool:
    """A switch from the environment; blank means the default. A value that is neither is refused, so a
    misspelt "false" cannot leave something on."""
    raw = (os.environ.get(name) or "").strip().lower()
    if raw not in ("", "true", "1", "yes", "on", "false", "0", "no", "off"):
        raise ValueError(f"{name} must be true or false.")
    return default if not raw else raw in ("true", "1", "yes", "on")


# A data dictionary import (`ihub_semantic.dictionary`) reads at most this many rows of a file and leaves the
# catalog with at most this many datasets, the size the model index and the prompts are built for. Above it the
# import asks which of the file's domains to bring in (docs/scale.md, D-31).
DICTIONARY_MAX_ROWS = _setting("CATALOG_DICTIONARY_MAX_ROWS", 200_000, 100, 1_000_000, int)
DICTIONARY_MAX_DATASETS = _setting("CATALOG_DICTIONARY_MAX_DATASETS", 500, 1, 2_000, int)
# Whether a developer or a reviewer may publish an import at once, with every definition marked unreviewed.
# False where each import must be reviewed before it is published.
QUICK_PUBLISH = _flag("CATALOG_QUICK_PUBLISH", True)
