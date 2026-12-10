"""Discovery reads the schema in bounded, resumable batches into a saved snapshot (docs/scale.md, B-0)."""
import sqlite3
import threading

import pytest
import sqlalchemy as sa

from ihub_semantic import config, scale_fixture as sf, sources
from ihub_semantic.sources import AzureSqlSource, SourceNotReady, SourceTimeout, SQLiteSource
from ihub_semantic.studio.provenance import schema_signature


def oracle(path):
    """Discovery as it was before batching: one inspector over the whole schema. The snapshot must match it."""
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        ins = sa.inspect(conn)
        names = sorted(ins.get_table_names())
        columns = {t: v for (_, t), v in ins.get_multi_columns(filter_names=names).items()}
        pks = {t: v for (_, t), v in ins.get_multi_pk_constraint(filter_names=names).items()}
        references = {t: v for (_, t), v in ins.get_multi_foreign_keys(filter_names=names).items()}
    engine.dispose()
    out = []
    for name in names:
        pk = (pks.get(name) or {}).get("constrained_columns") or []
        out.append({"name": name,
                    "columns": [{"name": c["name"], "type": str(c["type"]), "nullable": c["nullable"],
                                 "pk": c["name"] in pk} for c in columns.get(name, [])],
                    "foreign_keys": [{"column": a, "ref_table": fk["referred_table"], "ref_column": b}
                                     for fk in references.get(name, [])
                                     for a, b in zip(fk["constrained_columns"], fk["referred_columns"])]})
    return out


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "source.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("".join(
            f"CREATE TABLE T{i:03d}(ID INTEGER PRIMARY KEY, NAME TEXT, REF INTEGER REFERENCES T000(ID));"
            for i in range(30)))
    return path


def make(path, cache):
    return SQLiteSource(path, "local", cache_dir=cache)


def reflected(monkeypatch, source):
    """Names each batch reflection was given, in order."""
    seen = []
    original = source._reflect

    def spy(conn, names, kind):
        seen.append(list(names))
        return original(conn, names, kind)
    monkeypatch.setattr(source, "_reflect", spy)
    return seen


def statements(source):
    seen = []
    sa.event.listen(source.reader, "before_cursor_execute", lambda *a: seen.append(a[2]))
    return seen


def test_batches_follow_the_setting_and_the_result_matches_the_oracle(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 7)
    source = make(db, tmp_path)
    seen = reflected(monkeypatch, source)
    assert source.discover() == oracle(db)
    assert sorted(len(b) for b in seen) == [2, 7, 7, 7, 7]
    status = source.discovery_status()
    assert (status["state"], status["tables"], status["done"], status["total"]) == ("ready", 30, 30, 30)


def test_generated_schema_matches_the_oracle_with_views_and_keys(tmp_path):
    path = sf.cached_sqlite("tiny")
    source = make(path, tmp_path)
    assert source.discover() == oracle(path)
    view = sf.layout(*sf.PROFILES["tiny"])["views"][0]["name"]
    meta = source.metadata({view, sf.HUB})
    assert [(m["name"], m["asset_type"]) for m in meta] == sorted([(sf.HUB, "table"), (view, "view")])
    assert schema_signature(meta) == schema_signature(make(path, None).metadata({view, sf.HUB}))


def test_unchanged_schema_costs_one_statement_and_changes_reflect_only_themselves(db, tmp_path, monkeypatch):
    source = make(db, tmp_path)
    source.discover()
    sent = statements(source)
    seen = reflected(monkeypatch, source)
    source.refresh()
    assert len(sent) == 1 and not seen
    assert source.snapshot() and len(sent) == 1  # nothing changed on disk: not even a fingerprint check
    with sqlite3.connect(db) as conn:
        conn.executescript("ALTER TABLE T005 ADD COLUMN EXTRA TEXT; DROP TABLE T006; CREATE TABLE NEW(ID INTEGER);")
    tables = {t["name"]: t for t in source.snapshot()}
    assert seen == [["NEW", "T005"]]
    assert "T006" not in tables and [c["name"] for c in tables["T005"]["columns"]][-1] == "EXTRA"
    assert source.discover() == oracle(db)


def test_a_restart_reads_the_saved_snapshot(db, tmp_path, monkeypatch):
    make(db, tmp_path).discover()
    restarted = make(db, tmp_path)
    seen = reflected(monkeypatch, restarted)
    assert restarted.snapshot() == oracle(db) and not seen


