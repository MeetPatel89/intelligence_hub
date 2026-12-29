"""Compile a typed semantic query into SQL for the source dialect, with a business-language trace.

Every name in the query is checked against the catalog first. Each dataset becomes a CTE
that projects its fields by name; the outer query filters, joins and aggregates those CTEs. The SQL is
built as a sqlglot tree and rendered once, for the source's dialect, so portable Ossie expressions are
translated directly (for example FILTER becomes IIF on SQL Server).
"""

from __future__ import annotations

import re
from typing import NamedTuple

import sqlglot
from sqlglot import exp

from . import config, lookups
from . import expressions as ex
from .model import Model, value_groups
from .semantic_query import Filter, Include, MetricQuery, Related, RowsQuery, VerifiedCall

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
    if not field.get("expression"):
        raise PlanError(f"Field {ds['label']} › {field['label']} is a lookup: it has no expression over its own row",
                        f"dataset:{ds['name']}/fields/{field['name']}")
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


class _Joined:
    """The joins a dataset's lookup fields need, built as the fields are asked for.

    Each relationship of a lookup's path is a LEFT JOIN to the dataset it reaches, as a derived table that projects
    only the fields the lookups read there. Lookups that start along the same relationships share those joins. The
    first relationship matches fields of this dataset's own row, which may be lookups themselves: their joins come
    first."""

    def __init__(self, ds: dict, dialect: str | None, model: Model | None, trail: tuple[str, ...]):
        self.ds, self.dialect, self.model, self.trail = ds, dialect, model, trail
        self.fields = {f["name"]: f for f in ds["fields"]}
        self.beside = any(lookups.is_lookup(f) for f in ds["fields"])  # other tables may stand beside the row
        self.alias: dict[tuple[str, ...], str] = {}  # the relationships followed so far -> the alias of the join
        self.plan: dict[tuple[str, ...], dict] = {}  # ... -> {dataset, on: [(left expression, field)], reads}
        self.pending: list[str] = []

    def _fail(self, field: dict, message: str) -> PlanError:
        return PlanError(f"Field {self.ds['label']} › {field['label']}: {message}",
                         f"dataset:{self.ds['name']}/fields/{field['name']}")

    def own(self, name: str) -> exp.Expression:
        """A field of this dataset over its own row and the joins made so far."""
        field = self.fields.get(name)
        if field is None:
            raise PlanError(f"'{name}' is not a field of {self.ds['label']}", f"dataset:{self.ds['name']}")
        if lookups.is_lookup(field):
            return self.column(field)
        tree = field_tree(self.ds, field, self.dialect)
        return _of_row(tree) if self.beside else tree

    def column(self, field: dict) -> exp.Expression:
        """The joined column a lookup field shows, adding the joins of its path that are not there yet."""
        if self.model is None:
            raise self._fail(field, "a lookup is read with the catalog it belongs to")
        if field["name"] in self.pending:
            raise self._fail(field, "the lookup depends on itself")
        if len(self.trail) > lookups.MAX_DEPTH:
            raise self._fail(field, f"lookups read through more than {lookups.MAX_DEPTH} other lookups")
        self.pending.append(field["name"])
        try:
            path = lookups.steps(self.model, self.ds["name"], field["lookup"])
            for i, step in enumerate(path):
                key = tuple(field["lookup"]["via"][:i + 1])
                if key not in self.plan:
                    before = self.alias.get(key[:-1])
                    if before:
                        self.plan[key[:-1]]["reads"].update(mine for mine, _ in step.pairs)
                    left = [_col(before, mine) if before else self.own(mine) for mine, _ in step.pairs]
                    self.alias[key] = f"l{len(self.alias) + 1}"
                    self.plan[key] = {"dataset": self.model.dataset(step.other), "reads": {theirs for _, theirs in step.pairs},
                                      "on": list(zip(left, (theirs for _, theirs in step.pairs)))}
            self.plan[key]["reads"].add(field["lookup"]["field"])
            return _col(self.alias[key], field["lookup"]["field"])
        except lookups.Broken as e:
            raise self._fail(field, str(e)) from e
        finally:
            self.pending.pop()

    def joins(self) -> list[tuple[exp.Expression, exp.Expression]]:
        """(derived table, ON) of each join, in the order they were needed."""
        found = []
        for key, alias in self.alias.items():
            plan = self.plan[key]
            parent = plan["dataset"]
            missing = sorted(plan["reads"] - {f["name"] for f in parent["fields"]})
            if missing:
                raise PlanError(f"A lookup of {self.ds['label']} reads '{missing[0]}', which is not a field of "
                                f"{parent['label']}", f"dataset:{self.ds['name']}")
            table = source_tree(parent, self.dialect, self.model, plan["reads"], (*self.trail, self.ds["name"]))
            on = exp.and_(*[_col(alias, theirs).eq(left) for left, theirs in plan["on"]])
            found.append((table.subquery(alias), on))
        return found


def _of_row(node: exp.Expression) -> exp.Expression:
    """Name the source row (t) on the bare columns of an expression written for one dialect, which may leave it
    out. Beside the row's own table stand the tables its lookups join, and a bare name could mean a column of
    theirs. A column inside a subquery belongs to the subquery and is left as written."""
    def own(n):
        if isinstance(n, exp.Column) and not n.table and not n.find_ancestor(exp.Select):
            return exp.column(n.this.copy(), table="t")
        return n
    return node.transform(own)


