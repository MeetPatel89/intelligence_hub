"""What the app's own stores rely on holds on SQLite, PostgreSQL and SQL Server alike.

SQLite always runs. Set CATALOG_TEST_STORE_POSTGRES_DSN (a postgresql:// URI) and CATALOG_TEST_STORE_MSSQL_DSN
(an ODBC connection string) to run the same tests on a server: each test makes a schema of its own in that
database and drops it. Use a database kept for tests, never a deployment's.
"""
import os
import secrets
import threading
import time
import zlib

import pytest
import sqlalchemy as sa

from ihub_semantic import storage
from ihub_semantic.storage import Database, LockTimeout, StoreSettings, TooLong, tables as T
from ihub_semantic.storage.engine import server_engine
from ihub_semantic.storage.settings import _postgres_url

SERVERS = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}


@pytest.fixture(params=["sqlite", "postgresql", "azure-sql"])
def db(request, tmp_path):
    kind = request.param
    if kind == "sqlite":
        # A file in WAL mode, as the runs, conversations and snapshot stores are: a reader does not hold up a
        # writer. The catalog file keeps a rollback journal, where a writer waits for an open snapshot to end.
        yield storage.sqlite_database(tmp_path / "store.db", "runs")
        return
    dsn = os.environ.get(SERVERS[kind])
    if not dsn:
        pytest.skip(f"Set {SERVERS[kind]} to a test database to run the store checks on {kind}")
    schema = "ihub_t_" + secrets.token_hex(5)
    engine = server_engine(StoreSettings(kind, dsn, schema))
    database = Database(engine, schema=schema, name="catalog", lock_timeout_s=1.0)
    try:
        yield database
    finally:
        database.drop_schema()
        engine.dispose()


def catalog(db):
    db.create(T.CATALOG)
    db.create_counters(T.COUNTERS, T.meta)
    with db.connect() as c:
        for counter in T.COUNTERS:
            c.insert_new(T.meta, {"key": counter, "value": "0"})
    return db


def counter(db, name):
    with db.connect() as c:
        return int(c.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == name)))


def element(eid, body="{}", kind="dataset"):
    return {"kind": kind, "id": eid, "body": body, "revision": 1, "version": 1, "updated_at": "2026-01-01T00:00:00Z",
            "updated_by": "j.doe"}


def change_set(cs_id, status="open"):
    return {"id": cs_id, "title": f"Change {cs_id}", "description": "", "status": status, "created_by": "j.doe",
            "created_at": "2026-01-01T00:00:00Z", "base_version": 0, "published_version": None, "waiver": None,
            "reviews": "[]"}


def test_one_server_at_a_time_makes_a_store_that_does_not_exist(db):
    """Making a store takes many transactions, so the one-writer lock of a transaction does not cover it."""
    if db.dialect == "sqlite":
        # One process owns the files: nothing is held, so a block inside another does not wait.
        with db.first_start(wait_s=0.5):
            with db.first_start(wait_s=0.5):
                db.create(T.RUNS)
        return
    seen, failed = [], []

    def start(server):
        try:
            with db.first_start(wait_s=20):
                seen.append((server, "in"))
                # Other connections do the work, each in a transaction of its own, while the lock is held.
                db.create(T.RUNS)
                time.sleep(0.3)
                seen.append((server, "out"))
        except Exception as exc:  # pragma: no cover - shown by the assertion below
            failed.append(exc)

    servers = [threading.Thread(target=start, args=(name,)) for name in ("first", "second")]
    for server in servers:
        server.start()
    for server in servers:
        server.join(timeout=60)
    assert not failed and len(seen) == 4
    # Never one inside the other.
    assert [state for _, state in seen] == ["in", "out", "in", "out"] and seen[0][0] == seen[1][0]
    with db.first_start():
        began = time.monotonic()
        with pytest.raises(LockTimeout, match="Another server has been making the catalog store"):
            with db.first_start(wait_s=0.5):
                pass
        assert 0.3 < time.monotonic() - began < 10
    with db.first_start(wait_s=0.5):
        pass  # given back when the block ended
    # The longer wait was this lock's alone: a request's write still gives up after the store's own limit.
    with db.connect(write=True):
        began = time.monotonic()
        with pytest.raises(LockTimeout):
            with db.connect(write=True):
                pass
        assert time.monotonic() - began < 10


