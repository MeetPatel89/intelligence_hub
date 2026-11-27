"""Resolve one deployment's logical sample profile and physical source."""

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=False)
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
BASE_DIR = Path(os.environ.get("CATALOG_DATA_DIR", ROOT / "data"))
DATA_DIR = BASE_DIR if PROFILE == "licensing" else BASE_DIR / PROFILE
CATALOG_DB = DATA_DIR / "catalog.db"
SOURCE_DB = DATA_DIR / ("demo_source.db" if PROFILE == "licensing" else "clinvar_source.db")
CONNECTION = "demo" if PROFILE == "licensing" else PROFILE
