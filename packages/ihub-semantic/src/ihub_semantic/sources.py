"""SQL source adapters. The authoring store is independent of the active source."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import copy
from functools import cached_property, lru_cache
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

import sqlalchemy as sa
from sqlalchemy.engine.reflection import ObjectKind
from sqlalchemy.pool import NullPool
import sqlglot
from sqlglot import exp
from sqlglot.helper import find_new_name
from sqlglot.optimizer.qualify_columns import qualify_outputs
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import TokenType

from . import config, schema_store, tracing

DEFAULT_MAX_ROWS = 1000
DEFAULT_TIMEOUT_S = config.QUERY_TIMEOUT_S
ROW_COUNT_BUDGET_S = 2.0  # shared by every exact count when a source keeps no row statistics
COUNTS_PER_STATEMENT = 25  # tables one exact-count statement covers
SAMPLE_SCHEMA = "clinvar_sample"
# A source that reports no change token is asked for its fingerprints at most this often per process.
SCHEMA_CHECK_S = 60.0
# After a failed discovery, requests are told the same failure for this long before discovery is tried again.
DISCOVERY_RETRY_S = 60.0
logger = logging.getLogger(__name__)
_INIT = threading.Lock()
_BATCH_DDL = threading.local()  # The DDL of the SQLite batch being reflected on this thread (`SQLiteSource`).


class QueryRejected(ValueError):
    pass


class SourceNotReady(RuntimeError):
    """The source schema is still being read. `progress` is the discovery status."""

    def __init__(self, progress: dict):
        self.progress = progress
        done, total = progress.get("done") or 0, progress.get("total") or 0
        counted = f" ({done:,} of {total:,} tables read)" if total else ""
        super().__init__(f"The source schema is still being read{counted}. Try again shortly.")


class SourceTimeout(RuntimeError):
    """Reading the source schema took longer than its time limit."""


def timed_out(exc: BaseException) -> bool:
    text = str(getattr(exc, "orig", exc))
    return "HYT00" in text or "interrupted" in text or "Query timeout expired" in text


def describe_failure(exc: BaseException) -> str:
    """A status line for a failed discovery, without connection detail."""
    if isinstance(exc, (SourceTimeout, SourceNotReady, ValueError)):
        return str(exc)
    if isinstance(exc, sa.exc.DBAPIError):
        return f"Could not read the source schema ({type(exc.orig).__name__})."
    return f"Discovery failed ({type(exc).__name__})."


def _digest(parts) -> str:
    return hashlib.sha1("\x00".join(parts).encode(), usedforsecurity=False).hexdigest()


def _chunks(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


class _Discovery:
    """Discovery state of one source: its snapshot, the running job and the last check."""

    def __init__(self, source: "SqlSource"):
        path = source.cache_dir / schema_store.FILE if source.cache_dir else None
        # The deployment's source is saved where the deployment keeps its state. A source given a directory of
        # its own keeps its snapshot in a file there, whatever that store is.
        self.snapshot = schema_store.Snapshot(path, source.snapshot_key(), file=source.cache_dir != config.DATA_DIR)
        self.refreshing = threading.Lock()  # one discovery at a time
        self.lock = threading.Lock()  # starting the background job
        self.job: threading.Thread | None = None
        self.failure: tuple[float, BaseException] | None = None
        self.checked: float | None = None  # monotonic time of the last fingerprint check that found no change
        self.token = None  # the source's change token at that check
        self.source_id: str | None = None


# A dialect as people and models write it, for the name the parser knows it by.
_DIALECT_NAMES = {"sql server": "tsql", "sqlserver": "tsql", "mssql": "tsql", "ms sql": "tsql", "azure sql": "tsql",
                  "t-sql": "tsql", "transact-sql": "tsql", "postgresql": "postgres", "pg": "postgres"}


def dialect_name(name: str) -> str:
    """The parser's name for a SQL dialect: "SQL Server" and "T-SQL" are `tsql`, "PostgreSQL" is `postgres`.
    Raises ValueError for a name the parser does not know."""
    key = " ".join(str(name).casefold().split())
    key = _DIALECT_NAMES.get(key, key)
    if not key or sqlglot.Dialect.get(key) is None:
        raise ValueError(f"Unknown SQL dialect {name!r}")
    return key


def read_tree(sql: str, dialect: str) -> exp.Query:
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (ValueError, sqlglot.errors.SqlglotError) as exc:
        raise QueryRejected(f"Cannot parse {dialect} SQL: {exc}") from exc
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise QueryRejected("Exactly one SELECT query is allowed")
    tree = statements[0]
    if tree.find(exp.DML, exp.DDL, exp.Into, exp.Command, exp.Lock):
        raise QueryRejected("Source queries must be read-only")
    return tree


class SqlSource:
    schema: str | None = None
    parameter_marker = "?"
    dialect: str
    vendor: str
    profile: str

    def make_engine(self, *, write: bool) -> sa.Engine:
        raise NotImplementedError

    @cached_property
    def reader(self):
        return self.make_engine(write=False)

    def prepare_read(self, conn, timeout_s):
        raise NotImplementedError

    def lock_load(self, conn):
        raise NotImplementedError

    @contextmanager
    def load_transaction(self):
        engine = self.make_engine(write=True)
        try:
            with engine.begin() as conn:
                self.lock_load(conn)
                yield conn
        finally:
            engine.dispose()

    def qualify(self, tree, schema, dialect="sqlite"):
        """Change physical table references only. CTEs and derived aliases are local."""
        allowed = {s.lower() for s in (SAMPLE_SCHEMA, self.schema) if s} if self.profile == "clinvar" else {"dbo"}
        if self.profile == "blank":
            allowed = {self.schema.lower()}
        if self.profile == "local":
            allowed = {"main", config.SOURCE_SCHEMA.lower()}
        if dialect == "sqlite":
            allowed.add("main")

        def set_schema(node):
            if self.profile in ("clinvar", "blank", "local") and (node.catalog or (node.db and node.db.lower() not in allowed)):
                raise QueryRejected(f"{node.sql()} is outside the configured source schema")
            node.set("catalog", None)
            node.set("db", exp.to_identifier(schema) if schema else None)

        for scope in traverse_scope(tree):
            for _, origin in scope.selected_sources.values():
                if isinstance(origin, exp.Table):
                    set_schema(origin)
            for column in scope.columns:
                if column.db or column.catalog:
                    set_schema(column)
        return tree

    def native_sql(self, tree, dialect):
        tree = self.qualify(tree, self.schema, dialect)
        return tree.sql(dialect=self.dialect, unsupported_level=sqlglot.ErrorLevel.RAISE)

    def render_reviewed(self, sql, params=(), dialect="sqlite"):
        """Preserve native T-SQL expressions and qualify only unqualified physical names."""
        if self.dialect != "tsql" or dialect != "tsql":
            return self.render(sql, params, dialect)
        tree = read_tree(sql, dialect)
        if not self.schema or any(c.catalog or c.db for c in tree.find_all(exp.Column)):
            raise QueryRejected("Reviewed T-SQL requires a configured schema and local column bindings")
        qualifier = exp.to_identifier(self.schema, quoted=True).sql(dialect=dialect)
        edits = {}
        for scope in traverse_scope(tree):
            for _, table in scope.selected_sources.values():
                if not isinstance(table, exp.Table):
                    continue
                if (not isinstance(table.this, exp.Identifier) or table.catalog or
                        (table.db and table.db.casefold() != self.schema.casefold())):
                    raise QueryRejected("Reviewed table is outside the configured source schema")
                if table.db == self.schema:
                    continue
                token = table.args["db"] if table.db else table.this
                if "start" not in token.meta or "end" not in token.meta:
                    raise QueryRejected("Cannot bind the original table identifier to the reviewed schema")
                start = token.meta["start"]
                # On case-sensitive servers two schema names can differ only in case.
                end = token.meta["end"] + 1 if table.db else start
                edits[start, end] = qualifier if table.db else qualifier + "."
        for (start, end), replacement in sorted(edits.items(), reverse=True):
            sql = sql[:start] + replacement + sql[end:]
        return sql, tuple(params)

    def render(self, sql, params=(), dialect="sqlite"):
        if self.dialect == dialect == "sqlite":
            tree = read_tree(sql, dialect)
            if not any(t.db or t.catalog for t in tree.find_all(exp.Table, exp.Column)):
                return sql, tuple(params)
        # Number binds before dialect conversion so a moved or repeated expression
        # still receives its original value. The marker cannot collide with input SQL.
        marker = "__catalog_bind_"
        while marker in sql.lower():
            marker += "_"
        if params:
            tokens = sqlglot.tokenize(sql, read=dialect)
            marks = [t for t in tokens if t.token_type == TokenType.PLACEHOLDER and t.text == "?"]
            if len(marks) != len(params):
                raise QueryRejected("The number of SQL parameters does not match the placeholders")
            for i, t in reversed(list(enumerate(marks))):
                sql = sql[:t.start] + f":{marker}{i}" + sql[t.end + 1:]
        tree = read_tree(sql, dialect)
        try:
            native = self.native_sql(tree, dialect)
        except sqlglot.errors.SqlglotError as exc:
            raise QueryRejected(f"Cannot render query for {self.vendor}: {exc}") from exc
        if not params:
            return native, ()
        bindings = []
        def bind(match):
            bindings.append(params[int(match[1])])
            return self.parameter_marker
        placeholder = exp.Placeholder(this=marker).sql(dialect=self.dialect)
        pattern = re.escape(placeholder).replace(marker, rf"{marker}(\d+)")
        return re.sub(pattern, bind, native), tuple(bindings)

    def query(self, sql, params=(), max_rows=DEFAULT_MAX_ROWS, timeout_s=DEFAULT_TIMEOUT_S,
              dialect="sqlite", trace=False, *, preserve_native=False):
        if not 0 <= max_rows <= 50_000 or not 0 < timeout_s <= 60:
            raise QueryRejected("Invalid source query limits")
        render = self.render_reviewed if preserve_native else self.render
        native, bindings = render(sql, params, dialect)
        began = time.perf_counter()

        def recorded(**outcome):
            # Every statement a run sends to the source is kept on the step that ran it.
            tracing.add_sql(native, bindings, duration_ms=round((time.perf_counter() - began) * 1000, 2), **outcome)
        try:
            with self.reader.connect() as conn:
                self.prepare_read(conn, timeout_s)
                cur = conn.exec_driver_sql(native, bindings)
                columns = list(cur.keys())
                rows = cur.fetchmany(max_rows + 1)
        except sa.exc.DBAPIError as exc:
            message = str(exc.orig)
            recorded(error=message)
            if "interrupted" in message or "HYT00" in message:
                raise QueryRejected(f"Query exceeded the {timeout_s:g}s time budget") from exc
            raise QueryRejected(message) from exc
        result = {"columns": columns, "rows": [list(r) for r in rows[:max_rows]], "truncated": len(rows) > max_rows}
        recorded(rows=len(result["rows"]), truncated=result["truncated"])
        if trace:
            result.update(sql=native, params=list(bindings))
        return result

    # True when `row_counts` reads the statistics the engine maintains rather than counting rows.
    row_counts_estimated = False
    # Where the saved schema snapshot lives (`schema_store`); None keeps it in memory for this instance only.
    cache_dir: Path | None = None

    # ------------------------------------------------------------ schema discovery
    #
    # The schema is read by a background job into a saved snapshot, in batches of DISCOVERY_BATCH tables, each on
    # its own connection with its own statement time limit. Requests read the snapshot (`snapshot`, `table`,
    # `foreign_keys`) or look up the tables they name (`metadata`); none reflects the whole schema itself. A
    # fingerprint of every object, read in one statement, says what changed since the snapshot was saved.

    def _discovery(self) -> _Discovery:
        found = self.__dict__.get("_discovery_state")
        if found is None:
            with _INIT:
                found = self.__dict__.setdefault("_discovery_state", _Discovery(self))
        return found

    def _fingerprints(self, conn, names: set[str] | None = None) -> dict[str, tuple[str, str, str]]:
        """{casefolded name: (name, "table" or "view", fingerprint)} for the schema, or only the objects `names`
        names, matched without regard to case."""
        raise NotImplementedError

    def _source_id(self, conn) -> str:
        raise NotImplementedError

    def snapshot_key(self) -> str:
        """Which database and schema the saved snapshot describes, known without connecting."""
        return f"{self.vendor}:{self.schema or ''}"

    def _unchanged_since_check(self, d: _Discovery) -> bool:
        """True when the source cannot have changed since the last fingerprint check, without asking it."""
        return d.checked is not None and time.monotonic() - d.checked < SCHEMA_CHECK_S

    def discover(self):
        """Physical tables of the source schema with their columns and keys, read afresh: what changed since the
        saved snapshot is reflected before returning. Reads metadata only: no rows are counted. Blocks for as long
        as reading takes, so requests use `snapshot` instead. Returns a copy the caller may change."""
        self.refresh()
        return list(self._discovery().snapshot.tables())

    def snapshot(self, wait_s: float = 2.0) -> schema_store.Tables:
        """The source schema's physical tables as saved, for request paths: a sequence that parses a table when it
        is read (`schema_store.Tables`), so reading a page of it costs a page and walking it keeps nothing.

        Never reflects the whole schema in the caller's thread. When the saved snapshot may be stale it checks the
        fingerprints (one statement) and starts a background discovery for what changed; it waits up to `wait_s`
        for that only when there is nothing to serve yet (and always on SQLite, which reads quickly). Raises
        `SourceNotReady` with the progress while the first discovery is still running."""
        self._ensure_current(wait_s)
        return self._discovery().snapshot.tables()

    def table(self, name: str, *, views: bool = False, wait_s: float = 2.0) -> dict | None:
        """One table of the snapshot, or a view with `views`, as a copy; None when the source has none."""
        return self.lookup({name}, views=views, wait_s=wait_s).get(name.casefold())

    def lookup(self, names: set[str], *, views: bool = False, wait_s: float = 2.0) -> dict[str, dict]:
        """The named tables (and views, with `views`) of the snapshot as copies, by casefolded name. A name the
        source does not have is left out. On Azure SQL a name missing from the snapshot is looked up, since it
        may have been created since the last check."""
        self._ensure_current(wait_s)
        snap = self._discovery().snapshot
        found = {}
        for name in names:
            body = snap.get(name, views=views)
            if body is not None:
                found[name.casefold()] = body
        missing = {n for n in names if n.casefold() not in found}
        if missing and self.vendor != "sqlite":
            for looked in self.metadata(missing):
                if views or looked["asset_type"] == "table":
                    found[looked["name"].casefold()] = {k: looked[k] for k in ("name", "columns", "foreign_keys")}
        return found

    def known(self, names: set[str], *, wait_s: float = 2.0) -> dict[str, dict]:
        """The named tables of the saved snapshot as copies, by casefolded name. Unlike `lookup`, a name the
        snapshot lacks is not looked up in the source, so a caller with a name that may be no table at all
        never waits on the source for it."""
        self._ensure_current(wait_s)
        snap = self._discovery().snapshot
        return {name.casefold(): body for name in names if (body := snap.get(name)) is not None}

    def metadata(self, names: set[str]):
        """Inspect only named tables or views, without reading source records.

        The named objects' fingerprints are read in one statement; unchanged ones come from the snapshot and the
        rest are reflected now and saved. So this is current (Knowledge Studio compares it with what a release was
        approved against) and bounded by the number of names, never by the size of the schema."""
        if not names:
            return []
        d = self._discovery()
        snap = d.snapshot
        with self.reader.connect() as conn:
            self.prepare_read(conn, DEFAULT_TIMEOUT_S)
            found = self._fingerprints(conn, set(names))
            if d.source_id is None:
                d.source_id = self._source_id(conn)
        stale = {k: f for k, f in found.items() if snap.fingerprint(k) != f[2]}
        fingerprints = {k: f[2] for k, f in stale.items()}
        for kind in ("table", "view"):
            for chunk in _chunks(sorted(f[0] for f in stale.values() if f[1] == kind), config.DISCOVERY_BATCH):
                entries, _ = self._read_batch(chunk, kind, fingerprints, DEFAULT_TIMEOUT_S, halve=False)
                snap.put(entries)
        out = []
        for key in sorted(found, key=lambda k: found[k][0]):
            body = snap.get(found[key][0])
            if body is not None:
                body.update(source_id=d.source_id, asset_type=found[key][1])
                out.append(body)
        return out

    def row_counts(self, names: list[str] | None = None) -> dict[str, int]:
        """Rows per physical table of the source schema, or of the named tables. A table left out has no known
        count. `row_counts_estimated` says whether the numbers come from engine statistics."""
        return {}

    def foreign_keys(self, tables: set[str] | None = None) -> list[dict]:
        """Declared foreign key constraints between tables of the source schema, one entry per constraint, read
        from the snapshot. With `tables`, only the keys that start or end at one of them.

        `discover` lists the same keys flattened to column pairs; here a composite key stays one entry, with its
        columns in constraint order. Keys that refer to a table in another schema are left out. `unique` says the
        table holds each key value at most once: the key columns include its primary key, a unique constraint or an
        unfiltered unique index."""
        self._ensure_current(2.0)
        wanted = None if tables is None else {t.casefold() for t in tables}
        local = {"", (self.schema or "").casefold()}
        out = []
        for entry in self._discovery().snapshot.all():
            if entry.kind != "table":
                continue
            if wanted is not None and entry.name.casefold() not in wanted and wanted.isdisjoint(entry.refs):
                continue  # no key of this table starts or ends at a wanted one: its keys are not parsed
            extra = entry.parsed_extra()
            unique = [frozenset(k) for k in extra["unique"]]
            for fk in extra["constraints"]:
                if wanted is not None and entry.name.casefold() not in wanted and fk["ref_table"].casefold() not in wanted:
                    continue
                columns = list(fk["columns"])
                if not columns or len(columns) != len(fk["ref_columns"]) or fk["ref_schema"].casefold() not in local:
                    continue
                held = {c.casefold() for c in columns}
                out.append({"name": fk["name"], "table": entry.name, "columns": columns, "ref_table": fk["ref_table"],
                            "ref_columns": list(fk["ref_columns"]), "unique": any(key <= held for key in unique)})
        return sorted(out, key=lambda k: (k["table"], k["ref_table"], k["columns"], k["name"]))

    def scale(self) -> dict:
        """How large the source schema is, from one catalog statement: tables, views, columns and the widest
        table's columns. Reads no rows and reflects nothing."""
        with self.reader.connect() as conn:
            self.prepare_read(conn, config.DISCOVERY_STATEMENT_TIMEOUT_S)
            rows = self._object_columns(conn)
        tables = [n for kind, n in rows if kind == "table"]
        return {"tables": len(tables), "views": len(rows) - len(tables), "columns": sum(n for _, n in rows),
                "widest_table_columns": max(tables, default=0)}

    def _object_columns(self, conn) -> list[tuple[str, int]]:
        """(kind, column count) for every table and view of the schema."""
        raise NotImplementedError

    def time_discovery(self, on_progress: Callable[[dict], None] | None = None) -> dict:
        """Read the whole schema again into memory, apart from the saved snapshot, and report how it went: the
        discovery status of that read, with its seconds and slowest batch. For tuning the batch size."""
        fresh = copy.copy(self)
        fresh.__dict__.pop("_discovery_state", None)
        fresh.cache_dir = None
        fresh.refresh(on_progress)
        return {**fresh.discovery_status(), "workers": config.DISCOVERY_WORKERS}

    def saved(self) -> schema_store.Snapshot:
        """The saved snapshot as it is, without checking the source: fingerprints by table, and the results of data
        checks and tests (`checks`)."""
        return self._discovery().snapshot

    def discovery_status(self) -> dict:
        """How far the saved schema is read: state (empty, reading, ready, partial or error), tables done of total
        in the current pass, counts of what is saved, when it was last read and how long that took."""
        d = self._discovery()
        out = {**d.snapshot.state, **d.snapshot.counts()}
        out["skipped"] = len(out.get("skipped") or [])
        out["batch"] = config.DISCOVERY_BATCH
        return out

    def start_refresh(self) -> bool:
        """Start a background discovery unless one is running. True when this call started it."""
        d = self._discovery()
        with d.lock:
            if d.job is not None and d.job.is_alive():
                return False
            d.job = threading.Thread(target=self._refresh_quietly, name="source-discovery", daemon=True)
            d.job.start()
            return True

    def _refresh_quietly(self) -> None:
        try:
            self.refresh()
        except Exception:
            logger.warning("Source discovery failed; the saved schema is kept", exc_info=True)

    def refresh(self, on_progress: Callable[[dict], None] | None = None) -> dict:
        """Reflect what changed in the source schema since the snapshot was saved, and save it. One discovery runs
        at a time; a second caller waits for it and then finds little left to do. Returns the discovery state."""
        d = self._discovery()
        with d.refreshing:
            try:
                state = self._refresh(d, on_progress)
            except BaseException as exc:
                d.failure = (time.monotonic(), exc)
                was = d.snapshot.state["state"]
                # A failed check of a complete snapshot leaves it complete; a pass that failed part way is partial.
                state = ("ready" if was == "ready" else "partial") if d.snapshot.usable else "error"
                d.snapshot.update_state(state=state, error=describe_failure(exc))
                raise
            d.failure = None
            d.checked = time.monotonic()
            return state

    def _refresh(self, d: _Discovery, on_progress) -> dict:
        snap = d.snapshot
        began = time.monotonic()
        snap.update_state(state="reading" if not snap.usable else snap.state["state"], error=None)
        token = self._change_token()  # Before reading: a change made meanwhile shows as a new token.
        with self.reader.connect() as conn:
            self.prepare_read(conn, config.DISCOVERY_STATEMENT_TIMEOUT_S)
            try:
                found = self._fingerprints(conn)
            except sa.exc.DBAPIError as exc:
                if timed_out(exc):
                    raise SourceTimeout(f"Listing the source schema took longer than "
                                        f"{config.DISCOVERY_STATEMENT_TIMEOUT_S:g}s") from exc
                raise
        d.token = token
        snap.remove([k for k in snap.keys() if k not in found])
        changed = {k: f for k, f in found.items() if snap.fingerprint(k) != f[2]}
        fingerprints = {k: f[2] for k, f in changed.items()}
        work = [(chunk, kind) for kind in ("table", "view")
                for chunk in _chunks(sorted(f[0] for f in changed.values() if f[1] == kind), config.DISCOVERY_BATCH)]
        snap.update_state(state="reading" if work else "ready", done=0, total=len(changed), skipped=[])
        done, skipped, stopped = 0, [], False
        deadline = began + config.DISCOVERY_BUDGET_S
        workers = config.DISCOVERY_WORKERS
        timeout_s = config.DISCOVERY_STATEMENT_TIMEOUT_S
        queue = iter(work)
        slowest = 0.0

        def read(chunk, kind, conn=None):
            began_batch = time.monotonic()
            result = self._read_batch(chunk, kind, fingerprints, timeout_s, conn=conn)
            return result, time.monotonic() - began_batch

        def finished(chunk, timed) -> bool:
            """Save one batch. False once the budget is spent: running batches finish, no more start, and the
            next refresh resumes."""
            nonlocal done, skipped, stopped, slowest
            (entries, missed), seconds = timed
            done += len(chunk)
            skipped += missed
            slowest = max(slowest, seconds)
            snap.put(entries, done=done)
            if on_progress:
                on_progress(dict(snap.state))
            if time.monotonic() > deadline:
                stopped = stopped or next(queue, None) is not None
                return False
            return True

        if work and workers == 1:
            # One connection for every batch: a new SQLite connection parses the whole schema again.
            with self.reader.connect() as conn:
                for chunk, kind in queue:
                    if not finished(chunk, read(chunk, kind, conn)):
                        break
        elif work:
            with ThreadPoolExecutor(min(workers, len(work)), thread_name_prefix="source-discovery") as pool:
                running: dict = {}

                def submit():
                    for chunk, kind in queue:
                        running[pool.submit(read, chunk, kind)] = chunk
                        return

                for _ in range(workers):
                    submit()
                while running:
                    for future in wait(running, return_when=FIRST_COMPLETED)[0]:
                        if finished(running.pop(future), future.result()) and not stopped:
                            submit()
        seconds = round(time.monotonic() - began, 1)
        snap.update_state(state="partial" if stopped or skipped else "ready", skipped=skipped,
                          refreshed_at=schema_store.now(), seconds=seconds, slowest_batch_s=round(slowest, 2),
                          error=None)
        if stopped:
            logger.warning("Source discovery stopped after its %ss budget with %d of %d tables read; it resumes on the "
                           "next refresh", config.DISCOVERY_BUDGET_S, done, len(changed))
        return dict(snap.state)

    def _read_batch(self, names: list[str], kind: str, fingerprints: dict[str, str], timeout_s: float, *,
                    halve: bool = True, conn=None) -> tuple[dict[str, schema_store.Entry], list[str]]:
        """Reflect one batch, on `conn` or a connection of its own, with its own statement time limit. A batch that
        times out is split in two and retried; a single table that still times out is skipped and reported.
        Returns the entries and the names skipped."""
        try:
            if conn is None:
                with self.reader.connect() as own:
                    self.prepare_read(own, timeout_s)
                    described = self._reflect(own, names, kind)
            else:
                self.prepare_read(conn, timeout_s)
                described = self._reflect(conn, names, kind)
        except sa.exc.DBAPIError as exc:
            if not timed_out(exc):
                raise
            if conn is not None:
                conn.rollback()
            if not halve:
                raise SourceTimeout(f"Reading {len(names)} table(s) took longer than {timeout_s:g}s") from exc
            if len(names) == 1:
                logger.warning("Reflecting %s took longer than %ss; it is left out until the next refresh",
                               names[0], timeout_s)
                return {}, list(names)
            half = len(names) // 2
            first, missed = self._read_batch(names[:half], kind, fingerprints, timeout_s, conn=conn)
            second, more = self._read_batch(names[half:], kind, fingerprints, timeout_s, conn=conn)
            return first | second, missed + more
        entries = {}
        for name, (body, extra) in described.items():
            key = schema_store.key_of(name)
            entries[key] = schema_store.Entry(name, kind, fingerprints.get(key, ""), json.dumps(body), json.dumps(extra))
        return entries, []

    def _reflect(self, conn, names: list[str], kind: str) -> dict[str, tuple[dict, dict]]:
        """One batch's public description and the keys `foreign_keys` needs, by name. Each kind of metadata is one
        catalog query for the batch where the dialect supports it; SQLite reflects table by table."""
        ins = sa.inspect(conn)
        scope = dict(schema=self.schema, filter_names=list(names),
                     kind=ObjectKind.VIEW if kind == "view" else ObjectKind.TABLE)
        columns = {t: v for (_, t), v in ins.get_multi_columns(**scope).items()}
        pks, references = {}, {}
        if kind == "table":
            pks = {t: v for (_, t), v in ins.get_multi_pk_constraint(**scope).items()}
            references = self._reflect_foreign_keys(conn, ins, names)
        holders = [n for n in names if references.get(n)]
        unique = self._unique_keys(conn, ins, holders, pks) if holders else {}
        out = {}
        for name in names:
            cols = columns.get(name, [])
            pk = (pks.get(name) or {}).get("constrained_columns") or []
            fks = references.get(name, [])
            body = {"name": name,
                    "columns": [{"name": c["name"], "type": str(c["type"]), "nullable": c["nullable"],
                                 "pk": c["name"] in pk} for c in cols],
                    "foreign_keys": [{"column": a, "ref_table": fk["referred_table"], "ref_column": b}
                                     for fk in fks for a, b in zip(fk["constrained_columns"], fk["referred_columns"])]}
            extra = {"constraints": [{"name": fk.get("name") or "", "columns": list(fk["constrained_columns"]),
                                      "ref_table": fk["referred_table"], "ref_columns": list(fk["referred_columns"]),
                                      "ref_schema": fk.get("referred_schema") or ""} for fk in fks],
                     "unique": [sorted(key) for key in unique.get(name, [])]}
            out[name] = (body, extra)
        return out

    def _reflect_foreign_keys(self, conn, ins, names: list[str]) -> dict[str, list[dict]]:
        """{table: SQLAlchemy foreign key dicts} for one batch of tables."""
        scope = dict(schema=self.schema, filter_names=list(names), kind=ObjectKind.TABLE)
        return {t: v for (_, t), v in ins.get_multi_foreign_keys(**scope).items()}

    def _unique_keys(self, conn, ins, names: list[str], pks: dict) -> dict[str, list[frozenset[str]]]:
        """Column sets each named table declares unique, casefolded: its primary key, unique constraints and
        unfiltered unique indexes."""
        keys: dict[str, list[frozenset[str]]] = {}

        def add(table, columns):
            if columns and all(columns):
                keys.setdefault(table, []).append(frozenset(c.casefold() for c in columns))

        for table in names:
            add(table, (pks.get(table) or {}).get("constrained_columns"))
        scope = dict(schema=self.schema, filter_names=names)
        try:
            for (_, table), constraints in ins.get_multi_unique_constraints(**scope).items():
                for uc in constraints:
                    add(table, uc["column_names"])
        except NotImplementedError:
            pass
        for (_, table), indexes in ins.get_multi_indexes(**scope).items():
            for ix in indexes:
                filtered = any(k.endswith("_where") and v is not None for k, v in (ix.get("dialect_options") or {}).items())
                if ix.get("unique") and not filtered:
                    add(table, ix["column_names"])
        return keys

    def _change_token(self):
        """Something that changes whenever the source's schema could have, read without a statement; None when
        only a fingerprint check can tell."""
        return None

    def _ensure_current(self, wait_s: float) -> None:
        d = self._discovery()
        snap = d.snapshot
        # With something saved, Azure SQL serves it while a check or discovery runs in the background, so a request
        # never waits on the source's catalog. SQLite checks inline: its catalog is a local file and quick to read.
        serve_stale = snap.usable and self.vendor != "sqlite"
        job = d.job
        if job is not None and job.is_alive():
            if not serve_stale:
                self._wait_for(d, wait_s)
            return
        if d.failure and self.vendor != "sqlite" and time.monotonic() - d.failure[0] < DISCOVERY_RETRY_S:
            if serve_stale:
                return
            raise d.failure[1]
        token = self._change_token()
        if snap.usable and ((token is not None and token == d.token) or (token is None and self._unchanged_since_check(d))):
            return
        if serve_stale:
            self.start_refresh()  # One fingerprint statement when nothing changed.
            return
        if snap.usable:
            with self.reader.connect() as conn:
                self.prepare_read(conn, DEFAULT_TIMEOUT_S)
                found = self._fingerprints(conn)
            if len(found) == len(snap.entries) and all(snap.fingerprint(k) == f[2] for k, f in found.items()):
                d.checked, d.token = time.monotonic(), token
                return
        self.start_refresh()
        self._wait_for(d, wait_s)

    def _wait_for(self, d: _Discovery, wait_s: float) -> None:
        """Wait up to `wait_s` for the running discovery; SourceNotReady if it is still running, or its failure."""
        job = d.job
        if job is not None:
            job.join(wait_s)
            if job.is_alive():
                raise SourceNotReady(self.discovery_status())
        if d.failure:
            raise d.failure[1]