def test_a_failed_discovery_keeps_what_it_read_and_resumes(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 10)
    source = make(db, tmp_path)
    original, calls = source._reflect, []

    def flaky(conn, names, kind):
        calls.append(names)
        if len(calls) == 2:
            raise sa.exc.OperationalError("SELECT", (), Exception("connection reset"))
        return original(conn, names, kind)
    monkeypatch.setattr(source, "_reflect", flaky)
    with pytest.raises(sa.exc.OperationalError):
        source.refresh()
    assert source.discovery_status()["tables"] == 10 and source.discovery_status()["state"] == "partial"
    assert "connection" not in source.discovery_status()["error"]  # no connection detail in the status
    restarted = make(db, tmp_path)
    again = reflected(monkeypatch, restarted)
    assert restarted.discover() == oracle(db)
    assert sum(len(b) for b in again) == 20  # the first batch was saved


def test_timeouts_halve_the_batch_and_skip_what_still_times_out(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 8)
    source = make(db, tmp_path)
    original = source._reflect

    def slow(conn, names, kind):
        if len(names) > 2 or "T013" in names:
            raise sa.exc.OperationalError("SELECT", (), Exception("interrupted"))
        return original(conn, names, kind)
    monkeypatch.setattr(source, "_reflect", slow)
    state = source.refresh()
    assert state["state"] == "partial" and state["skipped"] == ["T013"]
    assert [t["name"] for t in source.snapshot(wait_s=0)] == [t["name"] for t in oracle(db) if t["name"] != "T013"]


def test_the_budget_stops_a_discovery_that_the_next_one_finishes(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 5)
    monkeypatch.setattr(config, "DISCOVERY_BUDGET_S", -1)
    source = make(db, tmp_path)
    assert source.refresh()["state"] == "partial"
    assert source.discovery_status()["tables"] == 5
    monkeypatch.setattr(config, "DISCOVERY_BUDGET_S", 600)
    assert source.refresh()["state"] == "ready" and source.discover() == oracle(db)


def test_requests_never_wait_for_the_first_discovery(db, tmp_path, monkeypatch):
    source = make(db, tmp_path)
    release = threading.Event()
    original = source._reflect

    def held(conn, names, kind):
        release.wait(5)
        return original(conn, names, kind)
    monkeypatch.setattr(source, "_reflect", held)
    with pytest.raises(SourceNotReady) as raised:
        source.snapshot(wait_s=0)
    assert raised.value.progress["state"] == "reading" and "being read" in str(raised.value)
    release.set()
    source._discovery().job.join(5)
    assert source.snapshot(wait_s=0) == oracle(db)


def test_a_failed_sqlite_read_is_reported_and_retried_at_once(db, tmp_path, monkeypatch):
    # A local file is cheap to read again, and a test or a loader may be rewriting it.
    source = make(db, tmp_path)
    monkeypatch.setattr(source, "_reflect", lambda *a: (_ for _ in ()).throw(ValueError("no grant")))
    with pytest.raises(ValueError, match="no grant"):
        source.snapshot()
    assert source.discovery_status()["state"] == "error" and source.discovery_status()["error"] == "no grant"
    monkeypatch.setattr(source, "_reflect", SQLiteSource._reflect.__get__(source))
    assert source.snapshot() == oracle(db)


def test_an_unreachable_remote_source_is_tried_again_after_a_minute(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])
    attempts = []

    def unreachable(conn, names=None):
        attempts.append(1)
        raise sa.exc.OperationalError("SELECT", (), Exception("Login timeout expired"))
    source = fake_azure(tmp_path, monkeypatch, unreachable)
    for _ in range(3):
        with pytest.raises(sa.exc.OperationalError):
            source.snapshot()
    assert len(attempts) == 1
    assert source.discovery_status()["error"] == "Could not read the source schema (Exception)."
    monkeypatch.setattr(source, "_fingerprints", lambda conn, names=None: {"t": ("T", "table", "v1")})
    clock[0] += 61
    assert [t["name"] for t in source.snapshot()] == ["T"]


def test_lookup_returns_the_named_tables_as_copies(db, tmp_path):
    source = make(db, tmp_path)
    found = source.lookup({"t001", "T002", "MISSING"})
    assert sorted(found) == ["t001", "t002"] and found["t001"]["name"] == "T001"
    found["t001"]["columns"].clear()
    assert source.table("T001")["columns"] and source.table("missing") is None


def test_azure_looks_up_a_table_created_since_the_last_check(tmp_path, monkeypatch):
    schema = {"customers": ("CUSTOMERS", "table", "v1")}
    source = fake_azure(tmp_path, monkeypatch, lambda conn, names=None: {
        k: v for k, v in schema.items() if names is None or k in {n.casefold() for n in names}})
    source.refresh()
    schema["orders"] = ("ORDERS", "table", "v1")
    assert source.table("orders")["name"] == "ORDERS"  # within the minute between checks
    assert [t["name"] for t in source.snapshot()] == ["CUSTOMERS", "ORDERS"]


