"""The technical catalog and the assistant list source tables a page at a time, searched on the server
(docs/scale.md, B-5 and B-7)."""
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from ihub_semantic import assistant, db, scale_fixture as sf, sources, technical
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


def assistant_ctx(model=None):
    ctx = assistant.Ctx(None, {"name": "j.doe", "role": "developer"})
    ctx.model, ctx.domain = (lambda: model), sf.DOMAIN
    return ctx


def test_the_assistant_lists_one_page_and_counts_rows_for_it_only(source):
    ctx, seen = assistant_ctx(model_over(sf.HUB)), counted(source)
    first = assistant.run_tool("list_source_tables", {}, ctx)
    shown = [t["name"] for t in first["tables"]]
    assert first["total"] == len(NAMES) > len(shown) and shown == NAMES[:len(shown)]
    assert len(shown) <= assistant.TABLES_PER_CALL and first["next_offset"] == len(shown)
    # Rows are counted for the page's tables only, in as few statements as the source groups them.
    assert len(seen) == -(-len(shown) // sources.COUNTS_PER_STATEMENT)
    assert set(first["tables"][0]) >= {"name", "column_count", "row_count", "dataset"}
    rest = assistant.run_tool("list_source_tables", {"offset": first["next_offset"]}, ctx)
    assert [t["name"] for t in rest["tables"]] == NAMES[len(shown):] and rest["next_offset"] is None


def test_the_assistant_finds_a_table_by_part_of_its_name_or_a_column(source):
    ctx = assistant_ctx(model_over(sf.HUB))
    hub = assistant.run_tool("list_source_tables", {"query": sf.HUB.lower()}, ctx)["tables"][0]
    assert hub["name"] == sf.HUB and hub["dataset"]
    table = next(t for t in PLAN["tables"] if t["columns"][-1][0].casefold() not in t["name"].casefold())
    column = table["columns"][-1][0]
    found = assistant.run_tool("list_source_tables", {"query": column}, ctx)
    assert any(t["name"] == table["name"] and column in t["matched_columns"] for t in found["tables"])
    assert "error" in assistant.run_tool("list_source_tables", {"query": 3}, ctx)
    assert "error" in assistant.run_tool("list_source_tables", {"offset": -1}, ctx)


def test_the_assistant_page_stays_under_the_tool_result_budget(source):
    ctx = assistant_ctx()
    ctx.limits = SimpleNamespace(tool_result_bytes=400)
    page = assistant.run_tool("list_source_tables", {}, ctx)
    assert 0 < len(page["tables"]) < assistant.TABLES_PER_CALL and page["next_offset"] == len(page["tables"])
    after = assistant.run_tool("list_source_tables", {"offset": page["next_offset"]}, ctx)
    assert after["tables"][0]["name"] == NAMES[page["next_offset"]]


def test_the_assistant_describes_one_table_with_its_columns_paged(source):
    widest = max(PLAN["tables"], key=lambda t: len(t["columns"]))
    ctx = assistant_ctx()
    ctx.limits = SimpleNamespace(tool_result_bytes=2_000)
    found = assistant.run_tool("describe_table", {"table": widest["name"].lower()}, ctx)
    assert found["name"] == widest["name"] and found["column_count"] == found["total"] == len(widest["columns"])
    assert 0 < len(found["columns"]) < found["total"] and found["next_offset"] == len(found["columns"])
    assert "foreign_keys" in found
    assert assistant.run_tool("describe_table", {"table": "NO_SUCH_TABLE"}, ctx) == {
        "error": "Unknown source table. Use list_source_tables to find its name."}
