"""Resolve one deployment's logical sample profile and physical source."""

from dataclasses import dataclass
import os
from pathlib import Path
from dotenv import load_dotenv

@dataclass(frozen=True)
class CatalogPaths:
    home: Path
    data: Path

    @classmethod
    def from_env(cls):
        # An installed wheel can run in any deployment directory.
        checkout = next((p for p in Path(__file__).resolve().parents
                         if (p / "apps/catalog/pyproject.toml").is_file()), Path.cwd())
        home = Path(os.environ.get("CATALOG_HOME", checkout)).resolve()
        load_dotenv(home / ".env", override=False)
        return cls(home, Path(os.environ.get("CATALOG_DATA_DIR", home / "data")))


PATHS = CatalogPaths.from_env()
PROFILE = (os.environ.get("CATALOG_PROFILE") or "").strip() or "blank"
VENDOR = os.environ.get("CATALOG_SOURCE", "azure-sql" if PROFILE == "blank" else "sqlite")
if PROFILE not in ("licensing", "clinvar", "blank"):
    raise ValueError(f"Unknown CATALOG_PROFILE {PROFILE!r}. Choose licensing, clinvar or blank.")
if PROFILE == "licensing" and VENDOR != "sqlite":
    raise ValueError("The licensing demo uses SQLite. Choose CATALOG_PROFILE=blank for an existing Azure SQL database.")
if PROFILE == "blank" and VENDOR != "azure-sql":
    raise ValueError("The blank workspace requires CATALOG_SOURCE=azure-sql.")
SOURCE_SCHEMA = os.environ.get("CATALOG_SOURCE_SCHEMA", "dbo") if PROFILE == "blank" else "clinvar_sample"
if not SOURCE_SCHEMA or "." in SOURCE_SCHEMA:
    raise ValueError("CATALOG_SOURCE_SCHEMA must name one schema.")
BASE_DIR = PATHS.data
DATA_DIR = BASE_DIR if PROFILE == "licensing" else BASE_DIR / PROFILE
CATALOG_DB = DATA_DIR / "catalog.db"
SOURCE_DB = DATA_DIR / ("demo_source.db" if PROFILE == "licensing" else "clinvar_source.db")
CONNECTION = "demo" if PROFILE == "licensing" else PROFILE
