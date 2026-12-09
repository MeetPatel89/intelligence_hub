"""The generated scale schema is deterministic, has the variety it promises and models as a valid catalog."""
import sqlalchemy as sa

from ihub_semantic import scale_fixture as sf
from ihub_semantic.model import Model
from ihub_semantic.models import normalize
from ihub_semantic.validation import validate_structure


def test_layout_is_deterministic_and_counts_match_the_profile():
    plan = sf.layout(*sf.PROFILES["small"])
    assert plan == sf.layout(*sf.PROFILES["small"])
    assert len(plan["tables"]) + len(plan["views"]) == 1_200
    assert sum(len(t["columns"]) for t in plan["tables"]) == 15_000
    assert max(len(t["columns"]) for t in plan["tables"]) == 1_000
    assert sum(1 for t in plan["tables"] for _, ref, _ in t["fks"] if ref == sf.HUB) >= 250


def test_built_schema_reflects_with_its_variety():
    plan = sf.layout(*sf.PROFILES["tiny"])
    engine = sa.create_engine(f"sqlite:///{sf.cached_sqlite('tiny')}")
    with engine.connect() as conn:
        ins = sa.inspect(conn)
        tables, views = set(ins.get_table_names()), set(ins.get_view_names())
        columns = ins.get_multi_columns()
        pks = {t: v["constrained_columns"] for (_, t), v in ins.get_multi_pk_constraint().items()}
        fks = {t: v for (_, t), v in ins.get_multi_foreign_keys().items()}
        indexes = [ix for (_, _), v in ins.get_multi_indexes().items() for ix in v]
        rows = conn.exec_driver_sql(f"SELECT COUNT(*), COUNT(DISTINCT CODE) FROM {sf.PARENT}").one()
        orphans = conn.exec_driver_sql(f"SELECT COUNT(*) FROM {sf.CHILD} WHERE PARENT_ID > {sf.PARENT_ROWS}").scalar()
    assert tables == {t["name"] for t in plan["tables"]} and views == {v["name"] for v in plan["views"]}
    assert sum(len(c) for (_, t), c in columns.items() if t in tables) == sum(len(t["columns"]) for t in plan["tables"])
    assert any(len(pk) == 2 for pk in pks.values()) and any(not pk for pk in pks.values())
    assert any(fk["referred_table"] == t for t, keys in fks.items() for fk in keys)  # a table refers to itself
    assert any(len(fk["constrained_columns"]) == 2 for keys in fks.values() for fk in keys)
    assert any(ix["unique"] for ix in indexes) and any(ix["dialect_options"].get("sqlite_where") is not None
                                                       for ix in indexes)
    assert any(" " in t for t in tables) and any(len(t) == 120 for t in tables) and any(t != t.upper() for t in tables)
    assert rows == (sf.PARENT_ROWS, sf.PARENT_ROWS - sf.PARENT_ROWS // 100)
    assert orphans == sf.ORPHAN_CHILDREN == 400


def test_catalog_elements_are_valid_and_reach_the_hub():
    plan = sf.layout(*sf.PROFILES["tiny"])
    tables = [{"name": t["name"], "foreign_keys": [],
               "columns": [{"name": c, "type": kind, "nullable": c not in t["pk"], "pk": c in t["pk"]}
                           for c, kind in t["columns"]]} for t in plan["tables"]]
    keys = [{"name": "", "table": t["name"], "columns": local, "ref_table": ref, "ref_columns": remote,
             "unique": False} for t in plan["tables"] for local, ref, remote in t["fks"]]
    elements = sf.catalog_elements(tables, keys)
    model = Model({})
    for kind, body in elements:
        model.put(kind, body["name"], normalize(kind, body))
    assert len(model.datasets()) == len(tables)  # a tiny source is modelled whole
    hub = next(d["name"] for d in model.datasets() if d["source"] == sf.HUB)
    assert sum(1 for r in model.all("relationship") if r["to"] == hub) >= 40
    assert not [i for i in validate_structure(model, physical=False) if i["level"] == "error"]