def lookup_subquery(model: Model, ds: dict, field: dict, dialect: str | None = None) -> exp.Expression:
    """A lookup field as one scalar subquery over the dataset's row (alias t): what its joins read, for a format
    in which a field must be an expression (`ossie`). Answering never uses it."""
    joined = _Joined(ds, dialect, model, ())
    column = joined.column(field)
    (first, matched), *rest = joined.joins()
    select = exp.select(column).from_(first)
    for table, on in rest:
        select = select.join(table, on=on, join_type="left")
    return select.where(matched).subquery()


def projection(ds: dict, used: set[str]) -> set[str] | None:
    """What `source_tree` projects for a statement that reads the fields `used`: every field of a dataset
    without lookups, as it always did (None), and otherwise its own columns with only the lookups used, so a
    lookup nobody reads costs no join."""
    if not any(lookups.is_lookup(f) for f in ds["fields"]):
        return None
    return {f["name"] for f in ds["fields"] if not lookups.is_lookup(f) or f["name"] in used}


def source_tree(ds: dict, dialect: str | None, model: Model | None = None, needed: set[str] | None = None,
                _trail: tuple[str, ...] = ()) -> exp.Select:
    """SELECT <fields> FROM <table> AS t [LEFT JOIN <what its lookups read>] [WHERE <dataset filter>].

    `needed` names the fields to project: all of them when None, and always all of them for a dataset of distinct
    rows, which every field defines. A lookup field is read through LEFT JOINs (`_Joined`), which need the `model`."""
    if ds.get("connection", "demo") != config.CONNECTION:
        raise PlanError(f"Unknown source connection {ds.get('connection')!r}", f"dataset:{ds['name']}")
    source = exp.to_table(ds["source"]).as_("t")
    fields = ds["fields"] if needed is None or ds.get("distinct") else [f for f in ds["fields"] if f["name"] in needed]
    joined = _Joined(ds, dialect, model, _trail)
    cols = [joined.own(f["name"]).as_(_ident(f["name"])) for f in fields] or [exp.Null().as_("empty")]
    select = exp.select(*cols).from_(source)
    for table, on in joined.joins():
        select = select.join(table, on=on, join_type="left")
    if ds.get("filter"):
        text, token = ex.choose(ds["filter"], dialect)
        node = ex.validate(text, token)
        if token == ex.OSSIE:
            node = ex.resolve(node, lambda _qualifier, name: exp.column(_ident(name), table="t"))
        elif joined.beside:
            node = _of_row(node)
        select = select.where(node)
    if ds.get("distinct"):
        select = select.distinct()  # one row per distinct combination of the fields, after the dataset filter
    return select


def _start(ds: dict, ref: str) -> dict:
    collapse = " (duplicate source rows counted once)" if ds.get("distinct") else ""
    return {"kind": "dataset", "text": f"Start from {ds['label']} — one row = "
                                       f"{ds['row_meaning'] or '(row meaning not defined)'}{collapse}", "element": ref}


def dataset_select(ds: dict, dialect: str | None = "sqlite", model: Model | None = None,
                   reads: set[str] | None = None) -> str:
    """The dataset as one SELECT in the given dialect, for checks and profiling. `reads` names the fields the
    caller reads, so that only their lookups are joined (`projection`); None reads them all."""
    needed = None if reads is None else projection(ds, reads)
    return source_tree(ds, dialect, model, needed).sql(dialect=dialect)


def _with_datasets(tree: exp.Select, sources: dict[str, dict], rows: dict[str, str], model: Model,
                   dialect: str | None) -> exp.Select:
    """Add each dataset the statement reads as a common table expression, in the order they were first read.
    `rows` says which dataset each row alias of the statement stands for: the fields named under an alias are the
    fields its dataset is read for, and a lookup field none of them names is left out, with its joins."""
    used: dict[str, set[str]] = {name: set() for name in sources}
    for column in tree.find_all(exp.Column):
        if column.table in rows:
            used[rows[column.table]].add(column.name)
    for name, ds in sources.items():
        tree = tree.with_(_ident("ds_" + name), as_=source_tree(ds, dialect, model, projection(ds, used[name])))
    return tree


def value_label(model: Model, ds: dict, field_name: str, literal) -> str:
    mapping = model.field_mapping(ds["name"], field_name)
    for label, codes in value_groups(mapping).items():
        if str(literal) in {str(c) for c in codes}:
            return f"{label} ({literal})"
    return str(literal)


class _Params:
    def __init__(self, dialect: str | None = None):
        self.values: list = []
        self.dialect = dialect
        self.remarks: dict[int, str] = {}

    def mark(self, value, cast: str | None = None) -> exp.Expression:
        self.values.append(value)
        node = exp.Placeholder(this=f"{MARK}{len(self.values) - 1}")
        if cast and self.dialect == "tsql":
            # SQL Server compares a typed parameter, not text, with a date or number column.
            return exp.Cast(this=node, to=exp.DataType.build(cast, dialect="tsql"))
        return node

    def remark(self, flt: Filter) -> str:
        return self.remarks.get(id(flt), "")


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:?\d{2})?$")
NUMERIC = {"Integer": "BIGINT", "Decimal": "DECIMAL(38, 10)", "Float": "FLOAT"}
DAY_TYPES = {"Date": "DATE", "DateTime": "DATETIME2", "DateTimeTz": "DATETIMEOFFSET"}
RANGE_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "between")