def test_every_store_is_created_once_and_keeps_its_layout_version(db):
    for metadata in (T.CATALOG, T.RUNS, T.CONVERSATIONS, T.SNAPSHOT):
        db.create(metadata)
        db.create(metadata)  # what exists is left as it is
    assert db.layout("runs") == 0
    db.set_layout("runs", 3)
    assert db.layout("runs") == 3
    # A store that makes itself on first use, and a cache that is made again at another layout version.
    db.ready(T.SNAPSHOT, "runs", 3, replace=[T.objects, T.state])
    with db.connect() as c:
        c.upsert(T.objects, {"source": "s", "key": "k", "name": "T", "kind": "table", "fingerprint": "f",
                             "body": "{}", "extra": "{}"})
    db._ready.clear()
    db.ready(T.SNAPSHOT, "runs", 3, replace=[T.objects, T.state])
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.objects)) == 1
    db._ready.clear()
    db.ready(T.SNAPSHOT, "runs", 4, replace=[T.objects, T.state])
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.objects)) == 0
    assert db.layout("runs") == 4


def test_a_store_of_an_earlier_version_gets_the_tables_it_lacks_and_keeps_what_it_holds(db):
    def start():
        """What a server does with the stores it finds."""
        db._ready.clear()
        db.create(T.CATALOG)
        db.ready(T.CONVERSATIONS, "conversations", 1)

    start()
    with db.connect() as c:
        c.upsert(T.elements, element("licenses"))
    added = (T.asset_repositories, T.asset_snapshots, T.assets, T.investigations)
    db.drop(added)
    assert not any(db.has(table) for table in added)
    start()
    with db.connect() as c:
        assert [c.scalar(sa.select(sa.func.count()).select_from(table)) for table in (T.elements, *added)] == [1, 0, 0, 0, 0]


def test_keys_compare_by_code_point_so_case_matters_and_a_prefix_is_one_range(db):
    catalog(db)
    ids = ["ds", "ds/a", "ds/b", "ds0", "dsa", "ds-x", "DS/a", "Ds", "ds/é", "ds.z"]
    with db.connect() as c:
        c.execute(T.elements.insert(), [element(eid) for eid in ids])
    with db.connect() as c:
        assert c.column(sa.select(T.elements.c.id).order_by(T.elements.c.id)) == sorted(ids)
        under = (T.elements.c.id == "ds") | ((T.elements.c.id >= "ds/") & (T.elements.c.id < "ds0"))
        assert c.column(sa.select(T.elements.c.id).where(under).order_by(T.elements.c.id)) == ["ds", "ds/a", "ds/b", "ds/é"]
        assert c.column(sa.select(T.elements.c.id).where(T.elements.c.id == "DS")) == []
        # A prefix is asked for as a range, never with LIKE: SQLite's LIKE ignores the case of ASCII letters.
        if db.dialect != "sqlite":
            like = T.elements.c.id.like("ds/%", escape="\\")
            assert sorted(c.column(sa.select(T.elements.c.id).where(like))) == ["ds/a", "ds/b", "ds/é"]


def test_a_key_too_long_to_index_is_refused_with_its_reason(db):
    db.create(T.CATALOG)
    long = "k" * (T.KEY_CHARS + 1)
    with db.connect(write=True) as c:
        c.upsert(T.meta, {"key": "k" * T.KEY_CHARS, "value": "fits"})
    if db.dialect != "mssql":
        with db.connect(write=True) as c:
            c.upsert(T.meta, {"key": long, "value": "kept"})
        return
    for write in (lambda c: c.upsert(T.meta, {"key": long, "value": "refused"}),
                  lambda c: c.execute(T.meta.insert().values(key=long, value="refused"))):
        with pytest.raises(TooLong, match="400 characters"), db.connect(write=True) as c:
            write(c)
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.meta).where(T.meta.c.key == long)) == 0


