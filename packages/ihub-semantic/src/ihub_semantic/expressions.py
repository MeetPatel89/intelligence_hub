"""Ossie expressions: parse, check against the portable subset, resolve names and render for a source.

Objects store expressions in the Apache Ossie shape::

    expression:
      sql: COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'T')   # portable, OSSIE_SQL_2026
      dialects:                                                              # optional per-dialect variants
        - {dialect: TSQL, expression: ...}

The portable text is parsed with sqlglot's Snowflake reader. Ossie's required function list (IFF,
DATEADD, DATEDIFF, ZEROIFNULL, TO_DATE, ...) follows Snowflake, and this reader maps the most of it to
typed sqlglot nodes that transpile to the source dialect. It also keeps Ossie's true division.

The checks follow the Ossie expression-language proposal: one scalar or aggregate expression, with no
SELECT, FROM, JOIN, WHERE, GROUP BY, subquery, CTE, alias or INTERVAL. A dialect variant is opaque to
Ossie and may use the source's own syntax, including subqueries; it still has to be one read-only
expression. sqlglot does not check function names, so a misspelt function surfaces when it executes.
"""

from __future__ import annotations

from collections.abc import Callable

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError, TokenError, UnsupportedError
from sqlglot.tokens import TokenType

OSSIE = "OSSIE_SQL_2026"
ANSI = "ANSI_SQL"
PORTABLE = (OSSIE, ANSI)
READ = "snowflake"

# sqlglot dialect name -> Ossie dialect token. Ossie's dialect registry is free-form; these follow it.
_TOKENS = {"tsql": "TSQL", "sqlite": "SQLITE", "postgres": "POSTGRES", "snowflake": "SNOWFLAKE",
           "bigquery": "BIGQUERY", "databricks": "DATABRICKS", "spark": "SPARK", "trino": "TRINO",
           "redshift": "REDSHIFT", "duckdb": "DUCKDB", "mysql": "MYSQL", "oracle": "ORACLE",
           "clickhouse": "CLICKHOUSE"}
_DIALECTS = {v: k for k, v in _TOKENS.items()}

FORBIDDEN: dict[type[exp.Expression], str] = {
    exp.Query: "a query (SELECT)",
    exp.Subquery: "a subquery",
    exp.Exists: "EXISTS",
    exp.Join: "a join",
    exp.From: "FROM",
    exp.Where: "WHERE",
    exp.Group: "GROUP BY",
    exp.Having: "HAVING",
    exp.With: "a CTE",
    exp.Alias: "an alias",
    exp.Interval: "INTERVAL (use DATEADD(part, amount, date))",
    exp.Placeholder: "a parameter placeholder",
}
STATEMENTS = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock)


class ExpressionError(ValueError):
    pass


def token(dialect: str | None) -> str:
    """Ossie dialect token for a sqlglot dialect name ("tsql" -> "TSQL")."""
    if not dialect:
        return OSSIE
    return _TOKENS.get(dialect.lower(), dialect.upper())


def sqlglot_dialect(dialect_token: str | None) -> str | None:
    """sqlglot reader for an Ossie dialect token. None reads generic ANSI-style SQL."""
    if not dialect_token or dialect_token == ANSI:
        return None
    if dialect_token == OSSIE:
        return READ
    return _DIALECTS.get(dialect_token.upper(), dialect_token.lower())


def parse(text: str, dialect: str | None = OSSIE) -> exp.Expression:
    """Parse one expression. `dialect` is an Ossie token; the default is the portable language."""
    if not isinstance(text, str) or not text.strip():
        raise ExpressionError("Expression is empty")
    try:
        nodes = sqlglot.parse(text, read=sqlglot_dialect(dialect), error_level=ErrorLevel.RAISE)
    except (ParseError, TokenError) as e:
        raise ExpressionError(f"Cannot parse expression: {str(e).splitlines()[0]}") from e
    except ValueError as e:  # unknown dialect
        raise ExpressionError(str(e)) from e
    if len(nodes) != 1 or nodes[0] is None:
        raise ExpressionError("Write exactly one expression")
    return nodes[0]