def _typed(f: dict, flt: Filter, value):
    """A filter value as the field's data type needs it, or a PlanError that names the expected form."""
    datatype = (f or {}).get("datatype")
    label = (f or {}).get("label") or flt.field
    if datatype in ("Integer", "Decimal", "Float"):
        if isinstance(value, bool):
            raise PlanError(f"Filter on {label}: expected a number, got {value!r}")
        try:
            number = float(value) if not isinstance(value, (int, float)) else value
        except (TypeError, ValueError):
            raise PlanError(f"Filter on {label}: expected a number, got {value!r}") from None
        if datatype == "Integer":
            if float(number) != int(float(number)):
                raise PlanError(f"Filter on {label}: expected a whole number, got {value!r}")
            return int(float(number))
        return number
    if datatype == "Boolean":
        text = str(value).strip().casefold()
        if text in ("true", "1", "yes"):
            return True
        if text in ("false", "0", "no"):
            return False
        raise PlanError(f"Filter on {label}: expected true or false, got {value!r}")
    if datatype in DAY_TYPES:
        text = str(value).strip()
        if DATE_RE.match(text) and _valid_date(text):
            return text
        m = DATETIME_RE.match(text)
        if m and datatype != "Date" and _valid_date(m[1]):
            return f"{m[1]} {m[2]}" + (m[3] or "")
        form = "YYYY-MM-DD" if datatype == "Date" else "YYYY-MM-DD or YYYY-MM-DD HH:MM:SS"
        raise PlanError(f"Filter on {label}: expected a date as {form}, got {value!r}")
    return value


def _reversed(low, high) -> bool:
    try:
        return low > high
    except TypeError:
        return False


def _valid_date(text: str) -> bool:
    from datetime import date
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


def _next_day(text: str) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(text) + timedelta(days=1)).isoformat()


def _filter_tree(alias: str, flt: Filter, params: _Params, f: dict | None = None) -> exp.Expression:
    col = _col(alias, flt.field)
    if flt.op == "is_null":
        return exp.Is(this=col, expression=exp.Null())
    if flt.op == "not_null":
        return exp.not_(exp.Is(this=col, expression=exp.Null()))
    if not flt.values:
        raise PlanError(f"Filter on {flt.field} needs at least one value")
    if flt.op == "between" and len(flt.values) != 2:
        raise PlanError(f"Filter on {flt.field}: between needs two values")
    if flt.op not in ("in", "not_in", "between", "like") and len(flt.values) != 1:
        raise PlanError(f"Filter on {flt.field}: {flt.op} takes one value")
    datatype = (f or {}).get("datatype")
    if flt.op != "like":
        values = [_typed(f, flt, v) for v in flt.values]
        if flt.op == "between" and _reversed(*values):
            values.reverse()
            params.remarks[id(flt)] = " (the bounds were given in reverse order)"
        flt.values = values
    cast = NUMERIC.get(datatype) or DAY_TYPES.get(datatype)
    day = datatype in ("DateTime", "DateTimeTz")

    def whole_day(v) -> bool:
        return day and isinstance(v, str) and bool(DATE_RE.match(v))

    def mark(v):
        return params.mark(v, cast)

    def on_day(v) -> exp.Expression:
        # A date alone on a date-time field means the whole day: from its midnight up to the next one.
        return exp.and_(exp.GTE(this=col.copy(), expression=mark(v)), exp.LT(this=col.copy(), expression=mark(_next_day(v))))
    if flt.op in ("in", "not_in"):
        if any(whole_day(v) for v in flt.values):
            node = exp.or_(*(on_day(v) if whole_day(v) else exp.EQ(this=col.copy(), expression=mark(v)) for v in flt.values))
            node = exp.paren(node)
        else:
            node = col.isin(*(mark(v) for v in flt.values))
        return exp.not_(node) if flt.op == "not_in" else node
    if flt.op == "between":
        low, high = flt.values
        upper = (exp.LT(this=col.copy(), expression=mark(_next_day(high))) if whole_day(high)
                 else exp.LTE(this=col.copy(), expression=mark(high)))
        if whole_day(low) or whole_day(high):
            return exp.paren(exp.and_(exp.GTE(this=col.copy(), expression=mark(low)), upper))
        return exp.Between(this=col, low=mark(low), high=mark(high))
    v = flt.values[0]
    if whole_day(v):
        if flt.op in ("eq", "ne"):
            node = exp.paren(on_day(v))
            return exp.not_(node) if flt.op == "ne" else node
        if flt.op in ("gt", "lte"):
            # After a day starts the next day; up to and including a day ends before the next one.
            return (exp.GTE if flt.op == "gt" else exp.LT)(this=col, expression=mark(_next_day(v)))
    ops = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE, "like": exp.Like}
    return ops[flt.op](this=col, expression=params.mark(v) if flt.op == "like" else mark(v))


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


def unqualified(model: Model, ds: dict, name: str, *prefixes: str) -> tuple[str | None, str]:
    """A field of `ds` as a query wrote it: (the qualifier written before it or None, the field's name).

    The catalog writes a field as `dataset.field`, and so does a model that was shown it. A name that is a field
    of `ds` as written is that field. Otherwise a leading `ds.` is dropped, or one of `prefixes` (the
    relationship a step is across), when what follows is a field of `ds`. Any other name comes back whole, for
    the check that follows to refuse."""
    if model.field(ds["name"], name):
        return None, name
    for prefix in (ds["name"], *prefixes):
        rest = name[len(prefix) + 1:]
        if name.startswith(prefix + ".") and model.field(ds["name"], rest):
            return prefix, rest
    return None, name