def test_text_bytes_and_reserved_names_are_stored_as_written(db):
    catalog(db)
    db.create(T.RUNS)
    text = "Résumé – 許可 🎯 'quoted' \"double\" back\\slash\nline"
    blob = zlib.compress(("{" + "x" * 5000 + "}").encode())
    with db.connect() as c:
        c.execute(T.elements.insert(), element("unicode", text))
        c.execute(T.certifications.insert(), {"kind": "dataset", "element_id": "d", "aspect": "semantic", "revision": 1,
                                              "by": "r.kim", "at": "2026-01-01T00:00:00Z", "deps": "[]"})
        c.execute(T.agent_runs.insert(), {"id": "r1", "agent": "answering", "status": "ok",
                                          "started_at": "2026-01-01T00:00:00.000Z", "content_state": "captured",
                                          "meta": blob})
    with db.connect() as c:
        assert c.scalar(sa.select(T.elements.c.body).where(T.elements.c.id == "unicode")) == text
        row = c.one(sa.select(T.certifications))
        assert (row["by"], row["at"]) == ("r.kim", "2026-01-01T00:00:00Z") and dict(row)["aspect"] == "semantic"
        run = c.one(sa.select(T.agent_runs).where(T.agent_runs.c.id == "r1"))
        assert bytes(run["meta"]) == blob and run["model_calls"] == 0 and run["duration_ms"] is None


def test_an_error_does_not_repeat_what_was_being_written(db):
    catalog(db)
    written = T.elements.insert().values(element("a", body="s3cret"))
    with pytest.raises(sa.exc.IntegrityError) as refused, db.connect() as c:
        c.execute(written)
        c.execute(written)
    assert "INSERT" in str(refused.value) and "s3cret" not in str(refused.value)


def test_a_row_that_may_exist_is_written_in_place(db):
    catalog(db)
    with db.connect() as c:
        c.execute(T.change_sets.insert(), [change_set("a"), change_set("b"), change_set("c")])
        before = dict(c.execute(sa.select(T.change_sets.c.id, T.change_sets.c.rowid)).fetchall())
    with db.connect() as c:
        c.upsert(T.change_sets, {**change_set("b", "published"), "title": "Changed"})
        c.upsert(T.change_sets, change_set("d"))
        assert c.insert_new(T.change_sets, change_set("e")) is True
        assert c.insert_new(T.change_sets, {**change_set("e"), "title": "ignored"}) is False
    with db.connect() as c:
        rows = {r["id"]: r for r in c.all(sa.select(T.change_sets))}
        assert rows["b"]["status"] == "published" and rows["b"]["title"] == "Changed" and rows["e"]["title"] == "Change e"
        assert rows["b"]["rowid"] == before["b"]  # replaced where it was: it keeps its place in a list
        newest = c.column(sa.select(T.change_sets.c.id).order_by(T.change_sets.c.rowid.desc()).limit(2))
        assert newest == ["e", "d"]
        assert c.column(sa.select(T.change_sets.c.id).where(T.change_sets.c.status == "open")
                        .order_by(T.change_sets.c.rowid.desc()).limit(2).offset(1)) == ["d", "c"]
    # Many rows at once, in statements of a bounded size.
    many = [element(f"e{i:04d}", body=str(i)) for i in range(700)]
    with db.connect() as c:
        c.upsert(T.elements, many)
        c.upsert(T.elements, [{**row, "body": "again"} for row in many[:350]])
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.elements)) == 700
        assert c.scalar(sa.select(sa.func.count()).select_from(T.elements).where(T.elements.c.body == "again")) == 350


