"""SQL source adapters. The authoring store is independent of the active source."""

from __future__ import annotations

from contextlib import contextmanager
import copy
from functools import cached_property, lru_cache
import hashlib
import math
import os
from pathlib import Path
import re
import sqlite3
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

from . import config, tracing

DEFAULT_MAX_ROWS = 1000
DEFAULT_TIMEOUT_S = 5.0
ROW_COUNT_BUDGET_S = 2.0  # shared by every exact count when a source keeps no row statistics
SAMPLE_SCHEMA = "clinvar_sample"


class QueryRejected(ValueError):
    pass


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

    def discover(self):
        """Physical tables of the source schema with their columns and keys. Reads metadata only: no rows are
        counted, so callers that only need names or columns stay cheap on large databases."""
        return self._discover(None)

    def metadata(self, names: set[str]):
        """Inspect only named tables or views, without reading source records."""
        return self._discover({n.casefold() for n in names}) if names else []

    def row_counts(self) -> dict[str, int]:
        """Rows per physical table of the source schema. A table left out has no known count.
        `row_counts_estimated` says whether the numbers come from engine statistics."""
        return {}

    def foreign_keys(self) -> list[dict]:
        """Declared foreign key constraints between tables of the source schema, one entry per constraint.

        `discover` lists the same keys flattened to column pairs; here a composite key stays one entry, with its
        columns in constraint order. Keys that refer to a table in another schema are left out. `unique` says the
        table holds each key value at most once: the key columns include its primary key, a unique constraint or an
        unfiltered unique index."""
        with self.reader.connect() as conn:
            self.prepare_read(conn, DEFAULT_TIMEOUT_S)
            ins = sa.inspect(conn)
            reflected = ins.get_multi_foreign_keys(schema=self.schema)
            unique = self._unique_keys(ins) if reflected else {}
        local = {"", (self.schema or "").casefold()}
        out = []
        for (_, table), fks in reflected.items():
            for fk in fks:
                columns = list(fk["constrained_columns"])
                if not columns or len(columns) != len(fk["referred_columns"]) or \
                        (fk.get("referred_schema") or "").casefold() not in local:
                    continue
                held = {c.casefold() for c in columns}
                out.append({"name": fk.get("name") or "", "table": table, "columns": columns,
                            "ref_table": fk["referred_table"], "ref_columns": list(fk["referred_columns"]),
                            "unique": any(key <= held for key in unique.get(table, ()))})
        return sorted(out, key=lambda k: (k["table"], k["ref_table"], k["columns"], k["name"]))

    def _unique_keys(self, ins) -> dict[str, list[frozenset[str]]]:
        """Column sets each table declares unique, casefolded: its primary key, unique constraints and unfiltered
        unique indexes. SQL Server reports unique constraints as unique indexes only."""
        keys: dict[str, list[frozenset[str]]] = {}

        def add(table, columns):
            if columns and all(columns):
                keys.setdefault(table, []).append(frozenset(c.casefold() for c in columns))

        for (_, table), pk in ins.get_multi_pk_constraint(schema=self.schema).items():
            add(table, pk.get("constrained_columns"))
        try:
            for (_, table), constraints in ins.get_multi_unique_constraints(schema=self.schema).items():
                for uc in constraints:
                    add(table, uc["column_names"])
        except NotImplementedError:
            pass
        for (_, table), indexes in ins.get_multi_indexes(schema=self.schema).items():
            for ix in indexes:
                filtered = any(k.endswith("_where") and v is not None for k, v in (ix.get("dialect_options") or {}).items())
                if ix.get("unique") and not filtered:
                    add(table, ix["column_names"])
        return keys

    def _discover(self, names: set[str] | None):
        with self.reader.connect() as conn:
            self.prepare_read(conn, DEFAULT_TIMEOUT_S)
            ins = sa.inspect(conn)
            tables = []
            physical = set(ins.get_table_names(schema=self.schema))
            views = set(ins.get_view_names(schema=self.schema)) if names is not None else set()
            source_id = ""
            if names is not None:
                if self.dialect == "sqlite":
                    location = str(self.path.resolve())
                else:
                    server, database = conn.exec_driver_sql("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").one()
                    location = f"{server}/{database}/{self.schema}"
                source_id = hashlib.sha256(location.encode()).hexdigest()
            wanted = sorted(n for n in physical | views if names is None or n.casefold() in names)
            if not wanted:
                return []
            # One catalog query per kind of metadata for the whole schema, not three per table. Dialects without
            # a batched implementation (SQLite) fall back to their own per-table loop.
            scope = dict(schema=self.schema, filter_names=wanted,
                         kind=ObjectKind.ANY if views else ObjectKind.TABLE)
            columns = {t: v for (_, t), v in ins.get_multi_columns(**scope).items()}
            pks = {t: v for (_, t), v in ins.get_multi_pk_constraint(**scope).items()}
            references = {t: v for (_, t), v in ins.get_multi_foreign_keys(**scope).items()}
            for name in wanted:
                cols = columns.get(name, [])
                pk = (pks.get(name) or {}).get("constrained_columns") or []
                fks = references.get(name, [])
                tables.append({"name": name,
                               "columns": [{"name": c["name"], "type": str(c["type"]), "nullable": c["nullable"],
                                            "pk": c["name"] in pk} for c in cols],
                               "foreign_keys": [{"column": a, "ref_table": fk["referred_table"], "ref_column": b}
                                                for fk in fks for a, b in zip(fk["constrained_columns"], fk["referred_columns"])]})
                if names is not None:
                    tables[-1].update(source_id=source_id, asset_type="view" if name in views else "table")
            return tables