class Reached(NamedTuple):
    """What the field name of a group or a dimension reads (`resolve_field`)."""
    relationship: dict | None  # the relationship the name crosses; None for a field of the dataset itself
    dataset: dict
    field: dict
    qualifier: str | None  # the dataset or the relationship written before the field


def resolve_field(model: Model, ds: dict, name: str, ctx: str = "Group by") -> Reached:
    """The field a group or a dimension names, read from `ds`: its own, or one a single relationship away.

    `field` and `ds.field` are fields of `ds`. `relationship.field` reads the other side of that relationship,
    and `dataset.field` the dataset the one relationship from `ds` reaches. That relationship must keep one row
    for each row of `ds` (`Model.keeps_grain`), so the join repeats no row and a count or a measure is not
    inflated. A name two relationships could answer is refused with both, never chosen. A field further away is
    read as a lookup field of `ds` (`lookups`)."""
    qualifier, bare = unqualified(model, ds, name)
    if own := model.field(ds["name"], bare):
        return Reached(None, ds, own, qualifier)
    for at in (i for i, ch in enumerate(name) if ch == "."):
        owner, fname = name[:at], name[at + 1:]
        rel = model.relationship(owner)
        if rel:
            if ds["name"] not in (rel["from"], rel["to"]):
                raise PlanError(f"{ctx} {name}: relationship '{rel['label']}' does not connect {ds['label']}",
                                f"relationship:{owner}")
        elif owner != ds["name"] and model.dataset(owner):
            touching = [r for r, other in model.relationships_of(ds["name"]) if other == owner]
            keeping = [r for r in touching if model.keeps_grain(r, ds["name"])]
            if not keeping:
                hint = " Use `related` to keep rows by a match." if touching else ""
                raise PlanError(f"{ctx} {name}: {owner} is not reached from {ds['label']} along a many-to-one "
                                f"relationship.{hint}")
            if len(keeping) > 1:
                ways = " or ".join(f"{r['name']}.{fname}" for r in keeping)
                raise PlanError(f"{ctx} {name}: {len(keeping)} relationships reach {owner} from {ds['label']}. "
                                f"Name the one meant: {ways}")
            rel = keeping[0]
        else:
            continue
        other = model.dataset(rel["to"] if rel["from"] == ds["name"] else rel["from"])
        if not other:
            raise PlanError(f"Relationship '{rel['label']}' points to a missing dataset", f"relationship:{rel['name']}")
        if not model.keeps_grain(rel, ds["name"]):
            raise PlanError(f"{ctx} {name}: “{rel['label']}” can match several rows of {other['label']} for one row "
                            f"of {ds['label']}, which would count a row more than once. Use `related` to keep rows "
                            f"by a match, or start from {other['name']}.", f"relationship:{rel['name']}")
        return Reached(rel, other, _check_field(model, other, fname, ctx), owner)
    raise PlanError(f"{ctx}: field '{name}' does not exist in {ds['label']}", model.ref(ds["name"]))


def normalize_fields(query, model: Model):
    """Write the fields a rows or metric query names by their bare names, in place, and return the query.

    A filter, a column and a step's `where` name fields of one dataset, the query's own or the one across the
    step's relationship, so a qualifier adds nothing there (`unqualified`). Everything that reads a typed query
    after this (`planner.hold_values`, the compiler's checks, the trace) reads bare names. A group or a
    dimension keeps a qualifier that crosses a relationship: that is `resolve_field`'s to read. Doing it twice
    changes nothing."""
    if isinstance(query, RowsQuery):
        ds = model.dataset(query.dataset)
    elif isinstance(query, MetricQuery):
        metric = model.get("metric", query.metrics[0].metric)
        try:
            ds = model.dataset(metric_home(model, metric)) if metric else None
        except PlanError:
            return query
    else:
        return query
    if not ds:
        return query

    def bare(target: dict, names: list[str], *prefixes: str) -> list[str]:
        return [unqualified(model, target, name, *prefixes)[1] for name in names]

    for flt in query.filters:
        flt.field, = bare(ds, [flt.field])
    if isinstance(query, RowsQuery):
        query.columns = bare(ds, query.columns)
        if query.count:
            query.count.group_by = bare(ds, query.count.group_by)
    else:
        for dim in query.dimensions:
            dim.field, = bare(ds, [dim.field])
    for step in [*query.related, *getattr(query, "include", [])]:
        rel = model.relationship(step.relationship)
        if not rel or ds["name"] not in (rel["from"], rel["to"]):
            continue
        other = model.dataset(rel["to"] if rel["from"] == ds["name"] else rel["from"])
        if not other:
            continue
        for flt in step.where:
            flt.field, = bare(other, [flt.field], rel["name"])
        if isinstance(step, Include):
            step.columns = bare(other, step.columns, rel["name"])
    return query


# Output columns a refused `order_by` names before it counts the rest.
ORDER_NAMES = 12


class _Names:
    """What an `order_by` may call each output column: its key, or the field as a plan writes it."""
    def __init__(self):
        self.keys: list[str] = []
        self.also: dict[str, set[str]] = {}

    def add(self, key: str, *names: str | None) -> None:
        self.keys.append(key)
        for name in names:
            if name and name != key:
                self.also.setdefault(name, set()).add(key)

    def key(self, by: str) -> str:
        if by in self.keys:
            return by
        found = sorted(self.also.get(by, ()))
        if len(found) == 1:
            return found[0]
        if found:
            raise PlanError(f"Order by '{by}' could be {' or '.join(found)}; name one of them")
        more = len(self.keys) - ORDER_NAMES
        told = ", ".join(self.keys[:ORDER_NAMES]) + (f" and {more} more" if more > 0 else "")
        raise PlanError(f"Order by '{by}' is not an output column ({told})")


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


