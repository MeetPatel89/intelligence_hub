"""Compile a typed semantic query into SQL for the source dialect, with a business-language trace.

Every name in the query is checked against the catalog first. Each dataset or base query becomes a CTE
that projects its fields by name; the outer query filters, joins and aggregates those CTEs. The SQL is
built as a sqlglot tree and rendered once, for the source's dialect, so portable Ossie expressions are
translated directly (for example FILTER becomes IIF on SQL Server).
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

from . import config
from . import expressions as ex
from .model import Model, value_groups
from .semantic_query import Filter, RowsQuery

MARK = "__p"


class PlanError(Exception):
    def __init__(self, message: str, element: str | None = None):
        super().__init__(message)
        self.element = element


def q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _ident(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _col(alias: str, name: str) -> exp.Column:
    return exp.column(_ident(name), table=exp.to_identifier(alias))


def target_dialect() -> str:
    from .sources import active_source
    try:
        return active_source().dialect
    except (ValueError, KeyError):
        return "sqlite"


def _is_predicate(node: exp.Expression) -> bool:
    return isinstance(node, (exp.Predicate, exp.Connector, exp.Not, exp.Boolean, exp.In, exp.Between, exp.Is,
                             exp.Like, exp.ILike))


def field_tree(ds: dict, field: dict, dialect: str | None) -> exp.Expression:
    """A field's expression over the source row (alias t). Portable expressions name source columns
    directly; a dialect variant is used as written and may refer to the row as t."""
    try:
        text, token = ex.choose(field["expression"], dialect)
        node = ex.validate(text, token)
    except ex.ExpressionError as e:
        raise PlanError(f"Field {ds['label']} › {field['label']}: {e}", None) from e
    if token == ex.OSSIE:
        node = ex.resolve(node, lambda _qualifier, name: exp.column(_ident(name), table="t"))
    if dialect == "tsql":
        node = _tsql_values(node)
    return node


def _tsql_values(node: exp.Expression) -> exp.Expression:
    """SQL Server has no boolean values: a projected predicate becomes CASE ... THEN 1/0, and TRUE/FALSE
    used as a value (an IFF or CASE branch) becomes 1/0."""
    def value(n):
        if isinstance(n, exp.Boolean) and (n.arg_key in ("true", "false", "default") or n.parent is None):
            return exp.Literal.number(1 if n.this else 0)
        return n
    node = node.transform(value)
    if _is_predicate(node):
        node = exp.Case().when(node.copy(), exp.Literal.number(1)).when(exp.not_(node.copy()), exp.Literal.number(0))
    return node


def source_tree(ds: dict, dialect: str | None) -> exp.Select:
    """SELECT <fields> FROM <table or base query> AS t [WHERE <dataset filter>]."""
    if ds.get("connection", "demo") != config.CONNECTION:
        raise PlanError(f"Unknown source connection {ds.get('connection')!r}", f"dataset:{ds['name']}")
    if "dialect" in ds:
        try:
            inner = sqlglot.parse_one(ds["source"], read=ds["dialect"])
        except sqlglot.errors.SqlglotError as e:
            raise PlanError(f"Base query {ds['label']} does not parse: {e}", f"base_query:{ds['name']}") from e
        if not isinstance(inner, exp.Query):
            raise PlanError(f"Base query {ds['label']} must be one SELECT", f"base_query:{ds['name']}")
        source: exp.Expression = exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("t")))
    else:
        source = exp.to_table(ds["source"]).as_("t")
    cols = [field_tree(ds, f, dialect).as_(_ident(f["name"])) for f in ds["fields"]] or [exp.Null().as_("empty")]
    select = exp.select(*cols).from_(source)
    if ds.get("filter"):
        text, token = ex.choose(ds["filter"], dialect)
        node = ex.validate(text, token)
        if token == ex.OSSIE:
            node = ex.resolve(node, lambda _qualifier, name: exp.column(_ident(name), table="t"))
        select = select.where(node)
    return select


def dataset_select(ds: dict, dialect: str | None = "sqlite") -> str:
    """The dataset as one SELECT in the given dialect, for checks and profiling."""
    return source_tree(ds, dialect).sql(dialect=dialect)


def value_label(model: Model, ds: dict, field_name: str, literal) -> str:
    mapping = model.field_mapping(ds["name"], field_name)
    for label, codes in value_groups(mapping).items():
        if str(literal) in {str(c) for c in codes}:
            return f"{label} ({literal})"
    return str(literal)


class _Params:
    def __init__(self):
        self.values: list = []

    def mark(self, value) -> exp.Placeholder:
        self.values.append(value)
        return exp.Placeholder(this=f"{MARK}{len(self.values) - 1}")


def _filter_tree(alias: str, flt: Filter, params: _Params) -> exp.Expression:
    col = _col(alias, flt.field)
    if flt.op == "is_null":
        return exp.Is(this=col, expression=exp.Null())
    if flt.op == "not_null":
        return exp.not_(exp.Is(this=col, expression=exp.Null()))
    if not flt.values:
        raise PlanError(f"Filter on {flt.field} needs at least one value")
    if flt.op in ("in", "not_in"):
        node = col.isin(*(params.mark(v) for v in flt.values))
        return exp.not_(node) if flt.op == "not_in" else node
    if flt.op == "between":
        if len(flt.values) != 2:
            raise PlanError(f"Filter on {flt.field}: between needs two values")
        return exp.Between(this=col, low=params.mark(flt.values[0]), high=params.mark(flt.values[1]))
    if len(flt.values) != 1:
        raise PlanError(f"Filter on {flt.field}: {flt.op} takes one value")
    ops = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE, "like": exp.Like}
    return ops[flt.op](this=col, expression=params.mark(flt.values[0]))


OP_TEXT = {"in": "is", "not_in": "is not", "eq": "is", "ne": "is not", "gt": "is after", "gte": "is at least",
           "lt": "is before", "lte": "is at most", "between": "is between", "like": "matches"}


def _filter_text(model: Model, ds: dict, flt: Filter) -> str:
    f = model.field(ds["name"], flt.field)
    label = f["label"] if f else flt.field
    if flt.op == "is_null":
        return f"{label} is empty"
    if flt.op == "not_null":
        return f"{label} is not empty"
    joiner = " and " if flt.op == "between" else ", "
    vals = joiner.join(value_label(model, ds, flt.field, v) for v in flt.values)
    return f"{label} {OP_TEXT[flt.op]} {vals}"


def _check_field(model: Model, ds: dict, field_name: str, ctx: str) -> dict:
    f = model.field(ds["name"], field_name)
    if not f:
        raise PlanError(f"{ctx}: field '{field_name}' does not exist in {ds['label']}", model.ref(ds["name"]))
    return f


def _render(tree: exp.Expression, params: _Params, dialect: str | None) -> tuple[str, list]:
    try:
        sql = tree.sql(dialect=dialect, unsupported_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.UnsupportedError as e:
        raise PlanError(f"Cannot write this query for {ex.token(dialect)}: {e}") from e
    marker = exp.Placeholder(this=f"{MARK}0").sql(dialect=dialect).replace(f"{MARK}0", rf"{MARK}(\d+)")
    ordered: list = []

    def bind(match):
        ordered.append(params.values[int(match[1])])
        return "?"
    return re.sub(marker, bind, sql), ordered


def compile_query(query: RowsQuery, model: Model, dialect: str | None = None) -> dict:
    dialect = dialect or target_dialect()
    ds = model.dataset(query.dataset)
    if not ds:
        raise PlanError(f"Unknown dataset '{query.dataset}'")
    ds_ref = model.ref(ds["name"])
    params = _Params()
    ctes: dict[str, exp.Select] = {ds["name"]: source_tree(ds, dialect)}
    steps = [{"kind": "dataset", "text": f"Start from {ds['label']} — one row = "
                                         f"{ds['row_meaning'] or '(row meaning not defined)'}", "element": ds_ref}]
    where: list[exp.Expression] = []
    joins: list[tuple[exp.Expression, str, exp.Expression]] = []
    out_cols: list[tuple[exp.Expression, str, str]] = []  # (sql expr, key, label)
    grain = ds["row_meaning"] or ds["label"]

    for flt in query.filters:
        _check_field(model, ds, flt.field, "Filter")
        where.append(_filter_tree("b", flt, params))
        note = f" ({flt.resolved_from})" if flt.resolved_from else ""
        steps.append({"kind": "filter", "text": f"Where {_filter_text(model, ds, flt)}{note}",
                      "element": model.field_ref(ds["name"], flt.field)})

    def across(name: str) -> tuple[dict, dict, list[tuple[str, str]], str]:
        rel = model.relationship(name)
        el = f"relationship:{name}"
        if not rel:
            raise PlanError(f"Unknown relationship '{name}'", el)
        if ds["name"] not in (rel["from"], rel["to"]):
            raise PlanError(f"Relationship '{rel['label']}' does not connect {ds['label']}", el)
        other = model.dataset(rel["to"] if rel["from"] == ds["name"] else rel["from"])
        if not other:
            raise PlanError(f"Relationship '{rel['label']}' points to a missing dataset", el)
        ctes.setdefault(other["name"], source_tree(other, dialect))
        return rel, other, model.join_pairs(rel, ds["name"]), el

    n = 0
    for step in query.related:
        n += 1
        rel, other, pairs, el = across(step.relationship)
        alias = f"r{n}"
        conds: list[exp.Expression] = [_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs]
        for flt in step.where:
            _check_field(model, other, flt.field, "Related filter")
            conds.append(_filter_tree(alias, flt, params))
        sub = exp.select(exp.Literal.number(1)).from_(exp.table_(_ident("ds_" + other["name"])).as_(alias))
        sub = sub.where(exp.and_(*conds))
        node = exp.Exists(this=sub)
        where.append(node if step.exists else exp.not_(node))
        ftext = " and ".join(_filter_text(model, other, f) for f in step.where)
        what = f"{other['label'].lower()} where {ftext}" if ftext else other["label"].lower()
        has = "that have" if step.exists else "that have no"
        steps.append({"kind": "relationship", "use": "qualify" if step.exists else "exclude",
                      "text": f"Keep only {ds['label'].lower()} {has} matching {what} — via “{rel['label']}”",
                      "element": el})

    for step in query.include:
        n += 1
        rel, other, pairs, el = across(step.relationship)
        alias = f"r{n}"
        keep_unmatched = rel["join_type"] == "left_outer" if step.keep_unmatched is None else step.keep_unmatched
        keeps_grain = model.keeps_grain(rel, ds["name"])
        on: list[exp.Expression] = [_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs]
        tconds = []
        for flt in step.where:
            _check_field(model, other, flt.field, "Related filter")
            tconds.append(_filter_tree(alias, flt, params))
        if keeps_grain:
            where.extend(tconds)
        else:
            on.extend(tconds)
        joins.append((exp.table_(_ident("ds_" + other["name"])).as_(alias), "left" if keep_unmatched else "",
                      exp.and_(*on)))
        join_fields = {theirs for _, theirs in pairs}
        show = step.columns or [f.field for f in step.where] or [
            c for c in other["settings"]["default_columns"] if c not in join_fields]
        for fname in show:
            f = _check_field(model, other, fname, "Related column")
            out_cols.append((_col(alias, fname), f"{alias}.{fname}", f"{other['label']} › {f['label']}"))
        via = f"via “{rel['label']}”" + (f" · session override: {step.overridden}" if step.overridden else "")
        keep = ", keeping rows with no match" if keep_unmatched else ""
        ftext = " and ".join(_filter_text(model, other, f) for f in step.where)
        if keeps_grain:
            steps.append({"kind": "relationship", "use": "enrich",
                          "text": f"Add {other['label'].lower()} details to each row{keep} — {via}", "element": el})
        else:
            grain = f"{grain} × each matching {other['label'].lower()} row"
            cond = f" where {ftext}" if ftext else ""
            steps.append({"kind": "relationship", "use": "expand",
                          "text": f"Show each row with its matching {other['label'].lower()}{cond}{keep} "
                                  f"(one row per match) — {via}", "element": el})

    tree = exp.select().from_(exp.table_(_ident("ds_" + ds["name"])).as_("b"))
    for name, select in ctes.items():
        tree = tree.with_(_ident("ds_" + name), as_=select)
    for table, side, cond in joins:
        tree = tree.join(table, on=cond, join_type=side or None)
    if where:
        tree = tree.where(exp.and_(*where))

    if query.count:
        groups = [(_col("b", g), g, _check_field(model, ds, g, "Group by")["label"]) for g in query.count.group_by]
        tree = tree.select(*[e.as_(_ident(k)) for e, k, _ in groups], exp.Count(this=exp.Star()).as_(_ident("count")))
        if groups:
            tree = tree.group_by(*[e for e, _, _ in groups])
            tree = tree.order_by(exp.Ordered(this=exp.column(_ident("count")), desc=True))
        columns = [{"key": k, "label": lbl} for _, k, lbl in groups] + [{"key": "count", "label": "Count"}]
        by = ", ".join(lbl for _, _, lbl in groups)
        steps.append({"kind": "aggregate", "text": f"Count rows ({grain})" + (f" by {by}" if by else ""),
                      "element": ds_ref})
        grain = f"one row per {by}" if by else "a single count"
    else:
        cols = query.columns or ds["settings"]["default_columns"] or [f["name"] for f in ds["fields"]]
        base_cols = [(_col("b", c), c, _check_field(model, ds, c, "Column")["label"]) for c in cols]
        all_cols = base_cols + out_cols
        tree = tree.select(*[e.as_(_ident(k)) for e, k, _ in all_cols])
        order = [_col("b", i) for i in ds["primary_key"] if model.field(ds["name"], i)]
        if not query.order_by:
            tree = tree.order_by(*(order or [exp.Literal.number(1)]))
        columns = [{"key": k, "label": lbl} for _, k, lbl in all_cols]
        src = "requested" if query.columns else "dataset defaults"
        steps.append({"kind": "columns", "text": f"Show {', '.join(label for _, _, label in base_cols)} ({src})",
                      "element": ds_ref})
        grain = f"each row = {grain[:1].lower()}{grain[1:]}"
    for o in query.order_by:
        known = {c["key"] for c in columns}
        if o.by not in known:
            raise PlanError(f"Order by '{o.by}' is not an output column")
        tree = tree.order_by(exp.Ordered(this=exp.column(_ident(o.by)), desc=o.desc))
    tree = tree.limit(int(query.limit))
    sql, ordered = _render(tree, params, dialect)
    return {"sql": sql, "params": ordered, "steps": steps, "columns": columns, "grain": grain, "dialect": dialect}