def test_a_listing_timeout_says_so(db, tmp_path, monkeypatch):
    source = make(db, tmp_path)
    monkeypatch.setattr(source, "_fingerprints", lambda conn, names=None: (_ for _ in ()).throw(
        sa.exc.OperationalError("SELECT", (), Exception("interrupted"))))
    with pytest.raises(SourceTimeout, match="Listing the source schema took longer"):
        source.refresh()


def reflect_ids(conn, names, kind):
    return {n: ({"name": n, "columns": [{"name": "ID", "type": "INTEGER", "nullable": False, "pk": True}],
                 "foreign_keys": []}, {"constraints": [], "unique": [["id"]]}) for n in names}


def fake_azure(tmp_path, monkeypatch, fingerprints, reflect=reflect_ids):
    """An Azure SQL source whose catalog answers come from `fingerprints` and `reflect`."""
    source = AzureSqlSource("blank", "dbo", cache_dir=tmp_path)
    source.__dict__["reader"] = sa.create_engine("sqlite://")
    monkeypatch.setattr(source, "prepare_read", lambda conn, timeout_s: None)
    monkeypatch.setattr(source, "_source_id", lambda conn: "test")
    monkeypatch.setattr(source, "_fingerprints", fingerprints)
    monkeypatch.setattr(source, "_reflect", reflect)
    return source


def test_azure_serves_the_saved_schema_while_it_checks_at_most_once_a_minute(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])
    schema = {"customers": ("CUSTOMERS", "table", "v1")}
    checks, release = [], threading.Event()

    def fingerprints(conn, names=None):
        checks.append(names)
        return {k: v for k, v in schema.items() if names is None or k in names}

    def reflect(conn, names, kind):
        if "ORDERS" in names:
            release.wait(5)
        return reflect_ids(conn, names, kind)
    source = fake_azure(tmp_path, monkeypatch, fingerprints, reflect)
    source.refresh()
    assert [t["name"] for t in source.snapshot()] == ["CUSTOMERS"] and len(checks) == 1
    clock[0] += 59
    source.snapshot()
    assert len(checks) == 1
    schema["orders"] = ("ORDERS", "table", "v1")
    clock[0] += 2
    stale = source.snapshot()  # the saved schema is served while the source is checked and the change read
    assert [t["name"] for t in stale] == ["CUSTOMERS"]
    release.set()
    source._discovery().job.join(5)
    assert len(checks) == 2
    assert [t["name"] for t in source.snapshot()] == ["CUSTOMERS", "ORDERS"]


def test_sources_sharing_a_cache_directory_keep_their_own_snapshot(db, tmp_path):
    other = tmp_path / "other.db"
    with sqlite3.connect(other) as conn:
        conn.execute("CREATE TABLE ONLY_HERE(ID INTEGER PRIMARY KEY)")
    cache = tmp_path / "cache"
    make(db, cache).discover()
    make(other, cache).discover()
    assert [t["name"] for t in make(other, cache).snapshot()] == ["ONLY_HERE"]
    assert len(make(db, cache).snapshot()) == 30


def test_each_batch_reads_the_catalog_once(db, tmp_path, monkeypatch):
    # SQLAlchemy would scan sqlite_master two or three times per table, which is quadratic in the schema.
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 10)
    source = make(db, tmp_path)
    sent = statements(source)
    source.refresh()
    # The fingerprints, then per batch its DDL and SQLAlchemy's list of names: never one per table.
    assert sum("sqlite_master" in s for s in sent) == 1 + 2 * 3


def test_settings_are_bounded_numbers(monkeypatch):
    monkeypatch.setenv("CATALOG_DISCOVERY_BATCH", "")
    assert config._setting("CATALOG_DISCOVERY_BATCH", 50, 1, 400, int) == 50
    monkeypatch.setenv("CATALOG_DISCOVERY_BATCH", "900")
    with pytest.raises(ValueError, match="between 1 and 400"):
        config._setting("CATALOG_DISCOVERY_BATCH", 50, 1, 400, int)
    monkeypatch.setenv("CATALOG_DISCOVERY_BATCH", "many")
    with pytest.raises(ValueError, match="must be a number"):
        config._setting("CATALOG_DISCOVERY_BATCH", 50, 1, 400, int)