def _counted(tree: exp.Select) -> exp.Select:
    """Count the rows `tree` returns without its limit. The count needs no order, and SQL Server allows none
    in a derived table. The datasets' common table expressions stay at the top, the one place it allows them."""
    inner = tree.copy()
    key = "with_" if "with_" in exp.Select.arg_types else "with"
    datasets = inner.args.get(key)
    for part in (key, "order", "limit"):
        inner.set(part, None)
    # SQL Server's COUNT is a 32-bit integer; a table of the reference scale's order can pass it.
    big = {"big_int": True} if "big_int" in exp.Count.arg_types else {}
    counted = exp.select(exp.Count(this=exp.Star(), **big).as_(_ident("total"))).from_(inner.subquery("answered"))
    if datasets is not None:
        counted.set(key, datasets)
    return counted


def _across(model: Model, ds: dict, sources: dict[str, dict], rows: dict[str, str]):
    """Resolve a relationship from `ds`: (relationship, other dataset, join pairs seen from ds, element). The other
    dataset is read by the statement under `alias`."""
    def across(name: str, alias: str) -> tuple[dict, dict, list[tuple[str, str]], str]:
        rel = model.relationship(name)
        el = f"relationship:{name}"
        if not rel:
            raise PlanError(f"Unknown relationship '{name}'", el)
        if ds["name"] not in (rel["from"], rel["to"]):
            raise PlanError(f"Relationship '{rel['label']}' does not connect {ds['label']}", el)
        other = model.dataset(rel["to"] if rel["from"] == ds["name"] else rel["from"])
        if not other:
            raise PlanError(f"Relationship '{rel['label']}' points to a missing dataset", el)
        sources.setdefault(other["name"], other)
        rows[alias] = other["name"]
        return rel, other, model.join_pairs(rel, ds["name"]), el
    return across


def _exists(model: Model, ds: dict, step: Related, alias: str, across, params: "_Params"):
    rel, other, pairs, el = across(step.relationship, alias)
    conds: list[exp.Expression] = [_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs]
    for flt in step.where:
        f = _check_field(model, other, flt.field, "Related filter")
        conds.append(_filter_tree(alias, flt, params, f))
    sub = exp.select(exp.Literal.number(1)).from_(exp.table_(_ident("ds_" + other["name"])).as_(alias))
    node = exp.Exists(this=sub.where(exp.and_(*conds)))
    ftext = " and ".join(_filter_text(model, other, f) for f in step.where)
    what = f"{other['label'].lower()} where {ftext}" if ftext else other["label"].lower()
    has = "that have" if step.exists else "that have no"
    text = {"kind": "relationship", "use": "qualify" if step.exists else "exclude",
            "text": f"Keep only {ds['label'].lower()} {has} matching {what} — via “{rel['label']}”", "element": el}
    return (node if step.exists else exp.not_(node)), text


