"""Recognize bounded relational shapes in reviewed SQL and express them with catalog objects.

Lowering turns one reviewed query into:

- datasets for its source tables, relationships for its equi-joins, and a metric for its count (with a
  base query holding the counted rows when the count is over distinct tuples);
- the typed semantic query that reproduces the SQL from those objects. Validation compiles it and
  compares its result with the reviewed SQL; the verified query itself always runs as written;
- the literal comparisons it filters on, which reviewers may turn into parameters.

Anything outside the modelled subset is left to the reviewed SQL, never partially rewritten.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from sqlglot import exp

from .. import config
from ..extract import _conjuncts, discovered_dataset
from ..model import Model, field_column, is_raw
from ..models import element_id, normalize
from ..upgrade import column_expression
from .analysis import Analysis, parsed


class Unsupported(ValueError):
    """Retain the artifact and offer an explicitly reviewed implementation mode."""


def only(node: exp.Expression, *keys: str):
    unexpected = [k for k, v in node.args.items() if v and k not in keys]
    if unexpected:
        raise Unsupported(f"{node.key} with {', '.join(unexpected)} requires a SQL-backed recipe")


def parts(node):
    return _conjuncts(node.this) if node is not None else []


def slug(text: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if len(words) > 48:  # cut at a word boundary, not mid-word
        words = words[:49].rsplit("_", 1)[0] if "_" in words[:49] else words[:48]
    return words.strip("_") or "item"


def scalar(text: str, is_string: bool):
    if is_string:
        return text
    return float(text) if any(c in text for c in ".eE") else int(text)


def sql_literal(text: str, is_string: bool) -> str:
    return "'" + text.replace("'", "''") + "'" if is_string else text


@dataclass(frozen=True)
class Site:
    """A literal comparison in the reviewed SQL: `field = 'x'` or `field IN ('x', 'y')`."""
    dataset: str
    field: str
    operator: str  # equals | in
    members: tuple[tuple[str, bool], ...]  # (literal text, is a string literal)
    spans: tuple[tuple[int, int], ...] = ()

    @property
    def ref(self) -> str:
        return f"dataset:{self.dataset}/fields/{self.field}"

    @property
    def key(self) -> list:
        return [self.dataset, self.field, self.operator, [list(m) for m in self.members]]

    def values(self) -> list:
        return [scalar(text, is_string) for text, is_string in self.members]

    def predicate(self) -> str:
        """Ossie predicate over qualified field names."""
        column = f"{self.dataset}.{self.field}"
        literals = [sql_literal(t, s) for t, s in self.members]
        return f"{column} = {literals[0]}" if self.operator == "equals" else f"{column} IN ({', '.join(literals)})"

    def filter(self) -> dict:
        return {"field": self.field, "op": "eq" if self.operator == "equals" else "in", "values": self.values()}

    def text(self) -> str:
        return ", ".join(t for t, _ in self.members)

    @property
    def can_be_input(self) -> bool:
        text, is_string = self.members[0]
        return self.operator == "equals" and len(self.members) == 1 and (is_string or text.isdigit()) and bool(self.spans)


class Candidates:
    """One evolving proposal model shared by all queries in a reconciliation pass."""

    def __init__(self, model: Model, domain: str):
        self.model, self.domain = model, domain
        self.used: set[str] = set()

    def put(self, kind: str, body: dict) -> str:
        eid = element_id(body)
        if not self.model.get(kind, eid):
            self.model.put(kind, eid, normalize(kind, body))
        return self.use(f"{kind}:{eid}")

    def use(self, ref: str) -> str:
        self.used.add(ref)
        return ref

    def unique(self, kind: str, base: str) -> str:
        def taken(name):
            return self.model.dataset(name) if kind == "base_query" else self.model.get(kind, name)
        name, n = base, 2
        while taken(name):
            name, n = f"{base}_{n}", n + 1
        return name

    def dataset(self, table: dict) -> dict:
        # Only a raw binding stands for the table: a filtered or distinct dataset reads a subset of its rows.
        bound = [ds for ds in self.model.tables(self.domain)
                 if ds["connection"] == config.CONNECTION and
                 ds["source"].split(".")[-1].casefold() == table["name"].casefold()]
        matches = [ds for ds in bound if is_raw(ds)]
        if len(matches) > 1:
            raise Unsupported(f"Multiple datasets bind {table['name']}. Select an unambiguous binding.")
        if matches:
            ds = matches[0]
        elif any(ds.get("filter") and not ds.get("distinct") for ds in bound):
            ds = next(ds for ds in bound if ds.get("filter"))
            raise Unsupported(f"{ds['label']} has an approved dataset filter. Its raw rows require review.")
        else:
            ds = discovered_dataset(table, self.domain, self.model)
            if self.model.dataset(ds["name"]):
                raise Unsupported("The physical binding collides with a different catalog identifier")
            if len({f["name"] for f in ds["fields"]}) != len(ds["fields"]):
                raise Unsupported(f"Column identifiers collide in {table['name']}. Create explicit field bindings.")
            self.put("dataset", ds)
        self.use(f"dataset:{ds['name']}")
        return ds

    def relationship(self, owner: str, target: str, pairs: list[tuple[str, str]], left: bool) -> str:
        """An equi-join from `owner` to `target`. Reuses a relationship with the same field pairs."""
        for rel in self.model.relationships_between(owner, target):
            if self.model.join_pairs(rel, owner) == pairs:
                return self.use(f"relationship:{rel['name']}")
        o, t = self.model.dataset(owner), self.model.dataset(target)
        name = self.unique("relationship", f"{owner}_to_{target}")
        # How many rows match on each side is unverified, so the relationship starts as many-to-many:
        # showing the related rows then always states that one row may become several.
        return self.put("relationship", {
            "name": name, "domain": self.domain, "label": f"{o['label']} to {t['label']}",
            "from": owner, "to": target, "from_columns": [a for a, _ in pairs], "to_columns": [b for _, b in pairs],
            "cardinality": "many_to_many", "join_type": "left_outer" if left else "inner"})

    def metric(self, label: str, home: str, expression: str, question: str) -> str:
        for m in self.model.all("metric"):
            if m["domain"] == self.domain and m["dataset"] == home and m["expression"].get("sql") == expression:
                return self.use(f"metric:{m['name']}")
        name = self.unique("metric", slug(label))
        return self.put("metric", {"name": name, "domain": self.domain, "label": label, "dataset": home,
                                   "description": f"Observed in “{question}”.",
                                   "expression": {"sql": expression}, "datatype": "Integer"})

    def base_query(self, label: str, sql: str, dialect: str, fields: list[dict], meaning: str) -> str:
        for bq in self.model.all("base_query"):
            if bq["domain"] == self.domain and bq["source"] == sql and bq["dialect"] == dialect:
                return self.use(f"base_query:{bq['name']}")
        name = self.unique("base_query", slug(label))
        return self.put("base_query", {
            "name": name, "domain": self.domain, "label": label, "connection": config.CONNECTION,
            "source": sql, "dialect": dialect, "row_meaning": meaning, "fields": fields,
            "primary_key": [f["name"] for f in fields], "settings": {"default_columns": [f["name"] for f in fields]}})


class Lowering:
    def __init__(self, candidates: Candidates, tables: dict[str, dict]):
        self.c, self.tables = candidates, tables
        self.aliases: dict[str, dict] = {}

    def source(self, node) -> str:
        if not isinstance(node, exp.Table):
            raise Unsupported("This source is a derived query or function")
        only(node, "this", "db", "alias")
        if node.args.get("alias"):
            only(node.args["alias"], "this")
        ds = self.tables[node.name.casefold()]
        if ds in self.aliases.values() or node.alias_or_name.casefold() in self.aliases:
            raise Unsupported("Repeated source occurrences require a SQL-backed recipe")
        self.aliases[node.alias_or_name.casefold()] = ds
        return ds["name"]

    def column(self, node) -> tuple[str, str]:
        if isinstance(node, exp.Case):
            raise Unsupported("A CASE expression is kept in the reviewed SQL")
        if not isinstance(node, exp.Column) or node.is_star:
            raise Unsupported("Expected a directly bound column")
        alias, name = node.table.casefold(), node.name.casefold()
        datasets = [ds for a, ds in self.aliases.items() if not alias or a == alias]
        choices = [(ds["name"], f["name"]) for ds in datasets for f in ds["fields"]
                   if (field_column(f) or "").casefold() == name]
        if len(choices) != 1:
            raise Unsupported(f"Column {node.name} needs an unambiguous raw field binding")
        self.c.use(f"dataset:{choices[0][0]}/fields/{choices[0][1]}")
        return choices[0]

    def site(self, term) -> Site:
        if isinstance(term, exp.EQ):
            right, op = [term.right], "equals"
        elif isinstance(term, exp.In):
            only(term, "this", "expressions")
            right, op = term.expressions, "in"
        else:
            raise Unsupported("The filter uses an expression outside the modeled subset")
        dataset, field = self.column(term.this)
        if not right or any(not isinstance(v, exp.Literal) for v in right):
            raise Unsupported("Expected a comparison with source literals")
        if op == "in":
            # Positive IN over scalar literals has set membership semantics.
            right = sorted({(v.is_string, v.this): v for v in right}.values(), key=lambda v: (v.is_string, v.this))
        spans = tuple((v.meta["start"], v.meta["end"] + 1) for v in right if "start" in v.meta)
        return Site(dataset, field, op, tuple((v.this, v.is_string) for v in right), spans)

    def join(self, target: str, terms, left: bool) -> str:
        pairs, owners = [], set()
        for term in terms:
            if not isinstance(term, exp.EQ):
                raise Unsupported("The relationship includes a non-equality condition")
            a, b = self.column(term.left), self.column(term.right)
            if a[0] == target:
                a, b = b, a
            if a[0] == target or b[0] != target:
                raise Unsupported("The relationship cannot bind both sides of its comparison")
            owners.add(a[0])
            pairs.append((a[1], b[1]))
        if not pairs:
            raise Unsupported("A relationship requires an explicit matching condition")
        if len(owners) != 1:
            raise Unsupported("A lookup that depends on several datasets is kept in the reviewed SQL")
        return self.c.relationship(owners.pop(), target, pairs, left)

    def metric(self, tree, question, dialect):
        only(tree, "expressions", "from_", "where")
        if len(tree.expressions) != 1 or not isinstance(tree.expressions[0].unalias(), exp.Count):
            raise Unsupported("The outer projection requires a SQL-backed recipe")
        count = tree.expressions[0].unalias()
        alias = tree.expressions[0].alias or None
        only(count, "this", "big_int")
        if isinstance(tree.args["from_"].this, exp.Table) and isinstance(count.this, exp.Column) and not count.args.get("big_int"):
            home = self.source(tree.args["from_"].this)
            dataset, field = self.column(count.this)
            sites = [self.site(term) for term in parts(tree.args.get("where"))]
            expression = f"COUNT({dataset}.{field})"
            label = "Count of " + self.c.model.field(dataset, field)["label"].lower()
            if sites:
                expression += " FILTER (WHERE " + " AND ".join(s.predicate() for s in sites) + ")"
                label += " where " + " and ".join(
                    f"{self.c.model.field(s.dataset, s.field)['label'].lower()} {'is' if s.operator == 'equals' else 'in'} {s.text()}"
                    for s in sites)
            metric = self.c.metric(label, home, expression, question)
            return {"type": "metric", "metrics": [{"metric": metric.split(":", 1)[1], "alias": alias}]}, []
        if not isinstance(count.this, exp.Star) or count.args.get("big_int"):
            raise Unsupported("Only COUNT(*) over a distinct projection is modeled")
        sub = tree.args["from_"].this
        if not isinstance(sub, exp.Subquery) or not isinstance(sub.this, exp.Select) or not sub.alias:
            raise Unsupported("Expected a named DISTINCT subquery")
        only(sub, "this", "alias")
        inner = sub.this
        only(inner, "expressions", "from_", "where", "distinct")
        if not inner.args.get("distinct") or any(inner.args["distinct"].args.values()):
            raise Unsupported("Expected a SELECT DISTINCT projection")
        if not inner.args.get("from_"):
            raise Unsupported("The distinct projection needs a bound source")
        self.source(inner.args["from_"].this)
        fields, labels = [], []
        for output in inner.expressions:
            dataset, field = self.column(output.unalias())
            bound = self.c.model.field(dataset, field)
            name = output.alias_or_name
            fields.append({"name": slug(name), "label": bound["label"], "expression": column_expression(name),
                           "datatype": bound.get("datatype"), "value_mapping": bound.get("value_mapping")})
            labels.append(bound["label"])
        for term in parts(inner.args.get("where")):
            self.site(term)  # only modelled comparisons are accepted inside the counted rows
        if len({f["name"] for f in fields}) != len(fields):
            raise Unsupported("The counted columns need distinct names")
        where = tree.args.get("where")
        if where is not None and not isinstance(where.this, exp.Exists):
            raise Unsupported("Expected an outer EXISTS eligibility predicate")
        # The counted rows are the query without its COUNT: a base query whose key is the distinct tuple.
        rows = tree.copy()
        rows.set("expressions", [exp.Column(this=exp.Star(), table=exp.to_identifier(sub.alias))])
        for table in rows.find_all(exp.Table):
            ds = self.tables.get(table.name.casefold())
            if ds is not None:
                table.set("db", None)
                table.set("catalog", None)
                table.set("this", exp.to_identifier(ds["source"].split(".")[-1]))
        sql = rows.sql(dialect=dialect, pretty=True)
        shown = [v.lower() for v in labels]
        # The full list stays in the base query's row meaning; the label names the first few.
        distinct = "Distinct " + (", ".join(shown) if len(shown) <= 3 else f"{', '.join(shown[:2])} and {len(shown) - 2} more")
        base = self.c.base_query(distinct, sql, dialect, [{k: v for k, v in f.items() if v is not None} for f in fields],
                                 "One distinct combination of " + ", ".join(labels))
        metric = self.c.metric("Count of " + distinct[0].lower() + distinct[1:], base.split(":", 1)[1],
                               "COUNT(*)", question)
        return {"type": "metric", "metrics": [{"metric": metric.split(":", 1)[1], "alias": alias}]}, []

    def detail(self, tree):
        only(tree, "expressions", "from_", "joins", "where", "distinct")
        if tree.args.get("distinct") and any(tree.args["distinct"].args.values()):
            raise Unsupported("DISTINCT ON requires SQL-backed evaluation")
        base = self.source(tree.args["from_"].this)
        include: list[dict] = []
        by_target: dict[str, dict] = {}
        for join in tree.args.get("joins", []):
            only(join, "this", "side", "kind", "on")
            if join.side not in ("", "LEFT") or join.kind not in ("", "OUTER", "INNER"):
                raise Unsupported("This join type requires a SQL-backed recipe")
            target = self.source(join.this)
            rel = self.join(target, _conjuncts(join.args.get("on")), join.side == "LEFT")
            step = {"relationship": rel.split(":", 1)[1], "columns": [], "keep_unmatched": join.side == "LEFT"}
            include.append(step)
            by_target[target] = step
        columns, order = [], []
        for output in tree.expressions:
            value = output.unalias()
            if value.is_star:
                raise Unsupported("SELECT * is kept in the reviewed SQL")
            dataset, field = self.column(value)
            if dataset == base:
                columns.append(field)
                order.append(-1)
            else:
                by_target[dataset]["columns"].append(field)
                order.append(include.index(by_target[dataset]))
        if order != sorted(order):
            raise Unsupported("Columns of joined datasets are interleaved with the base columns")
        if any(not step["columns"] for step in include):
            raise Unsupported("A join that only filters rows is kept in the reviewed SQL")
        sites = [self.site(t) for t in parts(tree.args.get("where"))]
        if any(s.dataset != base for s in sites):
            raise Unsupported("A filter on a joined dataset is kept in the reviewed SQL")
        query = {"type": "rows", "dataset": base, "columns": columns, "distinct": bool(tree.args.get("distinct")),
                 "filters": [s.filter() for s in sites], "include": include}
        return query, sites


def lower(candidates: Candidates, analysis: Analysis, sql: str, question: str, metadata: list[dict]):
    """(mode, semantic query or None, filter sites, issues). Never publish a partially lowered query."""
    if analysis.errors or analysis.restrictions:
        return "evidence_only", None, [], analysis.errors + analysis.restrictions
    assets = {t["name"].casefold(): t for t in metadata}
    try:
        datasets = {name.casefold(): candidates.dataset(assets[name.casefold()]) for name in analysis.tables}
    except Unsupported as exc:
        return "evidence_only", None, [], [str(exc)]
    work = Candidates(candidates.model.copy(), candidates.domain)
    lowering = Lowering(work, datasets)
    tree = parsed(sql, analysis.dialect)
    try:
        if not isinstance(tree, exp.Select) or not tree.args.get("from_"):
            raise Unsupported("This query needs an exact SQL implementation")
        if isinstance(tree.args["from_"].this, exp.Subquery) or (
                len(tree.expressions) == 1 and isinstance(tree.expressions[0].unalias(), exp.Count)):
            query, sites = lowering.metric(tree, question, analysis.dialect)
        else:
            query, sites = lowering.detail(tree)
    except Unsupported as exc:
        return "verified_sql_backed", None, recipe_inputs(candidates, sql, analysis.dialect, analysis), [str(exc)]
    candidates.model, candidates.used = work.model, candidates.used | work.used
    return "fully_modeled", query, sites, []


def recipe_inputs(candidates: Candidates, sql: str, dialect: str, analysis: Analysis) -> list[Site]:
    """Literal equalities in a top-level, conjunctive WHERE over physical sources, as parameter candidates."""
    tree = parsed(sql, dialect)
    if not isinstance(tree, exp.Select) or not tree.args.get("where") or not tree.args.get("from_"):
        return []
    lowering = Lowering(Candidates(candidates.model, candidates.domain), {})
    bound_sources = analysis.scopes[-1].sources if analysis.scopes else {}
    for node in [tree.args["from_"].this, *(j.this for j in tree.args.get("joins", []))]:
        if not isinstance(node, exp.Table) or not isinstance(bound_sources.get(node.alias_or_name.casefold()), str):
            return []
        ds = next((d for d in candidates.model.tables(candidates.domain)
                   if d["source"].split(".")[-1].casefold() == node.name.casefold()), None)
        if not ds:
            return []
        lowering.aliases[node.alias_or_name.casefold()] = ds
    sites = []
    for term in parts(tree.args.get("where")):
        if not isinstance(term, exp.EQ) or not isinstance(term.left, exp.Column) or not isinstance(term.right, exp.Literal):
            continue
        try:
            site = lowering.site(term)
        except Unsupported:
            continue
        if site.can_be_input:
            sites.append(site)
    return sites
