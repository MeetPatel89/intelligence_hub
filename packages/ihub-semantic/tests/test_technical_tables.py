"""The technical catalog lists source tables a page at a time, searched on the server (docs/scale.md, B-5)."""
import pytest
import sqlalchemy as sa

from ihub_semantic import db, scale_fixture as sf, technical
from ihub_semantic.extract import discovered_dataset
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.sources import SQLiteSource

PLAN = sf.layout(*sf.PROFILES["tiny"])
NAMES = sorted(t["name"] for t in PLAN["tables"])


@pytest.fixture()
def source(tmp_path, monkeypatch):
    found = SQLiteSource(sf.cached_sqlite("tiny"), "local", cache_dir=tmp_path)
    monkeypatch.setattr(db, "active_source", lambda: found)
    monkeypatch.setattr(technical, "active_source", lambda: found)
    found.snapshot()
    return found


def counted(source):
    seen = []
    sa.event.listen(source.reader, "before_cursor_execute",
                    lambda *a: seen.append(a[2]) if "count(" in a[2].lower() else None)
    return seen


def model_over(*tables):
    found = {t["name"]: t for t in db.source_schema()}
    datasets = [normalize("dataset", discovered_dataset(found[name], sf.DOMAIN)) for name in tables]
    return Model({"dataset": {d["name"]: d for d in datasets},
                  "domain": {sf.DOMAIN: normalize("domain", {"name": sf.DOMAIN, "label": "Scale"})}})


def test_a_page_is_bounded_and_counts_rows_for_its_own_tables(source):
    counts = counted(source)
    page = technical.table_page(limit=5)
    assert [t["name"] for t in page["tables"]] == NAMES[:5] and page["total"] == len(NAMES)
    assert set(page["tables"][0]) == {"name", "column_count", "row_count", "row_count_estimated", "dataset", "draft"}
    # SQLite counts exactly: one statement covers the page's tables, and no others are counted.
    assert len(counts) == 1 and all(f'"{name}"' in counts[0] for name in NAMES[:5])
    assert counts[0].count("count(") == 5
    assert [t["name"] for t in technical.table_page(offset=5, limit=5)["tables"]] == NAMES[5:10]
    assert len(technical.table_page(limit=10_000)["tables"]) <= technical.PAGE_LIMIT


def test_search_finds_names_first_then_columns(source):
    hub = technical.table_page(query=sf.HUB.lower())
    assert hub["tables"][0]["name"] == sf.HUB and "matched_columns" not in hub["tables"][0]
    table = next(t for t in PLAN["tables"] if t["columns"][-1][0].casefold() not in t["name"].casefold())
    column = table["columns"][-1][0]
    found = technical.table_page(query=column, limit=technical.PAGE_LIMIT)
    match = next(t for t in found["tables"] if t["name"] == table["name"])
    assert column in match["matched_columns"] and found["total"] == len(found["tables"])
    assert technical.table_page(query="no such name anywhere")["total"] == 0


def test_bindings_and_counts_cover_the_schema_not_the_page(source):
    model = model_over(sf.HUB, NAMES[-1])
    published = model_over(sf.HUB)  # the last table's dataset exists only in the change set
    page = technical.table_page(model, sf.DOMAIN, limit=1, published=published)
    assert (page["published_count"], page["draft_count"]) == (1, 1)
    last = technical.table_page(model, sf.DOMAIN, query=NAMES[-1], published=published)["tables"][0]
    assert last["dataset"] and last["draft"]
    hub = technical.table_detail(sf.HUB, model, sf.DOMAIN, published=published)
    assert hub["dataset"] and not hub["draft"]


def test_detail_has_one_tables_columns_and_keys(source):
    child = next(t for t in PLAN["tables"] if t["fks"])
    found = technical.table_detail(child["name"].lower())
    assert found["name"] == child["name"] and found["column_count"] == len(child["columns"])
    assert all("datatype" in c for c in found["columns"]) and found["foreign_keys"]
    with pytest.raises(ValueError, match="Unknown table"):
        technical.table_detail("NO_SUCH_TABLE")