def compile_query(query: RowsQuery, model: Model, dialect: str | None = None, *, total: bool = False) -> dict:
    dialect = dialect or target_dialect()
    ds = model.dataset(query.dataset)
    if not ds:
        raise PlanError(f"Unknown dataset '{query.dataset}'")
    normalize_fields(query, model)
    ds_ref = model.ref(ds["name"])
    params = _Params(dialect)
    sources: dict[str, dict] = {ds["name"]: ds}
    rows: dict[str, str] = {"b": ds["name"]}
    steps = [_start(ds, ds_ref)]
    where: list[exp.Expression] = []
    joins: list[tuple[exp.Expression, str, exp.Expression]] = []
    joined: dict[str, str] = {}  # relationship -> the alias its rows are read under
    out_cols: list[tuple[exp.Expression, str, str]] = []  # (sql expr, key, label)
    included: list[tuple[str, tuple[str, ...]]] = []  # (key, what an order_by may call it) of each included column
    names = _Names()
    grain = ds["row_meaning"] or ds["label"]

    for flt in query.filters:
        f = _check_field(model, ds, flt.field, "Filter")
        where.append(_filter_tree("b", flt, params, f))
        note = f" ({flt.resolved_from})" if flt.resolved_from else ""
        steps.append({"kind": "filter", "text": f"Where {_filter_text(model, ds, flt)}{params.remark(flt)}{note}",
                      "element": model.field_ref(ds["name"], flt.field)})

    across = _across(model, ds, sources, rows)

    n = 0
    for step in query.related:
        n += 1
        node, text = _exists(model, ds, step, f"r{n}", across, params)
        where.append(node)
        steps.append(text)

    for step in query.include:
        n += 1
        alias = f"r{n}"
        rel, other, pairs, el = across(step.relationship, alias)
        joined.setdefault(rel["name"], alias)
        keep_unmatched = rel["join_type"] == "left_outer" if step.keep_unmatched is None else step.keep_unmatched
        keeps_grain = model.keeps_grain(rel, ds["name"])
        on: list[exp.Expression] = [_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs]
        tconds = []
        for flt in step.where:
            f = _check_field(model, other, flt.field, "Related filter")
            tconds.append(_filter_tree(alias, flt, params, f))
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
            included.append((f"{alias}.{fname}", (f"{rel['name']}.{fname}", f"{other['name']}.{fname}", fname)))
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

    # What a count is grouped by: fields of the dataset, and fields a relationship that keeps one row reaches.
    groups: list[tuple[exp.Expression, str, str]] = []
    own_groups: list[str] = []
    distinct_cols: list[str] = []
    if query.count:
        reached = [resolve_field(model, ds, g) for g in query.count.group_by]
        own_groups = list(dict.fromkeys(r.field["name"] for r in reached if r.relationship is None))
        if query.distinct:
            distinct_cols = list(dict.fromkeys([*(query.columns or [f["name"] for f in ds["fields"]]), *own_groups]))
        taken = {"count", *own_groups, *distinct_cols}
        seen: set[tuple[str | None, str]] = set()
        for spec, found in zip(query.count.group_by, reached):
            rel, fname = found.relationship, found.field["name"]
            if (rel and rel["name"], fname) in seen:
                continue
            seen.add((rel and rel["name"], fname))
            if rel is None:
                groups.append((_col("b", fname), fname, found.field["label"]))
                names.add(fname, spec, f"{ds['name']}.{fname}")
                continue
            alias = joined.get(rel["name"])
            if alias is None:  # an include of the same relationship already reads its rows
                n += 1
                alias = joined[rel["name"]] = f"r{n}"
                _, other, pairs, el = across(rel["name"], alias)
                on = [_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs]
                joins.append((exp.table_(_ident("ds_" + other["name"])).as_(alias), "left", exp.and_(*on)))
                steps.append({"kind": "relationship", "use": "enrich", "element": el,
                              "text": f"Add {other['label'].lower()} details to each row — via “{rel['label']}”"})
            key = fname if fname not in taken else f"{rel['name']}.{fname}"
            taken.add(key)
            groups.append((_col(alias, fname), key, f"{found.dataset['label']} › {found.field['label']}"))
            names.add(key, spec, f"{rel['name']}.{fname}", f"{found.dataset['name']}.{fname}")
        names.add("count")

    tree = exp.select().from_(exp.table_(_ident("ds_" + ds["name"])).as_("b"))
    for table, side, cond in joins:
        tree = tree.join(table, on=cond, join_type=side or None)
    if where:
        tree = tree.where(exp.and_(*where))

    if query.count:
        counted = "rows"
        if query.distinct:
            # Count distinct combinations: de-duplicate the chosen columns first, then count what is left.
            labels = [_check_field(model, ds, c, "Column")["label"] for c in distinct_cols]
            inner = tree.select(*[_col("b", c).as_(_ident(c)) for c in distinct_cols],
                                *[e.as_(_ident(k)) for e, k, _ in groups if k not in distinct_cols]).distinct()
            tree = exp.select().from_(inner.subquery("d"))
            groups = [(exp.column(_ident(k), table="d"), k, lbl) for _, k, lbl in groups]
            counted = "distinct combinations of " + ", ".join(
                lbl for c, lbl in zip(distinct_cols, labels) if c not in own_groups)
        tree = tree.select(*[e.as_(_ident(k)) for e, k, _ in groups], exp.Count(this=exp.Star()).as_(_ident("count")))
        if groups:
            tree = tree.group_by(*[e for e, _, _ in groups])
            if not query.order_by:  # the largest groups first, unless the query says an order
                tree = tree.order_by(exp.Ordered(this=exp.column(_ident("count")), desc=True))
        columns = [{"key": k, "label": lbl} for _, k, lbl in groups] + [{"key": "count", "label": "Count"}]
        by = ", ".join(lbl for _, _, lbl in groups)
        steps.append({"kind": "aggregate", "text": f"Count {counted} ({grain})" + (f" by {by}" if by else ""),
                      "element": ds_ref})
        grain = f"one row per {by}" if by else "a single count"
    else:
        cols = query.columns or ds["settings"]["default_columns"] or [f["name"] for f in ds["fields"]]
        base_cols = [(_col("b", c), c, _check_field(model, ds, c, "Column")["label"]) for c in cols]
        all_cols = base_cols + out_cols
        tree = tree.select(*[e.as_(_ident(k)) for e, k, _ in all_cols])
        if query.distinct:
            tree = tree.distinct()
            # With DISTINCT, the order may only use output columns.
            order = [exp.column(_ident(i)) for i in ds["primary_key"] if i in cols]
        else:
            order = [_col("b", i) for i in ds["primary_key"] if model.field(ds["name"], i)]
        if not query.order_by:
            tree = tree.order_by(*(order or [exp.Literal.number(1)]))
        columns = [{"key": k, "label": lbl} for _, k, lbl in all_cols]
        for _, key, _ in base_cols:
            names.add(key, f"{ds['name']}.{key}")
        for key, called in included:
            names.add(key, *called)
        src = "requested" if query.columns else "dataset defaults"
        steps.append({"kind": "columns", "text": f"Show {'distinct ' if query.distinct else ''}"
                                                 f"{', '.join(label for _, _, label in base_cols)} ({src})",
                      "element": ds_ref})
        grain = f"each row = {grain[:1].lower()}{grain[1:]}"
    for o in query.order_by:
        tree = tree.order_by(exp.Ordered(this=exp.column(_ident(names.key(o.by))), desc=o.desc))
    tree = tree.limit(int(query.limit))
    tree = _with_datasets(tree, sources, rows, model, dialect)
    sql, ordered = _render(_counted(tree) if total else tree, params, dialect)
    return {"sql": sql, "params": ordered, "steps": steps, "columns": columns, "grain": grain, "dialect": dialect}