def test_writers_at_once_neither_undo_nor_outwait_one_another(db):
    """Several requests record their runs at the same moment: every row lands, on every database."""
    db.create(T.RUNS)
    failed, first = [], []

    def run(run_id):
        return {"id": run_id, "agent": "studio", "status": "running", "started_at": "2026-01-01T00:00:00Z",
                "title": run_id, "content_state": "kept"}

    def record(worker):
        try:
            for n in range(15):
                run_id = f"RUN-{worker}-{n}"
                with db.connect() as c:
                    c.upsert(T.agent_runs, run(run_id))
                with db.connect() as c:
                    c.execute(T.agent_runs.update().where(T.agent_runs.c.id == run_id).values(status="ok"))
                    c.upsert(T.run_content, {"run_id": run_id, "body": b"kept"})
                with db.connect() as c:  # and one row that every writer wants to be the first to add
                    first.append(c.insert_new(T.agent_runs, run(f"RUN-shared-{n}")))
                with db.connect() as c:
                    c.upsert(T.agent_runs, {**run(f"RUN-shared-{n}"), "title": f"by {worker}"})
        except Exception as exc:
            failed.append(type(exc).__name__)

    workers = [threading.Thread(target=record, args=(worker,)) for worker in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert not failed
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.agent_runs).where(T.agent_runs.c.status == "ok")) == 60
        assert c.scalar(sa.select(sa.func.count()).select_from(T.run_content)) == 60
        assert c.scalar(sa.select(sa.func.count()).select_from(T.agent_runs)) == 75
    assert first.count(True) == 15 and len(first) == 60


def test_counters_rise_by_one_for_every_row_written_and_not_for_work_rolled_back(db):
    catalog(db)
    with db.connect() as c:
        c.execute(T.elements.insert(), [element("a"), element("b"), element("c")])
    assert counter(db, "elements_revision") == 3
    with db.connect() as c:
        c.execute(T.elements.update().where(T.elements.c.id.in_(["a", "b"])).values(body="changed"))
    assert counter(db, "elements_revision") == 5
    with db.connect() as c:
        c.upsert(T.elements, element("c", "replaced"))
        c.upsert(T.elements, element("d"))
    assert counter(db, "elements_revision") == 7
    with db.connect() as c:
        c.execute(T.elements.delete().where(T.elements.c.id.in_(["a", "b", "c"])))
        c.execute(T.elements.delete().where(T.elements.c.id == "nothing"))
        c.execute(T.versions.insert(), {"version": 1, "change_set_id": "cs", "title": "First",
                                        "published_at": "2026-01-01T00:00:00Z", "published_by": "r.kim"})
    assert counter(db, "elements_revision") == 11 and counter(db, "proposals_revision") == 0
    with pytest.raises(RuntimeError):
        with db.connect(write=True) as c:
            c.execute(T.elements.insert(), element("lost"))
            raise RuntimeError("the request failed")
    assert counter(db, "elements_revision") == 11
    with db.connect() as c:
        assert c.column(sa.select(T.elements.c.id)) == ["d"]


def test_a_connection_is_told_its_wait_once_and_a_read_sends_only_its_own_statements(db):
    """On a server every statement is a round trip. The lock wait is the session's, so it is sent when a
    pooled connection first serves a store and when a store with another wait used it since, not before every
    transaction; and it still holds after a transaction that rolled back."""
    catalog(db)
    sent = []
    sa.event.listen(db.engine, "before_cursor_execute", lambda conn, cursor, text, *rest: sent.append(text))

    def read(database=db):
        del sent[:]
        with database.connect() as c:
            c.column(sa.select(T.elements.c.id))
        return len(sent)

    def wait(database=db):
        with database.connect() as c:
            if db.dialect == "postgresql":
                return c.sa.execute(sa.text("SHOW lock_timeout")).scalar()
            return str(c.sa.execute(sa.text("SELECT @@LOCK_TIMEOUT")).scalar())
    read()
    assert read() == 1 and read() == 1
    if db.dialect == "sqlite":
        return
    told = {"postgresql": ("1s", "2s"), "mssql": ("1000", "2000")}[db.dialect]
    assert wait() == told[0]
    with pytest.raises(RuntimeError):
        with db.connect() as c:
            c.execute(T.elements.insert(), element("undone"))
            raise RuntimeError("rolled back")
    assert wait() == told[0] and read() == 1
    other = Database(db.engine, schema=db.schema, name="runs", lock_timeout_s=2.0)
    assert read(other) == 2 and wait(other) == told[1] and read(other) == 1
    assert read() == 2 and wait() == told[0] and read() == 1


