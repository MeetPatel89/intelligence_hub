"""Connections to where the app keeps its own state.

A `Database` is one SQLite file, or one schema of a PostgreSQL or Azure SQL database. Statements are SQLAlchemy
Core expressions over the tables of `storage.tables`, so one statement runs on all three. What the three do
differently is here and nowhere else: taking the one-writer lock, reading from one snapshot, writing a row that
may already exist, and waiting a bounded time for a lock.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
import sqlite3
import threading
import zlib

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateIndex, CreateTable, DropTable

from .. import scratch
from .settings import StoreSettings, _postgres_url

# Rows written by one statement: under the 500-parameter rule for the widest table written in bulk (8 columns).
BATCH_PARAMETERS = 480


class TooLong(ValueError):
    """A key is longer than the store can index."""


class LockTimeout(Exception):
    """A lock was not granted in the time allowed. The caller decides whether that loses anything."""


class Record(tuple):
    """A row read by position or by column name, as `sqlite3.Row` is: `row[0]`, `row["id"]`, `dict(row)`."""
    __slots__ = ()
    _names: tuple[str, ...] = ()
    _places: dict[str, int] = {}

    def __getitem__(self, key):
        return tuple.__getitem__(self, self._places[key] if isinstance(key, str) else key)

    def keys(self) -> tuple[str, ...]:
        return self._names

    def get(self, key: str, default=None):
        place = self._places.get(key)
        return default if place is None else tuple.__getitem__(self, place)


_record_types: dict[tuple[str, ...], type[Record]] = {}


def _record_type(names: tuple[str, ...]) -> type[Record]:
    found = _record_types.get(names)
    if found is None:
        found = type("Record", (Record,), {"__slots__": (), "_names": names,
                                           "_places": {name: place for place, name in enumerate(names)}})
        if len(_record_types) < 512:
            _record_types[names] = found
    return found


class Result:
    """What a statement gave: rows as `Record`s, read as a `sqlite3` cursor is, and what it changed."""

    def __init__(self, raw: sa.CursorResult):
        self.raw = raw
        self._row = _record_type(tuple(raw.keys())) if raw.returns_rows else None

    @property
    def rowcount(self) -> int:
        return self.raw.rowcount

    @property
    def inserted_primary_key(self):
        return self.raw.inserted_primary_key

    @property
    def lastrowid(self) -> int:
        """SQLite's rowid of the row a statement written as SQL text inserted."""
        return self.raw.lastrowid

    def fetchone(self) -> Record | None:
        row = self.raw.fetchone()
        return None if row is None else self._row(row)

    def fetchall(self) -> list[Record]:
        return [self._row(row) for row in self.raw.fetchall()]

    def __iter__(self) -> Iterator[Record]:
        return (self._row(row) for row in self.raw)