# ---------------------------------------------------------------- metrics

GRAINS = {"day": "DAY", "week": "WEEK", "month": "MONTH", "quarter": "QUARTER", "year": "YEAR"}


def metric_home(model: Model, metric: dict) -> str:
    """The dataset a metric aggregates."""
    if metric.get("dataset"):
        return metric["dataset"]
    expression = metric["expression"]
    if not expression.get("sql"):
        raise PlanError(f"Metric {metric['label']}: set its dataset", f"metric:{metric['name']}")
    try:
        qualifiers = {q for q, _ in ex.columns(ex.parse(expression["sql"])) if q}
    except ex.ExpressionError as e:
        raise PlanError(f"Metric {metric['label']}: {e}", f"metric:{metric['name']}") from e
    if len(qualifiers) != 1:
        raise PlanError(f"Metric {metric['label']} must name exactly one dataset (dataset.field) or set its dataset",
                        f"metric:{metric['name']}")
    return qualifiers.pop()


def compile_metric(query: MetricQuery, model: Model, dialect: str | None = None, *, total: bool = False) -> dict:
    dialect = dialect or target_dialect()
    normalize_fields(query, model)
    metrics = []
    for ref in query.metrics:
        m = model.get("metric", ref.metric)
        if not m:
            raise PlanError(f"Unknown metric '{ref.metric}'")
        metrics.append((ref, m))
    homes = {metric_home(model, m) for _, m in metrics}
    if len(homes) != 1:
        raise PlanError("These metrics have different home datasets; ask for them separately")
    ds = model.dataset(homes.pop())
    if not ds:
        raise PlanError(f"Metric {metrics[0][1]['label']} refers to a missing dataset", f"metric:{metrics[0][1]['name']}")
    ds_ref = model.ref(ds["name"])
    params = _Params(dialect)
    sources: dict[str, dict] = {ds["name"]: ds}
    rows: dict[str, str] = {"b": ds["name"]}
    steps = [_start(ds, ds_ref)]
    where: list[exp.Expression] = []
    for flt in query.filters:
        f = _check_field(model, ds, flt.field, "Filter")
        where.append(_filter_tree("b", flt, params, f))
        steps.append({"kind": "filter", "text": f"Where {_filter_text(model, ds, flt)}{params.remark(flt)}",
                      "element": model.field_ref(ds["name"], flt.field)})
    across = _across(model, ds, sources, rows)
    n = 0
    for step in query.related:
        n += 1
        node, text = _exists(model, ds, step, f"r{n}", across, params)
        where.append(node)
        steps.append(text)

    aliases: dict[str, str] = {ds["name"]: "b"}  # a dataset's rows, as the metrics' own expressions name them
    joined: dict[str, str] = {}  # relationship -> the alias its rows are read under
    joins: list[tuple[exp.Expression, exp.Expression]] = []
    dims: list[tuple[exp.Expression, str, str]] = []
    names = _Names()
    taken = {ref.alias or m["name"] for ref, m in metrics}
    for dim in query.dimensions:
        found = resolve_field(model, ds, dim.field)
        rel, target, fname = found.relationship, found.dataset, found.field["name"]
        alias = "b"
        if rel is not None:
            alias = joined.get(rel["name"])
            if alias is None:
                n += 1
                alias = joined[rel["name"]] = f"r{n}"
                _, other, pairs, _ = across(rel["name"], alias)
                on = exp.and_(*[_col(alias, theirs).eq(_col("b", mine)) for mine, theirs in pairs])
                joins.append((exp.table_(_ident("ds_" + other["name"])).as_(alias), on))
                steps.append({"kind": "relationship", "use": "enrich", "element": f"relationship:{rel['name']}",
                              "text": f"Add {other['label'].lower()} details to each row — via “{rel['label']}”"})
            aliases.setdefault(target["name"], alias)
        node: exp.Expression = _col(alias, fname)
        if dim.grain:
            node = exp.DateTrunc(this=node, unit=exp.var(GRAINS[dim.grain]))
        plain = fname if not dim.grain else f"{fname}_{dim.grain}"
        key = dim.alias or plain
        if key in taken and rel is not None and not dim.alias:
            key = f"{rel['name']}.{plain}"
        taken.add(key)
        label = found.field["label"] + (f" ({dim.grain})" if dim.grain else "")
        dims.append((node, key, label))
        names.add(key, dim.field, plain, fname, f"{target['name']}.{fname}", rel and f"{rel['name']}.{fname}")

    def resolver_for(m):
        def resolve(qualifier, name):
            owner = qualifier or ds["name"]
            if owner not in aliases:
                raise PlanError(f"Metric {m['label']} uses {owner}.{name}, which this query does not reach",
                                f"metric:{m['name']}")
            _check_field(model, model.dataset(owner), name, f"Metric {m['label']}")
            return _col(aliases[owner], name)
        return resolve

    measures: list[tuple[exp.Expression, str, str]] = []
    for ref, m in metrics:
        try:
            node = ex.tree(m["expression"], dialect, resolver_for(m))
        except ex.ExpressionError as e:
            raise PlanError(f"Metric {m['label']}: {e}", f"metric:{m['name']}") from e
        if not ex.is_aggregate(node):
            raise PlanError(f"Metric {m['label']} does not aggregate rows", f"metric:{m['name']}")
        key = ref.alias or m["name"]
        measures.append((node, key, m["label"]))
        names.add(key, m["name"])
        text = m["expression"].get("sql") or m["expression"]["dialects"][0]["expression"]
        steps.append({"kind": "aggregate", "text": f"Measure {m['label']}: {text}", "element": f"metric:{m['name']}"})

    tree = exp.select(*[e.as_(_ident(k)) for e, k, _ in dims + measures]).from_(
        exp.table_(_ident("ds_" + ds["name"])).as_("b"))
    for table, on in joins:
        tree = tree.join(table, on=on, join_type="left")
    if where:
        tree = tree.where(exp.and_(*where))
    if dims:
        tree = tree.group_by(*[e for e, _, _ in dims])
        by = ", ".join(lbl for _, _, lbl in dims)
        steps.append({"kind": "aggregate", "text": f"Group by {by}", "element": ds_ref})
    columns = [{"key": k, "label": lbl} for _, k, lbl in dims + measures]
    for o in query.order_by:
        tree = tree.order_by(exp.Ordered(this=exp.column(_ident(names.key(o.by))), desc=o.desc))
    if not query.order_by and dims:
        tree = tree.order_by(*[exp.column(_ident(k)) for _, k, _ in dims])
    tree = tree.limit(int(query.limit))
    tree = _with_datasets(tree, sources, rows, model, dialect)
    sql, ordered = _render(_counted(tree) if total else tree, params, dialect)
    grain = f"one row per {', '.join(lbl for _, _, lbl in dims)}" if dims else "a single row"
    return {"sql": sql, "params": ordered, "steps": steps, "columns": columns, "grain": grain, "dialect": dialect}