def test_connections_the_server_closed_while_nobody_used_them_fail_no_request(db):
    """A server, or the network before it, closes a connection that sits unused: Azure SQL after 30 minutes. Every
    request after that gets one that works, however many of the closed ones were waiting to be used again."""
    if db.dialect == "sqlite":
        return  # a file has no server to close anything
    catalog(db)
    session, end = {"postgresql": ("SELECT pg_backend_pid()", "SELECT pg_terminate_backend({})"),
                    "mssql": ("SELECT @@SPID", "KILL {}")}[db.dialect]
    unused = [db.engine.connect() for _ in range(3)]
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        sessions = [other.exec_driver_sql(session).scalar() for other in unused]
        for other in unused:
            other.close()
        for number in sessions:
            c.exec_driver_sql(end.format(number))
        time.sleep(1)  # a session ends a moment after it is told to
    for _ in range(5):
        with db.connect() as c:
            assert c.column(sa.select(T.elements.c.id)) == []


def test_one_writer_at_a_time_and_a_wait_is_bounded(db):
    catalog(db)
    holding, release, outcome = threading.Event(), threading.Event(), {}

    def first():
        with db.connect(write=True) as c:
            c.execute(T.elements.insert(), element("first"))
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=first)
    thread.start()
    assert holding.wait(10)
    began = time.monotonic()
    with pytest.raises(LockTimeout):
        with db.connect(write=True) as c:
            c.execute(T.elements.insert(), element("second"))
    outcome["waited"] = time.monotonic() - began
    release.set()
    thread.join(10)
    assert outcome["waited"] < 8  # the store's own bound, not the driver's default
    with db.connect(write=True) as c:  # the lock went with the first writer's transaction
        c.execute(T.elements.insert(), element("third"))
    with db.connect() as c:
        assert sorted(c.column(sa.select(T.elements.c.id))) == ["first", "third"]


def test_a_snapshot_reads_one_committed_state(db):
    catalog(db)
    with db.connect() as c:
        c.execute(T.elements.insert(), [element("a"), element("b")])
    count = sa.select(sa.func.count()).select_from(T.elements)
    with db.connect(snapshot=True) as reader:
        assert reader.scalar(count) == 2
        with db.connect() as writer:
            writer.execute(T.elements.insert(), element("c"))
        assert reader.scalar(count) == 2  # what it read first is what it keeps reading
        assert reader.scalar(sa.select(T.meta.c.value).where(T.meta.c.key == "elements_revision")) == "2"
    with db.connect() as c:
        assert c.scalar(count) == 3


def test_a_json_document_kept_as_text_is_read_by_key(db):
    catalog(db)
    rows = [("c1", '{"run_id": "run-1", "steps": [1, 2]}'), ("c2", '{"other": true}'), ("c3", "not json"), ("c4", None),
            ("c5", '{"run_id": "run-2"}')]
    with db.connect() as c:
        c.execute(T.corrections.insert(), [{"id": cid, "reported_by": "j.doe", "question": "q", "trace": trace,
                                            "status": "open", "created_at": "2026-01-01T00:00:00Z"} for cid, trace in rows])
    with db.connect() as c:
        run = db.json_text(T.corrections.c.trace, "run_id")
        assert c.column(sa.select(T.corrections.c.id).where(run == "run-1")) == ["c1"]
        assert dict(c.execute(sa.select(T.corrections.c.id, run)).fetchall()) == {
            "c1": "run-1", "c2": None, "c3": None, "c4": None, "c5": "run-2"}


