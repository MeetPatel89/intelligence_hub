"""Lossless, scoped SQL evidence. Qualification is used for binding only."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import TokenType

from .. import config
from ..sources import QueryRejected, SqlSource, read_tree
from .contracts import Contract


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


class SqlScope(Contract):
    id: int
    parent: int | None
    sources: dict[str, str | int]
    columns: list[str]
    outputs: list[str]


class Analysis(Contract):
    version: Literal[1] = 1
    dialect: Literal["tsql", "sqlite"]
    parser: str = sqlglot.__version__
    statement: str = ""
    ast: list[dict] = []
    scopes: list[SqlScope] = []
    tables: list[str] = []
    errors: list[str] = []
    restrictions: list[str] = []


# This is an admission policy for exact, reviewed recipes. Parsing alone never
# authorizes execution. Engine credentials and source limits apply on every read.
READ_NODES = frozenset("""
select from table identifier tablealias column star alias subquery join where and or not
eq neq gt gte lt lte in is between like exists case if literal null boolean paren distinct
count sum avg min max group having order ordered limit offset add sub mul div neg
with cte union intersect except window rownumber partition tuple
""".split())


def parsed(sql: str, dialect: str):
    if len(sql) > 64_000:
        raise QueryRejected("SQL exceeds the 64,000 character limit")
    tree = read_tree(sql, dialect)
    if sum(1 for _ in tree.walk()) > 4000:
        raise QueryRejected("Query exceeds the analysis node limit")
    return tree


def physical_tables(tree) -> list[exp.Table]:
    return [origin for scope in traverse_scope(tree) for _, origin in scope.selected_sources.values()
            if isinstance(origin, exp.Table)]


def inspect_query(sql: str, dialect: str, source: SqlSource, metadata: list[dict]) -> Analysis:
    analysis = Analysis(dialect=dialect)
    try:
        tree = parsed(sql, dialect)
        analysis.statement = tree.key
        analysis.ast = tree.dump()
        if sqlglot.tokenize(sql, read=dialect)[0].token_type == TokenType.FROM:
            analysis.restrictions.append("Supply the SELECT projection before executing this FROM fragment")
        tables = physical_tables(tree)
        analysis.tables = sorted({table.name for table in tables})
        allowed = {s.casefold() for s in (source.schema, "main" if source.dialect == "sqlite" else None)
                   if s}
        if source.profile == "local":
            allowed.add(config.SOURCE_SCHEMA.casefold())
        if source.profile == "licensing":
            allowed.add("dbo")  # The licensing SQLite adapter maps this sample schema.
        for table in tables:
            if not isinstance(table.this, exp.Identifier) or table.catalog or (table.db and table.db.casefold() not in allowed):
                raise QueryRejected("Reference is outside the configured connection and schema")
        if any(col.catalog or col.db for col in tree.find_all(exp.Column)):
            raise QueryRejected("Use a local table alias for qualified column references")
        by_name = {t["name"].casefold(): t for t in metadata}
        if len(by_name) != len(metadata):
            raise QueryRejected("Asset names differ only in case. An explicit case-sensitive binding is required.")
        for name in analysis.tables:
            columns = by_name.get(name.casefold(), {}).get("columns", [])
            if len(columns) != len({c["name"].casefold() for c in columns}):
                raise QueryRejected("Column names differ only in case. An explicit case-sensitive binding is required.")
        missing = [name for name in analysis.tables if name.casefold() not in by_name]
        if missing:
            raise QueryRejected("Undiscovered source assets: " + ", ".join(missing))
        if not tables:
            analysis.restrictions.append("A governed recipe requires at least one discovered source asset")
        operators = sorted({node.key for node in tree.walk()} - READ_NODES)
        if operators:
            analysis.restrictions.append("Execution policy does not support: " + ", ".join(operators))
        for table in tables:
            table.set("db", None)
        # Unknown engine-specific types need not be coerced to bind column names.
        schema = {t["name"]: {c["name"]: "UNKNOWN" for c in t["columns"]} for t in metadata}
        bound = qualify(tree.copy(), dialect=dialect, schema=schema, expand_stars=True,
                        quote_identifiers=False, identify=False)
        scopes = list(traverse_scope(bound))
        for i, scope in enumerate(scopes):
            analysis.scopes.append(SqlScope(
                id=i, parent=scopes.index(scope.parent) if scope.parent in scopes else None,
                sources={alias: name.name if isinstance(name, exp.Table) else scopes.index(name)
                         for alias, (_, name) in scope.selected_sources.items()},
                columns=[column.sql(dialect=dialect) for column in scope.columns],
                outputs=scope.expression.named_selects,
            ))
    except (ValueError, sqlglot.errors.SqlglotError, RecursionError) as exc:
        analysis.errors.append(str(exc).splitlines()[0][:480] or "Query exceeds parser limits")
        if not analysis.statement and len(sql) <= 64_000:
            try:
                statements = sqlglot.parse(sql, read=dialect)
                analysis.statement = ", ".join(s.key for s in statements if s)
            except (ValueError, sqlglot.errors.SqlglotError, RecursionError):
                pass
    return analysis