class Conn:
    """One connection in one transaction. Rows are `Record`s: `row["column"]`, `row[0]`, `dict(row)`."""

    def __init__(self, database: "Database", connection: sa.Connection, *, locked: bool = False):
        self.database, self.sa = database, connection
        # Whether this transaction holds the store's one-writer lock. A store that serialises its writers takes
        # it before the first statement that writes, as SQLite takes the file's.
        self._locked = locked or database.dialect == "sqlite" or not database.serial

    def execute(self, statement, parameters=None) -> Result:
        """Run a statement written as a SQLAlchemy Core expression. A string is the database's own SQL with
        `?` or `:name` parameters, which only a SQLite store runs: format migration, and tests of that file."""
        if isinstance(statement, str):
            return self.driver(statement, () if parameters is None else parameters)
        if not self._locked and getattr(statement, "is_dml", False):
            self._lock()
        return Result(self.sa.execute(statement, parameters) if parameters is not None else self.sa.execute(statement))

    def _lock(self) -> None:
        if not self._locked:
            self.database._write_lock(self.sa)
            self._locked = True

    def all(self, statement, parameters=None) -> list[Record]:
        return self.execute(statement, parameters).fetchall()

    def one(self, statement, parameters=None) -> Record | None:
        """The first row, or None."""
        result = self.execute(statement, parameters)
        row = result.raw.first()
        return None if row is None else result._row(row)

    def scalar(self, statement, parameters=None):
        """The first column of the first row, or None."""
        return self.execute(statement, parameters).raw.scalar()

    def column(self, statement, parameters=None) -> list:
        """The first column of every row."""
        return list(self.execute(statement, parameters).raw.scalars())

    def driver(self, sql: str, parameters=()) -> Result:
        """A statement in SQLite's own SQL, as written. Only a SQLite store runs one."""
        if self.database.dialect != "sqlite":
            raise TypeError("A statement written as SQL text runs on a SQLite store only. Write it as a "
                            "SQLAlchemy Core expression over storage.tables.")
        return Result(self.sa.exec_driver_sql(sql, parameters if isinstance(parameters, dict) else tuple(parameters)))

    def upsert(self, table: sa.Table, values: Mapping | Sequence[Mapping], *, keys: Sequence[str] | None = None) -> None:
        """Write each row, replacing the other columns of one with the same key (the primary key unless given).

        A replaced row keeps its place: where it comes in a list read newest first does not change."""
        rows = [dict(values)] if isinstance(values, Mapping) else [dict(v) for v in values]
        if not rows:
            return
        self._lock()
        keys = list(keys or (c.name for c in table.primary_key.columns))
        others = [name for name in rows[0] if name not in keys]
        size = max(1, BATCH_PARAMETERS // len(rows[0]))
        if self.database.dialect == "mssql":
            statement = sa.text(self.database.merge_sql(table, list(rows[0]), keys, others))
            # One MERGE prepared once and sent with an array of rows, not a round trip for each row.
            for start in range(0, len(rows), 500):
                batch = [{f"p{i}": row[name] for i, name in enumerate(rows[0])} for row in rows[start:start + 500]]
                try:
                    self.sa.execute(statement, batch)
                except sa.exc.IntegrityError:
                    # Another writer added one of these rows between this statement's read and its write.
                    # The row is there now, so the same statement replaces it.
                    self.sa.execute(statement, batch)
            return
        insert = (sqlite if self.database.dialect == "sqlite" else postgresql).insert
        for start in range(0, len(rows), size):
            statement = insert(table).values(rows[start:start + size])
            statement = (statement.on_conflict_do_update(index_elements=keys, set_={n: statement.excluded[n] for n in others})
                         if others else statement.on_conflict_do_nothing(index_elements=keys))
            self.sa.execute(statement)

    def insert(self, table: sa.Table, rows: Sequence[Mapping]) -> None:
        """Add rows, in statements of a bounded number of parameters."""
        rows = [dict(row) for row in rows]
        if not rows:
            return
        self._lock()
        size = max(1, BATCH_PARAMETERS // len(rows[0]))
        for start in range(0, len(rows), size):
            self.sa.execute(table.insert().values(rows[start:start + size]))

    def insert_new(self, table: sa.Table, values: Mapping, *, keys: Sequence[str] | None = None) -> bool:
        """Write the row unless one with its key exists. Returns whether it was written."""
        keys = list(keys or (c.name for c in table.primary_key.columns))
        self._lock()
        if self.database.dialect == "mssql":
            match = sa.and_(*(table.c[k] == values[k] for k in keys))
            select = sa.select(*(sa.literal(values[name], table.c[name].type) for name in values)).where(
                ~sa.exists().where(match))
            try:
                return self.sa.execute(table.insert().from_select(list(values), select)).rowcount == 1
            except sa.exc.IntegrityError:
                return False  # another writer added it between this statement's read and its write
        insert = (sqlite if self.database.dialect == "sqlite" else postgresql).insert
        return self.sa.execute(insert(table).values(dict(values)).on_conflict_do_nothing(index_elements=keys)).rowcount == 1


class Held:
    """A store written in many small steps by one owner, such as the schema snapshot during discovery.

    On SQLite it keeps one connection open between uses, since closing the last connection of a file in WAL
    mode checkpoints the log, and lets one thread use it at a time. On a server each use takes a pooled
    connection, as any other does."""

    def __init__(self, database: "Database"):
        self.database = database
        self._lock = threading.Lock()
        self._raw: sa.Connection | None = None

    @contextmanager
    def connect(self) -> Iterator[Conn]:
        if self.database.dialect != "sqlite":
            with self.database.connect() as conn:
                yield conn
            return
        with self._lock:
            if self._raw is None:
                self._raw = self.database.engine.connect()
            try:
                yield Conn(self.database, self._raw)
                self._raw.commit()
            except BaseException:
                self._raw.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            if self._raw is not None:
                self._raw.close()
                self._raw = None


# Where a pooled connection keeps the lock wait its session was last told (`Database._bound_waits`).
_WAIT = "ihub_lock_wait_ms"


class Database:
    """One place the app keeps state. `name` tells the stores of one server apart when they take a lock."""

    def __init__(self, engine: sa.Engine, *, schema: str | None = None, name: str = "catalog",
                 lock_timeout_s: float = 5.0, path: Path | None = None, serial: bool = False):
        self.dialect = engine.dialect.name  # sqlite, postgresql or mssql
        # Whether every writer waits for the store's lock, as writers of one SQLite file do. Without it only
        # `connect(write=True)` does, and other writes rely on each statement being whole.
        self.serial = serial
        self.schema = schema
        self.name = name
        self.lock_timeout_s = lock_timeout_s
        self.path = path  # the file, on SQLite
        # `rowcount` is kept for every statement: without this an INSERT that also returns its row's defaults
        # reports -1 on PostgreSQL.
        options = {"preserve_rowcount": True, **({"schema_translate_map": {None: schema}} if schema else {})}
        self.engine = engine.execution_options(**options)
        self._ready: set[tuple[str, int]] = set()
        self._ready_lock = threading.Lock()

    # ------------------------------------------------------------ connections

    @contextmanager
    def connect(self, *, write: bool = False, snapshot: bool = False) -> Iterator[Conn]:
        """A connection whose work commits when the block ends and rolls back when it raises.

        `write` waits for the store's one-writer lock first, so what the block reads is still true when it
        writes. `snapshot` makes every read of the block see the same committed state."""
        options = {}
        if snapshot and self.dialect != "sqlite":
            options["isolation_level"] = "REPEATABLE READ" if self.dialect == "postgresql" else "SNAPSHOT"
        with self.engine.connect() as raw:
            connection = raw.execution_options(**options) if options else raw
            conn = Conn(self, connection, locked=write)
            try:
                self._bound_waits(connection)
                if write:
                    self._write_lock(connection)
                elif snapshot and self.dialect == "sqlite":
                    connection.exec_driver_sql("BEGIN")
                yield conn
                connection.commit()
            except sa.exc.DBAPIError as exc:
                connection.rollback()
                if self.timed_out(exc):
                    raise LockTimeout(str(exc.orig)) from exc
                raise
            except BaseException:
                connection.rollback()
                raise

    @contextmanager
    def first_start(self, wait_s: float = 120.0) -> Iterator[None]:
        """Hold this store for the one server that is making it, across as many transactions as that takes.

        The one-writer lock lasts a transaction. Making a store that does not exist takes many: its tables,
        then whatever is published into them. Several servers starting together on such a store would each
        do all of it, one emptying what another is in the middle of writing. This lock is held on a
        connection of its own until the block ends; another server waits for it up to `wait_s`, and then
        finds the store made. One process owns a SQLite store's files, so nothing is held there."""
        if self.dialect == "sqlite":
            yield
            return
        resource = f"ihub:{self.schema}:{self.name}:first-start"
        with self.engine.connect() as connection:
            try:
                if self.dialect == "postgresql":
                    # For this transaction only: the session's own wait is the short one of a request.
                    connection.exec_driver_sql(f"SET LOCAL lock_timeout = {int(wait_s * 1000)}")
                    connection.execute(sa.text("SELECT pg_advisory_xact_lock(:key)"),
                                       {"key": zlib.crc32(resource.encode())})
                else:
                    granted = connection.execute(sa.text(
                        "SET NOCOUNT ON; DECLARE @granted INT; EXEC @granted = sp_getapplock @Resource = :name, "
                        "@LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = :wait; SELECT @granted"),
                        {"name": resource, "wait": int(wait_s * 1000)}).scalar()
                    if granted is None or granted < 0:
                        raise LockTimeout(f"Another server has been making the {self.name} store for {wait_s:g} s.")
            except sa.exc.DBAPIError as exc:
                connection.rollback()
                if self.timed_out(exc):
                    raise LockTimeout(f"Another server has been making the {self.name} store for {wait_s:g} s.") from exc
                raise
            except BaseException:
                connection.rollback()
                raise
            try:
                yield
            finally:
                connection.rollback()  # ends the transaction, and the lock with it

    def _bound_waits(self, connection: sa.Connection) -> None:
        """No statement of this connection waits longer than `lock_timeout_s` for a lock.

        The wait is a setting of the database session, so a pooled connection is told once, and again only
        when a store with another wait used it since: a read is then its own statements and no more. On
        PostgreSQL a setting made in a transaction is undone when the transaction rolls back, so it is
        committed on its own before the caller's work begins."""
        if self.dialect == "sqlite":
            return
        milliseconds = int(self.lock_timeout_s * 1000)
        if connection.info.get(_WAIT) == milliseconds:
            return
        connection.info.pop(_WAIT, None)
        if self.dialect == "postgresql":
            connection.exec_driver_sql(f"SET lock_timeout = {milliseconds}")
            connection.commit()
        else:
            connection.exec_driver_sql(f"SET LOCK_TIMEOUT {milliseconds}")
        connection.info[_WAIT] = milliseconds

    def _write_lock(self, connection: sa.Connection, name: str | None = None) -> None:
        """Wait for the store's one-writer lock, held until the transaction ends."""
        resource = f"ihub:{self.schema}:{name or self.name}"
        if self.dialect == "sqlite":
            # sqlite3 begins a transaction before the first write only; this takes the file's write lock now.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        elif self.dialect == "postgresql":
            connection.execute(sa.text("SELECT pg_advisory_xact_lock(:key)"), {"key": zlib.crc32(resource.encode())})
        else:
            granted = connection.execute(sa.text(
                "SET NOCOUNT ON; DECLARE @granted INT; EXEC @granted = sp_getapplock @Resource = :name, "
                "@LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = :wait; SELECT @granted"),
                {"name": resource, "wait": int(self.lock_timeout_s * 1000)}).scalar()
            if granted is None or granted < 0:
                raise LockTimeout(f"The {self.name} store is being written by another request.")

    def timed_out(self, exc: sa.exc.DBAPIError) -> bool:
        """Whether a statement failed because a lock was not granted in time."""
        text = str(exc.orig).lower()
        if self.dialect == "sqlite":
            return "database is locked" in text or "database table is locked" in text
        if self.dialect == "postgresql":
            return getattr(exc.orig, "sqlstate", None) in ("55P03", "57014") or "lock timeout" in text
        return "lock request time out" in text or "(1222)" in text

    # ------------------------------------------------------------ layout

    def create(self, metadata: sa.MetaData) -> None:
        """Create the schema, tables and indexes that are missing. What exists is left as it is."""
        with self.engine.connect() as connection:
            if self.dialect != "sqlite":
                self._bound_waits(connection)
                self._write_lock(connection, "layout")  # two servers starting at once create each thing once
            self._create(connection, metadata)
            connection.commit()

    def _create(self, connection: sa.Connection, metadata: sa.MetaData) -> None:
        quote = self.engine.dialect.identifier_preparer.quote
        tables, indexes = set(), {}
        if self.dialect == "postgresql":
            connection.exec_driver_sql(f"CREATE SCHEMA IF NOT EXISTS {quote(self.schema)}")
        elif self.dialect == "mssql":
            connection.execute(sa.text("IF SCHEMA_ID(:name) IS NULL EXEC(:make)"),
                               {"name": self.schema, "make": f"CREATE SCHEMA {quote(self.schema)}"})
            inspector = sa.inspect(connection)
            tables = set(inspector.get_table_names(schema=self.schema))
            indexes = {name: {i["name"] for i in inspector.get_indexes(name, schema=self.schema)} for name in tables}
        for table in metadata.sorted_tables:
            if self.dialect != "mssql":
                connection.execute(CreateTable(table, if_not_exists=True))
            elif table.name not in tables:
                connection.execute(CreateTable(table))
            for index in sorted(table.indexes, key=lambda i: i.name):
                if self.dialect == "sqlite" and "sqlite_columns" in index.info:
                    columns = ", ".join(quote(c) for c in index.info["sqlite_columns"])
                    if columns:
                        connection.exec_driver_sql(
                            f"CREATE INDEX IF NOT EXISTS {quote(index.name)} ON {quote(table.name)} ({columns})")
                elif self.dialect != "mssql":
                    connection.execute(CreateIndex(index, if_not_exists=True))
                elif index.name not in indexes.get(table.name, ()):
                    connection.execute(CreateIndex(index))

    def has(self, table: sa.Table) -> bool:
        """Whether the table has been created."""
        with self.engine.connect() as connection:
            return sa.inspect(connection).has_table(table.name, schema=self.schema)

    def problems(self) -> list[str]:
        """What the database must allow for these stores and does not, each with the statement that allows it."""
        if self.dialect != "mssql":
            return []
        with self.engine.connect() as connection:
            name, allowed = connection.execute(sa.text(
                "SELECT name, snapshot_isolation_state FROM sys.databases WHERE database_id = DB_ID()")).one()
        if allowed == 1:
            return []
        return [f"Snapshot isolation is off in database {name}, and a model is read in one committed state with "
                f"it. A database administrator runs: ALTER DATABASE [{name}] SET ALLOW_SNAPSHOT_ISOLATION ON"]

    @contextmanager
    def keeping_numbers(self, conn: Conn, table: sa.Table) -> Iterator[None]:
        """Rows written in the block keep the numbers they bring in the columns the database numbers, as a copy
        from another store needs. Afterwards the database numbers on from the highest."""
        numbered = [c for c in table.c if c.identity is not None or (c.primary_key and c.autoincrement is True)]
        if not numbered or self.dialect == "sqlite":
            yield  # SQLite takes the rowid it is given and numbers on from the highest by itself
        elif self.dialect == "mssql":
            name = self.qualified(table.name)
            conn.sa.exec_driver_sql(f"SET IDENTITY_INSERT {name} ON")
            try:
                yield
            finally:
                # The setting belongs to the pooled connection, so it is taken back even when the block failed.
                with suppress(sa.exc.DBAPIError):
                    conn.sa.exec_driver_sql(f"SET IDENTITY_INSERT {name} OFF")
        else:
            yield
            quote = self.engine.dialect.identifier_preparer.quote
            for column in numbered:
                highest = f"(SELECT MAX({quote(column.name)}) FROM {self.qualified(table.name)})"
                conn.sa.execute(sa.text(
                    f"SELECT setval(pg_get_serial_sequence(:name, :column), COALESCE({highest}, 1), "
                    f"{highest} IS NOT NULL)"), {"name": self.qualified(table.name), "column": column.name})

    def drop(self, tables: Sequence[sa.Table]) -> None:
        with self.engine.connect() as connection:
            for table in tables:
                connection.execute(DropTable(table, if_exists=True))
            connection.commit()

    @property
    def disposable(self) -> bool:
        """Whether this store was made to be thrown away (`scratch`): only such a store is emptied unasked."""
        if self.path is not None:
            return scratch.disposable_path(self.path)
        return scratch.disposable_schema(self.schema)

    def drop_schema(self) -> None:
        """Drop the schema and everything in it. Only a schema made for tests goes."""
        if not scratch.disposable_schema(self.schema):
            raise scratch.NotDisposable(f"Schema {self.schema!r} was not made for tests and is not dropped.")
        quote = self.engine.dialect.identifier_preparer.quote
        with self.engine.connect() as connection:
            if self.dialect == "postgresql":
                connection.exec_driver_sql(f"DROP SCHEMA IF EXISTS {quote(self.schema)} CASCADE")
            elif self.dialect == "mssql":
                self._drop_fulltext()
                names = connection.execute(sa.text(
                    "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID(:schema)"), {"schema": self.schema}).scalars().all()
                for name in names:  # their triggers go with them
                    connection.exec_driver_sql(f"DROP TABLE {quote(self.schema)}.{quote(name)}")
                connection.execute(sa.text("IF SCHEMA_ID(:name) IS NOT NULL EXEC(:drop)"),
                                   {"name": self.schema, "drop": f"DROP SCHEMA {quote(self.schema)}"})
            else:
                raise ValueError("A SQLite store has no schema to drop")
            connection.commit()

    @property
    def fulltext_catalog(self) -> str:
        """The SQL Server full-text catalog of this schema's word index. A database keeps its catalogs apart
        from its schemas, so the name carries the schema's."""
        return f"{self.schema}_search"

    def _drop_fulltext(self) -> None:
        """Drop this schema's full-text indexes and its catalog, which do not go with the schema. Full-text
        statements run outside a transaction."""
        quote = self.engine.dialect.identifier_preparer.quote
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            if not connection.execute(sa.text("SELECT CAST(FULLTEXTSERVICEPROPERTY('IsFullTextInstalled') AS INT)")).scalar():
                return
            names = connection.execute(sa.text(
                "SELECT t.name FROM sys.fulltext_indexes i JOIN sys.tables t ON t.object_id = i.object_id "
                "WHERE t.schema_id = SCHEMA_ID(:schema) ORDER BY t.name"), {"schema": self.schema}).scalars().all()
            for name in names:
                connection.exec_driver_sql(f"DROP FULLTEXT INDEX ON {quote(self.schema)}.{quote(name)}")
            if connection.execute(sa.text("SELECT 1 FROM sys.fulltext_catalogs WHERE name = :name"),
                                  {"name": self.fulltext_catalog}).first():
                connection.exec_driver_sql(f"DROP FULLTEXT CATALOG {quote(self.fulltext_catalog)}")

    def create_counters(self, counters: Mapping[str, Sequence[str]], meta: sa.Table) -> None:
        """Triggers that raise a counter row of `meta` by one for every row written to the tables it watches,
        whichever connection or process writes."""
        with self.engine.connect() as connection:
            if self.dialect != "sqlite":
                self._bound_waits(connection)
                self._write_lock(connection, "layout")
            for counter, tables in counters.items():
                for table in tables:
                    self._create_counter(connection, counter, table, meta.name)
            connection.commit()

    def _create_counter(self, connection: sa.Connection, counter: str, table: str, meta: str) -> None:
        if not counter.replace("_", "").isalnum():
            raise ValueError(f"{counter!r} is not a counter name")
        target, kept = self.qualified(table), self.qualified(meta)
        if self.dialect == "sqlite":
            for event in ("INSERT", "UPDATE", "DELETE"):
                connection.exec_driver_sql(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_{event.lower()}_revision AFTER {event} ON {table} BEGIN "
                    f"UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = '{counter}'; END")
        elif self.dialect == "postgresql":
            function = self.qualified("raise_revision")
            connection.exec_driver_sql(
                f"CREATE OR REPLACE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                f"DECLARE written BIGINT; BEGIN SELECT count(*) INTO written FROM changed; "
                f"IF written > 0 THEN UPDATE {kept} SET value = (CAST(value AS BIGINT) + written)::text "
                f"WHERE key = TG_ARGV[0]; END IF; RETURN NULL; END $$")
            for event, rows in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                name = f"{table}_{event.lower()}_revision"
                exists = connection.execute(sa.text(
                    "SELECT 1 FROM pg_trigger WHERE tgname = :name AND tgrelid = to_regclass(:target)"),
                    {"name": name, "target": target}).first()
                if not exists:
                    connection.exec_driver_sql(
                        f"CREATE TRIGGER {name} AFTER {event} ON {target} REFERENCING {rows} TABLE AS changed "
                        f"FOR EACH STATEMENT EXECUTE FUNCTION {function}('{counter}')")
        else:
            name = self.qualified(f"{table}_revision")
            if connection.execute(sa.text("SELECT OBJECT_ID(:name, 'TR')"), {"name": name}).scalar() is None:
                connection.exec_driver_sql(
                    f"CREATE TRIGGER {name} ON {target} AFTER INSERT, UPDATE, DELETE AS BEGIN SET NOCOUNT ON; "
                    f"DECLARE @written BIGINT = (SELECT COUNT_BIG(*) FROM inserted); "
                    f"IF @written = 0 SET @written = (SELECT COUNT_BIG(*) FROM deleted); "
                    f"IF @written > 0 UPDATE {kept} SET value = CAST(CAST(value AS BIGINT) + @written AS NVARCHAR(40)) "
                    f"WHERE [key] = N'{counter}'; END")

    def layout(self, store: str) -> int:
        """The layout version a store was created at; 0 when it has none yet."""
        from . import tables
        if self.dialect == "sqlite":
            with self.engine.connect() as connection:
                return connection.exec_driver_sql("PRAGMA user_version").scalar() or 0
        self.create(tables.VERSIONS)
        with self.engine.connect() as connection:
            found = connection.execute(sa.select(tables.store_versions.c.version).where(
                tables.store_versions.c.store == store)).scalar()
        return found or 0

    def set_layout(self, store: str, version: int) -> None:
        from . import tables
        with self.connect() as conn:
            if self.dialect == "sqlite":
                conn.driver(f"PRAGMA user_version={int(version)}")
            else:
                conn.upsert(tables.store_versions, {"store": store, "version": version})

    def ready(self, metadata: sa.MetaData, store: str, version: int, *, replace: Sequence[sa.Table] = ()) -> None:
        """Make sure a store that creates itself on first use is there, at this layout. Checked once for a
        database, and again when a SQLite file has gone. `replace` is the tables of a cache: at another
        layout version they are dropped and made again, where other stores keep what they hold."""
        key = (store, version)
        with self._ready_lock:
            if key in self._ready and (self.path is None or self.path.exists()):
                return
            found = self.layout(store)
            if found and found != version and replace:
                self.drop(replace)
            self.create(metadata)
            if found != version:
                self.set_layout(store, version)
            self._ready.add(key)

    # ------------------------------------------------------------ what differs by database

    def merge_sql(self, table: sa.Table, columns: list[str], keys: list[str], others: list[str]) -> str:
        """A T-SQL MERGE that writes one row by key, the values bound as :p0, :p1 … in `columns` order.

        It takes no serializable lock (`HOLDLOCK`), which is what makes a MERGE safe against a second writer of
        the same new key: with it, writers of different rows deadlocked on the key ranges of these tables, and
        of 100 run records written by four threads 66 were lost. The caller repeats the statement when it
        fails on a key that has just appeared (`Conn.upsert`)."""
        quote = self.engine.dialect.identifier_preparer.quote
        target = f"{quote(self.schema)}.{quote(table.name)}" if self.schema else quote(table.name)
        source = ", ".join(f":p{i}" for i in range(len(columns)))
        named = ", ".join(quote(c) for c in columns)
        on = " AND ".join(f"t.{quote(k)} = s.{quote(k)}" for k in keys)
        update = (" WHEN MATCHED THEN UPDATE SET " + ", ".join(f"{quote(c)} = s.{quote(c)}" for c in others)) if others else ""
        return (f"MERGE {target} AS t USING (VALUES ({source})) AS s ({named}) ON {on}{update} "
                f"WHEN NOT MATCHED THEN INSERT ({named}) VALUES ({', '.join('s.' + quote(c) for c in columns)});")

    def holding(self, column, text: str):
        """The clause that `column` holds `text` somewhere, letters matching whatever their case, on every
        database. `LIKE` reads `%` and `_` as patterns, and on SQL Server `[` too: each is matched as written."""
        special = "\\%_[" if self.dialect == "mssql" else "\\%_"
        pattern = "".join("\\" + ch if ch in special else ch for ch in text.lower())
        return sa.func.lower(column).like(f"%{pattern}%", escape="\\")

    def json_text(self, column, key: str):
        """The text at a top-level key of a JSON document kept as text, or NULL when the text is not JSON."""
        if self.dialect == "sqlite":
            return sa.case((sa.func.json_valid(column) == 1, sa.func.json_extract(column, f"$.{key}")), else_=None)
        if self.dialect == "postgresql":
            return sa.case((column.op("~")(r"^\s*\{"), sa.cast(column, postgresql.JSONB).op("->>")(key)), else_=None)
        return sa.case((sa.func.isjson(column) == 1, sa.func.json_value(column, f"$.{key}")), else_=None)

    def json_items(self, table: sa.Table, column: str) -> dict[str, str]:
        """SQL text for reading each item of a JSON array that a text column holds, since the three databases
        share no syntax for it. `source` is a FROM clause with the table as `t` and an item as `item`, `place`
        the item's position, `value` its JSON text, and `text` a template for a top-level text value of the
        item, to format with the key."""
        name = self.qualified(table.name)
        if self.dialect == "sqlite":
            return {"source": f"{name} AS t, json_each(t.{column}) AS item", "place": "item.key",
                    "value": "item.value", "text": "json_extract(item.value, '$.{}')"}
        if self.dialect == "postgresql":
            return {"source": f"{name} AS t CROSS JOIN LATERAL jsonb_array_elements(CAST(t.{column} AS jsonb)) "
                              "WITH ORDINALITY AS item(value, place)",
                    "place": "item.place", "value": "CAST(item.value AS text)", "text": "item.value ->> '{}'"}
        return {"source": f"{name} AS t CROSS APPLY OPENJSON(t.{column}) AS item",
                "place": "CAST(item.[key] AS INT)", "value": "item.value", "text": "JSON_VALUE(item.value, '$.{}')"}

    def qualified(self, name: str) -> str:
        """A table or trigger name as raw SQL of this database writes it, in the store's schema."""
        quote = self.engine.dialect.identifier_preparer.quote
        return f"{quote(self.schema)}.{quote(name)}" if self.schema else quote(name)


# ---------------------------------------------------------------- engines

def sqlite_engine(path: Path | str, *, timeout_s: float = 5.0, wal: bool = False) -> sa.Engine:
    """An engine on one SQLite file, a new connection each time as the stores always opened one.

    The driver keeps its own transaction handling: a transaction begins before the first write, so a block of
    reads holds no lock between its statements. `wal` keeps readers and the writer out of each other's way. An
    error names its statement and never the parameters, which a log would repeat."""
    path = Path(path)
    scratch.require_test_path(path, "the store file")

    def connect():
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=timeout_s, check_same_thread=False)
        if wal:
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    return sa.create_engine("sqlite://", creator=connect, poolclass=NullPool, hide_parameters=True)


def server_engine(settings: StoreSettings) -> sa.Engine:
    """A pooled engine on the PostgreSQL or Azure SQL database the settings name. Parameters are never logged."""
    scratch.require_test_schema(settings.schema)
    if settings.kind == "postgresql":
        try:
            import psycopg  # noqa: F401
        except ImportError as exc:
            raise ValueError("Install the PostgreSQL driver with uv sync --package catalog-app --extra postgres.") from exc
        return sa.create_engine(_postgres_url(settings.dsn), hide_parameters=True, pool_pre_ping=True,
                                pool_recycle=1800, connect_args={"connect_timeout": 10})
    if settings.kind != "azure-sql":
        raise ValueError(f"{settings.kind} is not a server store")
    from .. import azure_auth
    pyodbc = azure_auth.odbc()
    credential = None
    if settings.azure_auth == "dsn":
        dsn = settings.dsn
    else:
        dsn = azure_auth.connection_string(settings.azure_server, settings.azure_database)
        credential = azure_auth.credential(settings.azure_auth)
        pyodbc.pooling = False  # SQLAlchemy pools: driver pooling can reuse a connection across identities.
    url = sa.URL.create("mssql+pyodbc", query={"odbc_connect": dsn})
    engine = sa.create_engine(url, hide_parameters=True, connect_args={"timeout": 10}, pool_pre_ping=True,
                              pool_recycle=3000, fast_executemany=True)

    @sa.event.listens_for(engine, "handle_error")
    def too_long(context):
        # SQL Server indexes at most 1,700 bytes, so a key column holds KEY_CHARS characters and refuses more
        # (errors 2628 and 8152). Say which limit was met instead of failing as a database error.
        if any(f"({number})" in str(context.original_exception) for number in (2628, 8152)):
            raise TooLong("A name, id or reference is too long for an Azure SQL store, which keeps at most "
                          "400 characters of one.") from context.original_exception

    if credential is not None:
        from ..azure_auth import token_attributes

        @sa.event.listens_for(engine, "do_connect")
        def add_token(dialect, connection_record, connection_args, connection_params):
            # A current token for every new physical connection, also after the first one expires.
            connection_params["attrs_before"] = token_attributes(credential, auth=settings.azure_auth)
    return engine