def test_text_is_found_whatever_its_case_and_a_pattern_character_is_matched_as_written(db):
    catalog(db)
    asked = {"c1": "Licenses ended in Ohio", "c2": "100% of them", "c3": "by license_id", "c4": "the [draft] ones",
             "c5": "a back\\slash"}
    with db.connect() as c:
        c.execute(T.corrections.insert(), [{"id": cid, "reported_by": "j.doe", "question": question, "trace": None,
                                            "status": "open", "created_at": "2026-01-01T00:00:00Z"}
                                           for cid, question in asked.items()])

        def found(text):
            return c.column(sa.select(T.corrections.c.id).where(db.holding(T.corrections.c.question, text))
                            .order_by(T.corrections.c.id))
        assert found("OHIO") == ["c1"] and found("licenses") == ["c1"] and found("e") == ["c1", "c2", "c3", "c4"]
        # What LIKE reads as a pattern, and on SQL Server a bracket too, finds only itself.
        assert found("100%") == ["c2"] and found("1%them") == []
        assert found("license_id") == ["c3"] and found("licens_s") == []
        assert found("[draft]") == ["c4"] and found("[a-z]") == []
        assert found("back\\slash") == ["c5"]


def test_numbered_rows_are_numbered_by_the_database(db):
    catalog(db)
    db.create(T.CONVERSATIONS)
    with db.connect() as c:
        first = c.execute(T.conversations.insert().values(author="j.doe", agent="answering", id="s1",
                                                           started_at="t", updated_at="t")).inserted_primary_key[0]
        second = c.execute(T.conversations.insert().values(author="j.doe", agent="answering", id="s2",
                                                            started_at="t", updated_at="t")).inserted_primary_key[0]
        assert second > first > 0
        with pytest.raises(sa.exc.IntegrityError):
            with c.sa.begin_nested():
                c.execute(T.conversations.insert().values(author="j.doe", agent="answering", id="s2",
                                                          started_at="t", updated_at="t"))
        seq = [c.execute(T.studio_events.insert().values(session_id="S", revision=1, event="e", actor="a", at="t",
                                                         data="{}")).inserted_primary_key[0] for _ in range(3)]
        assert seq == sorted(seq) and len(set(seq)) == 3


def test_settings_name_the_store_and_never_show_a_credential():
    assert StoreSettings.from_env({}).kind == "sqlite"
    with pytest.raises(ValueError, match="CATALOG_STORE"):
        StoreSettings.from_env({"CATALOG_STORE": "oracle"})
    with pytest.raises(ValueError, match="CATALOG_STORE_DSN"):
        StoreSettings.from_env({"CATALOG_STORE": "postgresql"})
    with pytest.raises(ValueError, match="CATALOG_STORE_AZURE_SERVER"):
        StoreSettings.from_env({"CATALOG_STORE": "azure-sql", "CATALOG_STORE_AZURE_AUTH": "cli"})
    with pytest.raises(ValueError, match="one schema"):
        StoreSettings.from_env({"CATALOG_STORE": "postgresql", "CATALOG_STORE_DSN": "postgresql://h/d",
                                "CATALOG_STORE_SCHEMA": "a;b"})
    pg = StoreSettings.from_env({"CATALOG_STORE": "postgresql",
                                 "CATALOG_STORE_DSN": "postgresql://app:s3cret@db.example:5432/hub"})
    assert pg.describe() == {"kind": "postgresql", "schema": "ihub", "host": "db.example", "database": "hub"}
    assert _postgres_url("postgres://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    azure = StoreSettings.from_env({"CATALOG_STORE": "azure-sql", "CATALOG_STORE_SCHEMA": "hub",
                                    "CATALOG_STORE_DSN": "Driver={ODBC Driver 18 for SQL Server};Server=tcp:x.database.windows.net,1433;"
                                                         "Database=hubstate;UID=app;PWD=s3cret;"})
    assert azure.describe() == {"kind": "azure-sql", "schema": "hub", "host": "tcp:x.database.windows.net,1433",
                                "database": "hubstate"}
    assert "s3cret" not in repr(pg.describe()) + repr(azure.describe())