def test_several_connections_read_the_same_schema_and_stop_at_the_budget(db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DISCOVERY_BATCH", 4)
    monkeypatch.setattr(config, "DISCOVERY_WORKERS", 3)
    assert make(db, tmp_path / "all").discover() == oracle(db)
    monkeypatch.setattr(config, "DISCOVERY_BUDGET_S", -1)
    stopped = make(db, tmp_path / "budget")
    assert stopped.refresh()["state"] == "partial"
    assert stopped.discovery_status()["tables"] == 12  # the batches already running finish; no more start


def test_views_are_looked_up_only_when_asked(tmp_path):
    source = make(sf.cached_sqlite("tiny"), tmp_path)
    view = sf.layout(*sf.PROFILES["tiny"])["views"][0]["name"]
    assert source.lookup({view}) == {} and source.table(view) is None
    assert source.lookup({view}, views=True)[view.casefold()]["name"] == view


def test_validation_reads_only_the_tables_and_views_the_model_reads(db, tmp_path, monkeypatch):
    from ihub_semantic import db as source_db, validation
    from ihub_semantic.extract import discovered_dataset
    from ihub_semantic.model import Model
    from ihub_semantic.models import normalize

    with sqlite3.connect(db) as conn:
        conn.execute("CREATE VIEW NAMES_V AS SELECT ID, NAME FROM T001")
    source = make(db, tmp_path)
    monkeypatch.setattr(source_db, "active_source", lambda: source)
    asked, lookup = [], source.lookup
    monkeypatch.setattr(source, "lookup", lambda names, **kw: asked.append(set(names)) or lookup(names, **kw))
    found = source.lookup({"T001", "NAMES_V"}, views=True)
    datasets = [discovered_dataset(found["t001"], "sales"), discovered_dataset(found["names_v"], "sales"),
                {**discovered_dataset(found["t001"], "sales"), "name": "gone", "source": "GONE"}]
    model = Model({"dataset": {d["name"]: normalize("dataset", d) for d in datasets},
                   "domain": {"sales": normalize("domain", {"name": "sales", "label": "Sales"})}})
    asked.clear()
    missing = [i["message"] for i in validation.validate_structure(model) if "does not exist" in i["message"]]
    assert missing == ["Source table GONE does not exist"]
    assert asked == [{"T001", "NAMES_V", "GONE"}]  # one lookup of the model's sources, not the schema


def test_scale_counts_the_schema_in_one_statement(tmp_path):
    source = make(sf.cached_sqlite("tiny"), tmp_path)
    plan = sf.layout(*sf.PROFILES["tiny"])
    sent = statements(source)
    found = source.scale()
    assert len(sent) == 1
    assert (found["tables"], found["views"]) == (len(plan["tables"]), len(plan["views"]))
    assert found["widest_table_columns"] == max(len(t["columns"]) for t in plan["tables"])
    assert found["columns"] >= sum(len(t["columns"]) for t in plan["tables"])  # views' columns too


def test_a_timed_discovery_leaves_the_saved_snapshot_alone(db, tmp_path):
    source = make(db, tmp_path)
    timed = source.time_discovery()
    assert (timed["state"], timed["tables"], timed["workers"]) == ("ready", 30, 1)
    assert timed["slowest_batch_s"] >= 0 and timed["seconds"] is not None
    assert source.discovery_status()["state"] == "empty" and not (tmp_path / "source_schema.db").exists()


def test_the_snapshot_is_read_as_a_sequence_that_parses_a_table_when_asked(db, tmp_path):
    """D-12: the schema is in memory once, as saved. Readers get their own parse and nothing parsed is kept."""
    source = make(db, tmp_path)
    tables = source.snapshot()
    expected = oracle(db)
    assert len(tables) == 30 and tables == expected and expected == tables and tables != expected[:-1]
    assert tables[3] == expected[3] and tables[-1]["name"] == "T029" and tables[2:4] == expected[2:4]
    assert tables.names == [t["name"] for t in expected] and [t["name"] for t in tables] == tables.names
    assert tables[3] is not tables[3]  # each read is the reader's own
    tables[3]["columns"].clear()
    assert source.snapshot()[3] == expected[3] and source.table("T003") == expected[3]
    assert source.snapshot() is tables  # the same sequence until the saved objects change
    saved = source.saved()
    assert saved.counts()["columns"] == 90 and len(source.foreign_keys({"T007"})) == 1
    assert len(source.foreign_keys({"T000"})) == 30 and len(source.foreign_keys()) == 30
    assert not any(isinstance(value, (dict, list)) for entry in saved.all() for value in vars(entry).values())
    # The tag names the revision: it stays through a refresh that finds nothing and moves with a change.
    tag = tables.tag
    source.refresh()
    assert source.snapshot().tag == tag
    with sqlite3.connect(db) as conn:
        conn.executescript("ALTER TABLE T005 ADD COLUMN EXTRA TEXT;")
    changed = source.snapshot()
    assert changed.tag != tag and changed is not tables and len(changed[5]["columns"]) == 4
    assert len(tables[5]["columns"]) == 3  # a sequence stays the revision it was read at, as its tag says
    assert saved.counts()["columns"] == 91
    assert source.discover() == oracle(db) and type(source.discover()) is list