# ---------------------------------------------------------------- verified queries

def bind_parameters(sql: str, dialect: str, values: dict[str, object]) -> tuple[str, list]:
    """Replace :name placeholders with positional markers, in text order, and return the values."""
    tokens = sqlglot.tokenize(sql, read=dialect)
    sites = []
    for colon, name in zip(tokens, tokens[1:]):
        if colon.token_type.name == "COLON" and name.start == colon.end + 1 and name.token_type.name in ("VAR", "IDENTIFIER"):
            sites.append((colon.start, name.end + 1, name.text))
    missing = sorted({n for _, _, n in sites} - set(values))
    if missing:
        raise PlanError("Supply a value for " + ", ".join(missing))
    out, bound, last = [], [], 0
    for start, end, name in sites:
        out += [sql[last:start], "?"]
        bound.append(values[name])
        last = end
    return "".join(out) + sql[last:], bound


def literal_sql(query: dict) -> str:
    """The verified SQL with every parameter replaced by its default: the query as it was reviewed."""
    defaults = {p["name"]: p.get("default") for p in query.get("parameters", [])}
    tokens = sqlglot.tokenize(query["sql"], read=query["dialect"])
    sql, out, last = query["sql"], [], 0
    for colon, name in zip(tokens, tokens[1:]):
        if colon.token_type.name == "COLON" and name.start == colon.end + 1 and name.text in defaults:
            value = defaults[name.text]
            text = (exp.Literal.string(value) if isinstance(value, str) else
                    exp.Null() if value is None else exp.Literal.number(value)).sql(dialect=query["dialect"])
            out += [sql[last:colon.start], text]
            last = name.end + 1
    return "".join(out) + sql[last:]


def compile_verified(call: VerifiedCall, model: Model, dialect: str | None = None, *,
                     use_defaults: bool = True) -> dict:
    vq = model.get("verified_query", call.query)
    el = f"verified_query:{call.query}"
    if not vq:
        raise PlanError(f"Unknown verified query '{call.query}'")
    if vq["status"] in ("evidence", "retired"):
        raise PlanError(f"“{vq['label'] or vq['question']}” is kept as {vq['status']} and cannot be run", el)
    declared = {p["name"]: p for p in vq["parameters"]}
    unknown = sorted(set(call.parameters) - set(declared))
    if unknown:
        raise PlanError(f"“{vq['question']}” has no parameter {', '.join(unknown)}", el)
    values = {name: p["default"] for name, p in declared.items() if use_defaults and p.get("default") is not None}
    values.update(call.parameters)
    sql, params = bind_parameters(vq["sql"], vq["dialect"], values)
    shown = ", ".join(f"{k} = {v}" for k, v in sorted(values.items()))
    return {"sql": sql, "params": params, "dialect": vq["dialect"], "native": True, "columns": None,
            "grain": "Rows of the verified query",
            "steps": [{"kind": "recipe", "element": el,
                       "text": f"Run the verified query “{vq['label'] or vq['question']}”" + (f" with {shown}" if shown else "")}]}


def compile_total(query: RowsQuery | MetricQuery, model: Model, dialect: str | None = None) -> dict:
    """One statement that counts the rows `query` returns when its limit is left off: `{sql, params, dialect}`.
    It is the same statement as the answer's, filters, joins and groups, inside a COUNT. A verified query runs
    as it was reviewed and has no such statement."""
    compile_ = compile_metric if isinstance(query, MetricQuery) else compile_query
    compiled = compile_(query, model, dialect, total=True)
    return {key: compiled[key] for key in ("sql", "params", "dialect")}


def compile_semantic(query, model: Model, dialect: str | None = None) -> dict:
    if isinstance(query, MetricQuery):
        return compile_metric(query, model, dialect)
    if isinstance(query, VerifiedCall):
        return compile_verified(query, model, dialect)
    return compile_query(query, model, dialect)