class SQLiteSource(SqlSource):
    vendor = dialect = "sqlite"

    def __init__(self, path: Path, profile="clinvar", *, cache_dir: Path | None = None):
        self.path, self.profile, self.cache_dir = path, profile, cache_dir

    def make_engine(self, *, write):
        def connect():
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
            db = sqlite3.connect(uri, uri=True)
            db.execute("PRAGMA foreign_keys = ON")
            if not write:
                db.execute("PRAGMA query_only = ON")
            return db
        engine = sa.create_engine("sqlite://", creator=connect, poolclass=NullPool)
        if not write:
            # SQLAlchemy reads a table's DDL with a scan of sqlite_master, two or three times per table (its primary
            # and foreign key lookups bypass its reflection cache): quadratic in the schema. `_reflect` reads a
            # batch's DDL in one statement and this lookup answers from it, falling back to SQLAlchemy's own.
            lookup = engine.dialect._get_table_sql

            def table_sql(connection, table_name, schema=None, **kw):
                known = getattr(_BATCH_DDL, "tables", None)
                if known is not None and schema is None and table_name in known:
                    return known[table_name]
                return lookup(connection, table_name, schema=schema, **kw)
            engine.dialect._get_table_sql = table_sql
        return engine

    def _reflect(self, conn, names, kind):
        marks = ", ".join("?" for _ in names)
        _BATCH_DDL.tables = dict(conn.exec_driver_sql(
            f"SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name IN ({marks})",
            tuple(names)).all())
        try:
            return super()._reflect(conn, names, kind)
        finally:
            _BATCH_DDL.tables = None

    def prepare_read(self, conn, timeout_s):
        deadline = time.monotonic() + timeout_s
        conn.connection.driver_connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)

    def _fingerprints(self, conn, names=None):
        # A table's definition is its DDL and its indexes' DDL. A view's columns follow the tables it reads, so its
        # fingerprint also covers every table's DDL.
        rows = conn.exec_driver_sql("SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master "
                                    "WHERE type IN ('table', 'view', 'index') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'").all()
        indexes: dict[str, list[str]] = {}
        for kind, _, table, sql in rows:
            if kind == "index":
                indexes.setdefault(table.casefold(), []).append(sql)
        world = _digest(sorted(sql for kind, _, _, sql in rows if kind == "table"))
        wanted = None if names is None else {n.casefold() for n in names}
        out = {}
        for kind, name, _, sql in rows:
            key = name.casefold()
            if kind == "index" or (wanted is not None and key not in wanted):
                continue
            parts = [sql, world] if kind == "view" else [sql, *sorted(indexes.get(key, []))]
            out[key] = (name, kind, _digest(parts))
        return out

    def _source_id(self, conn) -> str:
        return hashlib.sha256(str(self.path.resolve()).encode()).hexdigest()

    def _object_columns(self, conn):
        rows = conn.exec_driver_sql(
            "SELECT m.type, COUNT(p.name) FROM sqlite_master AS m LEFT JOIN pragma_table_info(m.name) AS p "
            "WHERE m.type IN ('table', 'view') AND m.name NOT LIKE 'sqlite\\_%' ESCAPE '\\' GROUP BY m.name, m.type").all()
        return [(kind, int(n)) for kind, n in rows]

    def snapshot_key(self) -> str:
        return f"sqlite:{self.path.resolve()}"

    def _change_token(self):
        # Any change to the schema writes the file or its write-ahead log; a re-created file is a new inode.
        found = []
        for path in (self.path, self.path.with_name(self.path.name + "-wal")):
            try:
                st = path.stat()
            except FileNotFoundError:
                found.append(None)
                continue
            found.append((st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size))
        return tuple(found)

    def row_counts(self, names: list[str] | None = None) -> dict[str, int]:
        """Exact counts: SQLite keeps no row statistics unless ANALYZE has run. All tables share one short
        budget; once it is spent the remaining tables are left out rather than failing the caller. Tables are
        counted `COUNTS_PER_STATEMENT` at a time, so a page of the technical catalog costs a statement or two."""
        counts: dict[str, int] = {}
        deadline = time.monotonic() + ROW_COUNT_BUDGET_S
        with self.reader.connect() as conn:
            self.prepare_read(conn, ROW_COUNT_BUDGET_S)
            try:
                listed = sorted(names) if names is not None else sorted(sa.inspect(conn).get_table_names(schema=self.schema))
                for chunk in _chunks(listed, COUNTS_PER_STATEMENT):
                    # COUNT(*) is one b-tree walk the progress handler cannot interrupt, so check between statements.
                    if time.monotonic() > deadline:
                        break
                    counted = sa.union_all(*(
                        sa.select(sa.literal_column(str(i)), sa.func.count()).select_from(sa.table(name, schema=self.schema))
                        for i, name in enumerate(chunk)))
                    counts.update((chunk[int(i)], int(n)) for i, n in conn.execute(counted))
            except sa.exc.OperationalError as exc:
                if "interrupted" not in str(exc.orig):
                    raise
        return counts

    def lock_load(self, conn):
        # sqlite3's legacy transaction mode otherwise commits DDL before the inserts.
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class AzureSqlSource(SqlSource):
    vendor, dialect, schema, profile = "azure-sql", "tsql", SAMPLE_SCHEMA, "clinvar"

    def __init__(self, profile="clinvar", schema=SAMPLE_SCHEMA, *, cache_dir: Path | None = None):
        self.profile, self.schema, self.cache_dir = profile, schema, cache_dir

    def native_sql(self, tree, dialect):
        # Promoted SQL becomes a derived table. T-SQL requires named derived
        # tables/outputs and a limiting clause for an embedded ORDER BY.
        names = {i.name for i in tree.find_all(exp.Identifier)}
        for sub in tree.find_all(exp.Subquery, exp.CTE):
            if isinstance(sub.parent, (exp.From, exp.Join)) and not sub.alias:
                alias = find_new_name(names, "_dataset")
                names.add(alias)
                sub.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
            query = sub.this
            if isinstance(query, exp.SetOperation) and not sub.alias_column_names and sub.alias:
                while isinstance(query, exp.SetOperation):
                    query = query.this.unnest()
                qualify_outputs(query, sqlglot.Dialect.get_or_raise(self.dialect))
        for query in tree.find_all(exp.Select, exp.SetOperation):
            if query is not tree and query.args.get("order") and not (query.args.get("limit") or query.args.get("offset")):
                query.offset(0, copy=False)
            group = query.args.get("group")
            if group and dialect != self.dialect:
                for key in group.expressions:
                    if key.is_int and 1 <= int(key.this) <= len(query.selects):
                        key.replace(query.selects[int(key.this) - 1].unalias().copy())
        return super().native_sql(tree, dialect)

    def make_engine(self, *, write):
        from . import azure_auth
        auth = azure_auth.mode()
        key = "CATALOG_LOAD_DSN" if write else "CATALOG_SOURCE_DSN"
        if auth != "dsn":
            # Entra signs in and the connection carries its token: the string names the database and nothing else.
            dsn = azure_auth.cli_connection_string()
            credential = azure_auth.credential(auth)
        else:
            dsn = os.environ.get(key)
        if not dsn:
            raise ValueError(f"Set {key} to an ODBC connection string for the target database")
        url = sa.URL.create("mssql+pyodbc", query={"odbc_connect": dsn})
        pyodbc = azure_auth.odbc()
        if auth != "dsn":
            # Let SQLAlchemy own pooling. Driver-level pooling can reuse an
            # authenticated connection across identities on Linux/macOS.
            pyodbc.pooling = False
        engine = sa.create_engine(url, hide_parameters=True, connect_args={"timeout": 10},
                                  pool_pre_ping=True, pool_recycle=3000)
        if auth != "dsn":
            @sa.event.listens_for(engine, "do_connect")
            def add_token(dialect, connection_record, connection_args, connection_params):
                # Obtain a current token for every new physical connection,
                # including reconnections after the original token expires.
                connection_params["attrs_before"] = azure_auth.token_attributes(credential, auth=auth)
        return engine

    def prepare_read(self, conn, timeout_s):
        conn.connection.driver_connection.timeout = math.ceil(timeout_s)

    # One statement over the catalog views, so its cost grows with the schema but stays one round trip. Column,
    # foreign key and index checksums catch a change even where modify_date does not move. A filtered index counts as
    # not unique, as in UNIQUE_KEYS: that also re-reads a table saved when such an index was taken for a unique key.
    FINGERPRINTS = """
        SELECT o.name, o.type, CONVERT(varchar(30), o.modify_date, 126), c.n, c.chk, f.chk, i.chk
        FROM sys.objects AS o JOIN sys.schemas AS s ON s.schema_id = o.schema_id
        LEFT JOIN (SELECT object_id, COUNT(*) AS n, CHECKSUM_AGG(CHECKSUM(column_id, name, system_type_id, user_type_id,
                   max_length, precision, scale, is_nullable)) AS chk FROM sys.columns GROUP BY object_id) AS c
               ON c.object_id = o.object_id
        LEFT JOIN (SELECT parent_object_id, CHECKSUM_AGG(CHECKSUM(name, referenced_object_id)) AS chk
                   FROM sys.foreign_keys GROUP BY parent_object_id) AS f ON f.parent_object_id = o.object_id
        LEFT JOIN (SELECT object_id, CHECKSUM_AGG(CHECKSUM(name, is_unique & ~has_filter, has_filter, is_primary_key,
                   type)) AS chk
                   FROM sys.indexes GROUP BY object_id) AS i ON i.object_id = o.object_id
        WHERE s.name = ? AND o.type IN ('U', 'V')"""

    # SQLAlchemy's foreign key query rebuilds INFORMATION_SCHEMA.KEY_COLUMN_USAGE and every index of the database
    # for each statement, which took seconds per batch at the reference scale whatever the batch size. The catalog
    # views give the same keys directly, columns paired as the constraint declares them.
    FOREIGN_KEYS = """
        SELECT tp.name, fk.name, cp.name, sr.name, tr.name, cr.name
        FROM sys.foreign_keys AS fk
        JOIN sys.objects AS tp ON tp.object_id = fk.parent_object_id
        JOIN sys.schemas AS sp ON sp.schema_id = tp.schema_id
        JOIN sys.foreign_key_columns AS fkc ON fkc.constraint_object_id = fk.object_id
        JOIN sys.columns AS cp ON cp.object_id = fkc.parent_object_id AND cp.column_id = fkc.parent_column_id
        JOIN sys.objects AS tr ON tr.object_id = fk.referenced_object_id
        JOIN sys.schemas AS sr ON sr.schema_id = tr.schema_id
        JOIN sys.columns AS cr ON cr.object_id = fkc.referenced_object_id AND cr.column_id = fkc.referenced_column_id
        WHERE sp.name = ? AND tp.name IN ({marks})
        ORDER BY tp.name, fk.name, fkc.constraint_column_id"""

    def _reflect_foreign_keys(self, conn, ins, names):
        by_key = {n.casefold(): n for n in names}
        found: dict[str, dict[str, dict]] = {}
        rows = conn.exec_driver_sql(self.FOREIGN_KEYS.format(marks=", ".join("?" for _ in names)),
                                    (self.schema, *names)).all()
        for table, name, column, ref_schema, ref_table, ref_column in rows:
            key = by_key.get(table.casefold(), table)
            fk = found.setdefault(key, {}).setdefault(name, {
                "name": name, "constrained_columns": [], "referred_schema": ref_schema, "referred_table": ref_table,
                "referred_columns": [], "options": {}})
            fk["constrained_columns"].append(column)
            fk["referred_columns"].append(ref_column)
        return {t: list(fks.values()) for t, fks in found.items()}

    # Primary keys and unique constraints are unique indexes here. SQLAlchemy tells a filtered index by the text of its
    # filter, which SQL Server hides from a user without VIEW DEFINITION; has_filter needs only SELECT on the table.
    UNIQUE_KEYS = """
        SELECT t.name, i.index_id, c.name
        FROM sys.indexes AS i
        JOIN sys.tables AS t ON t.object_id = i.object_id
        JOIN sys.schemas AS s ON s.schema_id = t.schema_id
        JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.key_ordinal > 0
        JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE s.name = ? AND i.is_unique = 1 AND i.has_filter = 0 AND i.is_hypothetical = 0 AND t.name IN ({marks})
        ORDER BY t.name, i.index_id, ic.key_ordinal"""

    def _unique_keys(self, conn, ins, names, pks):
        by_key = {n.casefold(): n for n in names}
        found: dict[str, dict[int, set[str]]] = {}
        rows = conn.exec_driver_sql(self.UNIQUE_KEYS.format(marks=", ".join("?" for _ in names)),
                                    (self.schema, *names)).all()
        for table, index, column in rows:
            found.setdefault(by_key.get(table.casefold(), table), {}).setdefault(index, set()).add(column.casefold())
        return {t: [frozenset(columns) for columns in keys.values()] for t, keys in found.items()}

    def _fingerprints(self, conn, names=None):
        if names is None:
            rows = conn.exec_driver_sql(self.FINGERPRINTS, (self.schema,)).all()
        else:
            rows = []
            for chunk in _chunks(sorted(names), config.DISCOVERY_BATCH):
                marks = ", ".join("?" for _ in chunk)
                rows += conn.exec_driver_sql(f"{self.FINGERPRINTS} AND o.name IN ({marks})", (self.schema, *chunk)).all()
        wanted = None if names is None else {n.casefold() for n in names}
        out = {}
        for name, kind, *parts in rows:
            key = name.casefold()
            if wanted is None or key in wanted:
                out[key] = (name, "view" if kind.strip() == "V" else "table", _digest([str(p) for p in parts]))
        return out

    def snapshot_key(self) -> str:
        # The connection settings name the database; credentials are left out of the key.
        auth = os.environ.get("CATALOG_AZURE_AUTH", "dsn")
        if auth == "dsn":
            dsn = os.environ.get("CATALOG_SOURCE_DSN", "")
            target = ";".join(sorted(p.strip().casefold() for p in dsn.split(";")
                                     if p.split("=", 1)[0].strip().casefold() in ("server", "database", "initial catalog")))
        else:
            target = ";".join(os.environ.get(k, "").casefold() for k in ("CATALOG_AZURE_SERVER", "CATALOG_AZURE_DATABASE"))
        return f"azure-sql:{hashlib.sha256(target.encode()).hexdigest()[:16]}:{self.schema}"

    def _object_columns(self, conn):
        rows = conn.exec_driver_sql(
            "SELECT o.type, (SELECT COUNT(*) FROM sys.columns AS c WHERE c.object_id = o.object_id) "
            "FROM sys.objects AS o JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
            "WHERE s.name = ? AND o.type IN ('U', 'V')", (self.schema,)).all()
        return [("view" if kind.strip() == "V" else "table", int(n)) for kind, n in rows]

    def _source_id(self, conn) -> str:
        server, database = conn.exec_driver_sql(
            "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").one()
        return hashlib.sha256(f"{server}/{database}/{self.schema}".encode()).hexdigest()

    row_counts_estimated = True

    def row_counts(self, names: list[str] | None = None) -> dict[str, int]:
        """Rows the engine records per table (heap or clustered index, summed over partitions), in one catalog
        query. sys.partitions needs no grant beyond seeing the table; the figure can lag in-flight changes."""
        counted = ("SELECT t.name, SUM(p.rows) FROM sys.tables AS t "
                   "JOIN sys.schemas AS s ON s.schema_id = t.schema_id "
                   "JOIN sys.partitions AS p ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
                   "WHERE s.name = ?{names} GROUP BY t.name")
        with self.reader.connect() as conn:
            self.prepare_read(conn, DEFAULT_TIMEOUT_S)
            if names is None:
                rows = conn.exec_driver_sql(counted.format(names=""), (self.schema,)).all()
            else:
                rows = []
                for chunk in _chunks(sorted(set(names)), config.DISCOVERY_BATCH):
                    marks = ", ".join("?" for _ in chunk)
                    rows += conn.exec_driver_sql(counted.format(names=f" AND t.name IN ({marks})"),
                                                 (self.schema, *chunk)).all()
        wanted = None if names is None else {n.casefold() for n in names}
        return {name: int(n) for name, n in rows if wanted is None or name.casefold() in wanted}

    def lock_load(self, conn):
        conn.exec_driver_sql("""
            DECLARE @result int;
            EXEC @result = sys.sp_getapplock @Resource='semantic_catalog.clinvar_sample.load',
                 @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=15000;
            IF @result < 0 THROW 50001, 'Could not acquire the ClinVar sample loader lock', 1;
        """)


@lru_cache
def active_source() -> SqlSource:
    adapters = {"sqlite": lambda: SQLiteSource(config.SOURCE_DB, config.PROFILE, cache_dir=config.DATA_DIR),
                "azure-sql": lambda: AzureSqlSource(config.PROFILE, config.SOURCE_SCHEMA, cache_dir=config.DATA_DIR)}
    if config.VENDOR not in adapters:
        raise ValueError(f"Unsupported CATALOG_SOURCE {config.VENDOR!r}. Choose sqlite or azure-sql.")
    return adapters[config.VENDOR]()