def problems(node: exp.Expression, portable: bool = True) -> list[str]:
    """What keeps a parsed expression out of the Ossie subset (portable) or out of any expression slot."""
    found = []
    if isinstance(node, STATEMENTS) or node.find(*STATEMENTS):
        return ["Only read-only expressions are allowed"]
    # A parenthesised scalar subquery is one expression; a bare SELECT is a query.
    if isinstance(node, exp.Alias) or (isinstance(node, exp.Query) and not isinstance(node, exp.Subquery)):
        return ["Write a single expression, not a query or an alias"]
    for n in node.walk():
        if isinstance(n, exp.In) and not n.expressions and not n.args.get("query"):
            found.append("IN needs at least one value")
        elif isinstance(n, exp.Distinct) and not n.expressions:
            found.append("DISTINCT needs an argument")
        elif isinstance(n, exp.Distinct) and len(n.expressions) > 1 and isinstance(n.parent, exp.AggFunc):
            found.append("DISTINCT over several fields does not run on SQL Server or SQLite: count the rows of a "
                         "dataset whose rows are distinct combinations of those fields")
        elif isinstance(n, exp.Star) and not isinstance(n.parent, exp.Count):
            found.append("* is only allowed in COUNT(*)")
        elif portable and not (isinstance(n, exp.Where) and isinstance(n.parent, exp.Filter)):
            for kind, what in FORBIDDEN.items():
                if isinstance(n, kind):
                    found.append(f"Portable expressions cannot contain {what}")
                    break
    return list(dict.fromkeys(found))


def validate(text: str, dialect: str | None = OSSIE) -> exp.Expression:
    node = parse(text, dialect)
    issues = problems(node, portable=dialect in (None, OSSIE))
    if issues:
        raise ExpressionError("; ".join(issues))
    return node


def validate_expression(expression: dict) -> list[str]:
    """Errors in an Ossie expression object {sql?, dialects?}."""
    if not isinstance(expression, dict) or not (expression.get("sql") or expression.get("dialects")):
        return ["An expression needs `sql` or at least one dialect variant"]
    errors = []
    if expression.get("sql"):
        try:
            validate(expression["sql"])
        except ExpressionError as e:
            errors.append(f"sql: {e}")
    seen = set()
    for v in expression.get("dialects") or []:
        if v["dialect"] in seen:
            errors.append(f"Dialect {v['dialect']} is listed twice")
        seen.add(v["dialect"])
        try:
            validate(v["expression"], v["dialect"])
        except ExpressionError as e:
            errors.append(f"{v['dialect']}: {e}")
    return errors


def columns(node: exp.Expression) -> list[tuple[str | None, str]]:
    """Referenced names as (qualifier, name): `dataset.field` -> ("dataset", "field"), `x` -> (None, "x")."""
    out = []
    for c in node.find_all(exp.Column):
        if isinstance(c.parent, exp.Dot):
            continue
        out.append((c.table or None, c.name))
    return list(dict.fromkeys(out))


def is_aggregate(node: exp.Expression) -> bool:
    """True when the expression aggregates rows outside any window."""
    for agg in node.find_all(exp.AggFunc):
        if not agg.find_ancestor(exp.Window):
            return True
    return False


def choose(expression: dict, target: str | None) -> tuple[str, str]:
    """(text, Ossie dialect token) to use for a target sqlglot dialect.

    A variant written for the target wins, then the portable `sql`, then an OSSIE_SQL_2026 or ANSI_SQL
    variant. Other dialect variants are never transpiled, because Ossie treats them as opaque.
    """
    variants = {v["dialect"].upper(): v["expression"] for v in expression.get("dialects") or []}
    want = token(target)
    if want in variants:
        return variants[want], want
    if expression.get("sql"):
        return expression["sql"], OSSIE
    for t in PORTABLE:
        if t in variants:
            return variants[t], t
    raise ExpressionError(f"No expression for {want}: add a portable `sql` or a {want} variant")