class SQLiteSource(SqlSource):
    vendor = dialect = "sqlite"

    def __init__(self, path: Path, profile="clinvar"):
        self.path, self.profile = path, profile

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
        return sa.create_engine("sqlite://", creator=connect, poolclass=NullPool)

    def prepare_read(self, conn, timeout_s):
        deadline = time.monotonic() + timeout_s
        conn.connection.driver_connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)

    def row_counts(self) -> dict[str, int]:
        """Exact counts: SQLite keeps no row statistics unless ANALYZE has run. All tables share one short
        budget; once it is spent the remaining tables are left out rather than failing the caller."""
        counts: dict[str, int] = {}
        deadline = time.monotonic() + ROW_COUNT_BUDGET_S
        with self.reader.connect() as conn:
            self.prepare_read(conn, ROW_COUNT_BUDGET_S)
            try:
                for name in sorted(sa.inspect(conn).get_table_names(schema=self.schema)):
                    # COUNT(*) is one b-tree walk the progress handler cannot interrupt, so check between tables.
                    if time.monotonic() > deadline:
                        break
                    counts[name] = conn.scalar(sa.select(sa.func.count()).select_from(sa.table(name, schema=self.schema)))
            except sa.exc.OperationalError as exc:
                if "interrupted" not in str(exc.orig):
                    raise
        return counts

    def lock_load(self, conn):
        # sqlite3's legacy transaction mode otherwise commits DDL before the inserts.
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class AzureSqlSource(SqlSource):
    vendor, dialect, schema, profile = "azure-sql", "tsql", SAMPLE_SCHEMA, "clinvar"

    def __init__(self, profile="clinvar", schema=SAMPLE_SCHEMA):
        self.profile, self.schema = profile, schema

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
        auth = os.environ.get("CATALOG_AZURE_AUTH", "dsn")
        if auth not in ("dsn", "cli", "browser"):
            raise ValueError("CATALOG_AZURE_AUTH must be browser, cli or dsn.")
        key = "CATALOG_LOAD_DSN" if write else "CATALOG_SOURCE_DSN"
        if auth in ("cli", "browser"):
            from .azure_auth import browser_credential, cli_connection_string, cli_credential, token_attributes
            dsn = cli_connection_string()
            credential = browser_credential() if auth == "browser" else cli_credential()
        else:
            dsn = os.environ.get(key)
        if not dsn:
            raise ValueError(f"Set {key} to an ODBC connection string for the target database")
        url = sa.URL.create("mssql+pyodbc", query={"odbc_connect": dsn})
        try:
            import pyodbc
            if auth in ("cli", "browser"):
                # Let SQLAlchemy own pooling. Driver-level pooling can reuse an
                # authenticated connection across identities on Linux/macOS.
                pyodbc.pooling = False
            engine = sa.create_engine(url, hide_parameters=True, connect_args={"timeout": 10},
                                      pool_pre_ping=True, pool_recycle=3000)
        except ImportError as exc:
            raise ValueError("Install the Azure SQL driver with uv sync --package catalog-app --extra azure-sql") from exc
        if auth in ("cli", "browser"):
            @sa.event.listens_for(engine, "do_connect")
            def add_token(dialect, connection_record, connection_args, connection_params):
                # Obtain a current token for every new physical connection,
                # including reconnections after the original token expires.
                connection_params["attrs_before"] = token_attributes(credential, auth=auth)
        return engine

    def prepare_read(self, conn, timeout_s):
        conn.connection.driver_connection.timeout = math.ceil(timeout_s)

    def discover(self):
        # Cache schema reflection briefly so repeated requests do not re-reflect hundreds of tables.
        cached = getattr(self, "_discovered", None)
        if cached and time.monotonic() - cached[0] < 60.0:
            return copy.deepcopy(cached[1])
        tables = super().discover()
        self._discovered = (time.monotonic(), tables)
        return copy.deepcopy(tables)

    row_counts_estimated = True

    def row_counts(self) -> dict[str, int]:
        """Rows the engine records per table (heap or clustered index, summed over partitions), in one catalog
        query. sys.partitions needs no grant beyond seeing the table; the figure can lag in-flight changes."""
        with self.reader.connect() as conn:
            self.prepare_read(conn, DEFAULT_TIMEOUT_S)
            rows = conn.exec_driver_sql(
                "SELECT t.name, SUM(p.rows) FROM sys.tables AS t "
                "JOIN sys.schemas AS s ON s.schema_id = t.schema_id "
                "JOIN sys.partitions AS p ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
                "WHERE s.name = ? GROUP BY t.name", (self.schema,)).all()
        return {name: int(n) for name, n in rows}

    def lock_load(self, conn):
        conn.exec_driver_sql("""
            DECLARE @result int;
            EXEC @result = sys.sp_getapplock @Resource='semantic_catalog.clinvar_sample.load',
                 @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=15000;
            IF @result < 0 THROW 50001, 'Could not acquire the ClinVar sample loader lock', 1;
        """)


@lru_cache
def active_source() -> SqlSource:
    adapters = {"sqlite": lambda: SQLiteSource(config.SOURCE_DB, config.PROFILE),
                "azure-sql": lambda: AzureSqlSource(config.PROFILE, config.SOURCE_SCHEMA)}
    if config.VENDOR not in adapters:
        raise ValueError(f"Unsupported CATALOG_SOURCE {config.VENDOR!r}. Choose sqlite or azure-sql.")
    return adapters[config.VENDOR]()