Resolver = Callable[[str | None, str], exp.Expression]


def resolve(node: exp.Expression, resolver: Resolver) -> exp.Expression:
    """Replace each column reference with the expression the resolver returns for it."""
    def swap(n):
        if isinstance(n, exp.Column) and not isinstance(n.parent, exp.Dot):
            return resolver(n.table or None, n.name).copy()
        return n
    return node.copy().transform(swap)


def tree(expression: dict, target: str | None, resolver: Resolver | None = None) -> exp.Expression:
    """Pick the variant for the target, parse it and resolve its names."""
    text, dialect = choose(expression, target)
    node = validate(text, dialect)
    return resolve(node, resolver) if resolver else node


def render(node: exp.Expression, target: str | None) -> str:
    try:
        return node.sql(dialect=target, unsupported_level=ErrorLevel.RAISE)
    except UnsupportedError as e:
        raise ExpressionError(f"Not supported on {token(target)}: {str(e).splitlines()[0]}") from e


def to_sql(expression: dict, target: str | None, resolver: Resolver | None = None) -> str:
    return render(tree(expression, target, resolver), target)


def of_row(value: exp.Expression, dialect: str | None, alias: str | None = None) -> dict:
    """A value a query computes from the columns of one of its tables, as a field expression of that table's
    dataset: portable Ossie SQL over the bare column names, or outside that subset generic SQL over the source
    row, t, which the compiler transpiles for the source. `alias` is the table's name in the query; without it
    every column of the value is taken to be the table's."""
    def over(row: str | None) -> exp.Expression:
        node = value.copy()
        for c in list(node.find_all(exp.Column)):
            if alias is None or c.table == alias:
                c.replace(exp.column(c.this.copy(), table=row))
        return node
    text = over(None).sql(dialect=dialect)
    try:
        validate(text)
        return {"sql": text}
    except ExpressionError:
        return {"dialects": [{"dialect": ANSI, "expression": over("t").sql(pretty=True)}]}


def same(a: dict | None, b: dict | None) -> bool:
    """Whether two field expressions are written the same, whichever of them has been normalized."""
    def told(e):
        return (e or {}).get("sql"), [(d["dialect"], d["expression"]) for d in (e or {}).get("dialects") or []]
    return bool(a) and bool(b) and told(a) == told(b)


def rename_reference(text: str, old: tuple[str | None, str], new: tuple[str | None, str],
                     dialect: str | None = OSSIE) -> str:
    """Rewrite one name in expression text by token position, leaving the rest exactly as written.

    `old` and `new` are (qualifier, name). A bare reference matches only when `old` has no qualifier.
    """
    try:
        tokens = sqlglot.tokenize(text, read=sqlglot_dialect(dialect))
    except (TokenError, ValueError):
        return text
    names = {TokenType.VAR, TokenType.IDENTIFIER}
    edits = []
    for i, t in enumerate(tokens):
        if t.token_type not in names or t.text.lower() != old[1].lower():
            continue
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if nxt and nxt.token_type in (TokenType.L_PAREN, TokenType.DOT):
            continue  # a function call or a qualifier, not a column name
        qualified = i >= 2 and tokens[i - 1].token_type == TokenType.DOT and tokens[i - 2].token_type in names
        if old[0] is None and qualified:
            continue
        if old[0] is not None and not (qualified and tokens[i - 2].text.lower() == old[0].lower()):
            continue
        start = tokens[i - 2].start if qualified else t.start
        end = t.end + (1 if t.token_type == TokenType.IDENTIFIER else 0) + 1
        replacement = f"{new[0]}.{new[1]}" if new[0] else new[1]
        edits.append((start, end, replacement))
    for start, end, replacement in reversed(edits):
        text = text[:start] + replacement + text[end:]
    return text
