"""Recognize bounded relational shapes in reviewed SQL and express them with catalog objects.

Lowering turns one reviewed query into:

- datasets for its source tables, relationships for its equi-joins, and a metric for its count (with a
  distinct dataset holding the counted rows when the count is over distinct tuples of one table);
- the typed semantic query that reproduces the SQL from those objects. Validation compiles it and
  compares its result with the reviewed SQL; the verified query itself always runs as written;
- the literal comparisons it filters on, which reviewers may turn into parameters.

Anything outside the modelled subset is left to the reviewed SQL, never partially rewritten.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from sqlglot import exp

from .. import config, expressions as ex
from ..extract import _conjuncts, discovered_dataset
from .. import lookups
from ..lookups import keyed, slug
from ..model import Model, field_column, is_raw
from ..models import element_id, normalize
from .analysis import Analysis, parsed


class Unsupported(ValueError):
    """Retain the artifact and offer an explicitly reviewed implementation mode."""


def only(node: exp.Expression, *keys: str):
    unexpected = [k for k, v in node.args.items() if v and k not in keys]
    if unexpected:
        raise Unsupported(f"{node.key} with {', '.join(unexpected)} requires a SQL-backed recipe")


def parts(node):
    return _conjuncts(node.this) if node is not None else []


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


class Join(NamedTuple):
    """An equi-join of the reviewed SQL onto `target`: each term is (owner dataset, its field, target field)."""
    target: str
    left: bool
    terms: list[tuple[str, str, str]]

    @property
    def owners(self) -> set[str]:
        return {owner for owner, _, _ in self.terms}


class Hop(NamedTuple):
    """A join of the reviewed SQL, followed from `near` to the one row of `far` that matches."""
    near: str
    far: str
    pairs: list[tuple[str, str]]  # (field of near, field of far)
    join: Join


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
            return self.model.dataset(name) if kind == "dataset" else self.model.get(kind, name)
        name, n = base, 2
        while taken(name):
            name, n = f"{base}_{n}", n + 1
        return name

    def dataset(self, table: dict) -> dict:
        # Only a raw binding stands for the table: a filtered or distinct dataset reads a subset of its rows.
        bound = [ds for ds in self.model.datasets(self.domain)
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

    def relationship(self, owner: str, target: str, pairs: list[tuple[str, str]], left: bool, one: bool = False) -> str:
        """An equi-join from `owner` to `target`. Reuses a relationship with the same field pairs. `one` says the
        target is matched on its declared key, so each owner row has one of its rows: a lookup can follow it."""
        o, t = self.model.dataset(owner), self.model.dataset(target)
        for rel in self.model.relationships_between(owner, target):
            if self.model.join_pairs(rel, owner) == pairs:
                if one and not self.model.keeps_grain(rel, owner):
                    raise Unsupported(f"“{rel['label']}” is not declared many to one from {o['label']}, which a lookup "
                                      f"of {t['label']} needs. {t['label']} is matched on its key: correct the "
                                      "relationship, then run this again")
                return self.use(f"relationship:{rel['name']}")
        name = self.unique("relationship", f"{owner}_to_{target}")
        # Unless the target is matched on its key, how many rows match on each side is unverified, so the
        # relationship starts as many-to-many: showing the related rows then always states that one row may
        # become several.
        return self.put("relationship", {
            "name": name, "domain": self.domain, "label": f"{o['label']} to {t['label']}",
            "from": owner, "to": target, "from_columns": [a for a, _ in pairs], "to_columns": [b for _, b in pairs],
            "cardinality": "many_to_one" if one else "many_to_many", "join_type": "left_outer" if left else "inner"})

    def lookup_field(self, home: str, via: list[str], field: str) -> str:
        """The name of a lookup field of `home` that reads `field` of the row the relationships `via` reach.
        Reuses a field of `home` that is this lookup."""
        h = self.model.dataset(home)
        name, added = lookups.make(self.model, h, via, field)
        if added:
            self.model.put("dataset", home, normalize("dataset", {**h, "fields": [*h["fields"], added]}))
        for rel in via:
            self.use(f"relationship:{rel}")
        return self.use(f"dataset:{home}/fields/{name}").rsplit("/", 1)[1]

    def calculated_field(self, dataset: str, expression: dict, compared: tuple[str, str], read: list[str]) -> str:
        """The name of the field of `dataset` that holds `expression`, a value a join compares with the field
        `compared` (dataset, field) of another dataset. Reuses a field with that expression."""
        ds, other = self.model.dataset(dataset), self.model.dataset(compared[0])
        labels = [self.model.field(dataset, f)["label"] for f in dict.fromkeys(read)]
        field, new = lookups.calculated(ds["fields"], expression, self.model.field(*compared), other["label"], labels)
        if new:
            self.model.put("dataset", dataset, normalize("dataset", {**ds, "fields": [*ds["fields"], field]}))
        return self.use(f"dataset:{dataset}/fields/{field['name']}").rsplit("/", 1)[1]

    def metric(self, label: str, home: str, expression: str, question: str) -> str:

        for m in self.model.all("metric"):
            if m["domain"] == self.domain and m["dataset"] == home and m["expression"].get("sql") == expression:
                return self.use(f"metric:{m['name']}")
        name = self.unique("metric", slug(label))
        return self.put("metric", {"name": name, "domain": self.domain, "label": label, "dataset": home,
                                   "description": f"Observed in “{question}”.",
                                   "expression": {"sql": expression}, "datatype": "Integer"})

    def distinct_dataset(self, label: str, source: dict, fields: list[dict], where: str | None, meaning: str) -> str:
        """Distinct rows of one table: the counted rows of a COUNT(*) over SELECT DISTINCT. Every field is the key."""
        expected = {"source": source["source"], "connection": source["connection"], "distinct": True,
                    "filter": {"sql": where, "dialects": []} if where else None,
                    "fields": [f.get("expression") for f in fields]}
        for ds in self.model.datasets(self.domain):
            if ({"source": ds["source"], "connection": ds["connection"], "distinct": bool(ds.get("distinct")),
                 "filter": ds.get("filter"), "fields": [f.get("expression") for f in ds["fields"]]} == expected):
                return self.use(f"dataset:{ds['name']}")
        name = self.unique("dataset", slug(label))
        return self.put("dataset", {
            "name": name, "domain": self.domain, "label": label, "connection": source["connection"],
            "source": source["source"], "distinct": True, "filter": {"sql": where} if where else None,
            "row_meaning": meaning, "fields": fields, "primary_key": [f["name"] for f in fields],
            "settings": {"default_columns": [f["name"] for f in fields]}})


class Lowering:
    def __init__(self, candidates: Candidates, tables: dict[str, dict], dialect: str | None = None):
        self.c, self.tables, self.dialect = candidates, tables, dialect
        self.aliases: dict[str, dict] = {}
        self.calculated: set[tuple[str, str]] = set()  # (dataset, field) of the calculated values joins compare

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

    def side(self, node, other) -> tuple[str, str]:
        """One side of a join condition as (dataset, field): a bound column, or a value calculated from the columns
        of one table, which becomes a calculated field of that table's dataset, named after the column it is
        compared with."""
        columns = [] if isinstance(node, exp.Column) or not isinstance(other, exp.Column) else list(node.find_all(exp.Column))
        if not columns or node.find(exp.Select, exp.Subquery, exp.AggFunc, exp.Window):
            return self.column(node)  # a column, or what is not a value of one row: refused with its reason
        read = [self.column(c) for c in columns]
        compared = self.column(other)
        if len({dataset for dataset, _ in read}) != 1:
            raise Unsupported("A value calculated from several datasets is kept in the reviewed SQL")
        dataset = read[0][0]
        if dataset == compared[0]:
            raise Unsupported("The relationship cannot bind both sides of its comparison")
        field = self.c.calculated_field(dataset, ex.of_row(node, self.dialect), compared, [f for _, f in read])
        self.calculated.add((dataset, field))
        return dataset, field

    def terms(self, target: str, conditions) -> list[tuple[str, str, str]]:
        """[(owner dataset, its field, target field)] of the equalities that join `target`."""
        found = []
        for term in conditions:
            if not isinstance(term, exp.EQ):
                raise Unsupported("The relationship includes a non-equality condition")
            a, b = self.side(term.left, term.right), self.side(term.right, term.left)
            if a[0] == target:
                a, b = b, a
            if a[0] == target or b[0] != target:
                raise Unsupported("The relationship cannot bind both sides of its comparison")
            found.append((a[0], a[1], b[1]))
        if not found:
            raise Unsupported("A relationship requires an explicit matching condition")
        return found

    def keyed(self, dataset: str, fields: list[str]) -> bool:
        """Whether `fields` are a declared key of the dataset: at most one of its rows holds given values of them."""
        return keyed(self.c.model.dataset(dataset), fields)

    def reach(self, home: str, joins: list[Join], undeclared: list[str]) -> dict[str, list[Hop]]:
        """The datasets a lookup field of `home` can read, each with the joins to follow: every hop lands on a
        dataset matched on its declared key, so it reaches one row. A join that fails only for want of such a
        key is added to `undeclared`."""
        found: dict[str, list[Hop]] = {home: []}
        grown = True
        while grown:
            grown = False
            for join in joins:
                if len(join.owners) != 1:
                    continue
                (owner,) = join.owners
                for near, far, pairs in ((owner, join.target, [(mine, theirs) for _, mine, theirs in join.terms]),
                                         (join.target, owner, [(theirs, mine) for _, mine, theirs in join.terms])):
                    if near not in found or far in found or len(found[near]) >= lookups.MAX_STEPS:
                        continue
                    if near == join.target and join.left:
                        continue  # followed against a LEFT JOIN, the rows it keeps without a match would be lost
                    key = [theirs for _, theirs in pairs]
                    if self.keyed(far, key):
                        found[far] = [*found[near], Hop(near, far, pairs, join)]
                        grown = True
                    else:
                        labels = ", ".join(self.c.model.field(far, f)["label"] for f in key)
                        undeclared.append(f"{labels} of {self.c.model.dataset(far)['label']}")
        return found

    def told_from(self, base: str, joins: list[Join]) -> tuple[str, dict[str, list[Hop]]]:
        """(home, routes): the dataset the typed query starts from, and for each dataset a lookup field of the
        home reads, the joins that lead to it.

        A typed query reaches one relationship from its home. A join keyed by several datasets (a lookup by a
        code of one, a state of another and a type calculated from a third), or by a joined dataset, is therefore
        told from a dataset that holds one row of each of the others, reached through declared keys in at most
        three steps: the home reads their parts of the key as lookup fields, and the join is one relationship
        away. Without such a dataset the query stays reviewed SQL; with every join keyed by the FROM table alone
        it is told from that table, as written."""
        if all(j.owners <= {base} for j in joins):
            return base, {}
        undeclared: list[str] = []
        for home in [base, *(j.target for j in joins)]:
            found = self.reach(home, joins, undeclared)
            # The FROM table keeps the query, or hands it to a table that holds one of its rows.
            needed = {base} - {home}
            for join in joins:
                if len(join.owners) > 1:
                    needed |= join.owners - {home}
            if not needed <= set(found) or any(len(j.owners) > 1 and j.target == home for j in joins):
                continue
            routes = {hop.far: found[hop.far] for dataset in needed for hop in found[dataset]}
            followed = {id(hop.join) for route in routes.values() for hop in route}
            # Every other join starts at the home, so the typed query reaches it in one relationship.
            if any(len(j.owners) == 1 and id(j) not in followed and (j.owners != {home} or j.target in routes) for j in joins):
                continue
            return home, routes
        reason = "A lookup that depends on several datasets is kept in the reviewed SQL"
        if undeclared:
            reason += ". To model it, declare a key: " + ", or ".join(dict.fromkeys(undeclared))
        raise Unsupported(reason)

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
        source = self.c.model.dataset(self.source(inner.args["from_"].this))
        # The counted rows are distinct combinations of columns of one table, after the inner filter.
        fields, labels, outputs = [], [], {}
        for output in inner.expressions:
            dataset, field = self.column(output.unalias())
            bound = self.c.model.field(dataset, field)
            name = slug(output.alias_or_name)
            fields.append({k: v for k, v in {
                "name": name, "label": bound["label"], "expression": bound["expression"],
                "datatype": bound.get("datatype"), "value_mapping": bound.get("value_mapping")}.items() if v is not None})
            labels.append(bound["label"])
            outputs[output.alias_or_name.casefold()] = name
        if len(set(outputs.values())) != len(fields):
            raise Unsupported("The counted columns need distinct names")
        conditions = []
        for term in parts(inner.args.get("where")):
            site = self.site(term)  # only modelled comparisons are accepted inside the counted rows
            column = field_column(self.c.model.field(site.dataset, site.field))
            literals = [sql_literal(t, is_string) for t, is_string in site.members]
            conditions.append(f"{column} = {literals[0]}" if site.operator == "equals"
                              else f"{column} IN ({', '.join(literals)})")
        related = self.eligibility(tree.args.get("where"), sub.alias.casefold(), outputs)
        shown = [v.lower() for v in labels]
        # The full list stays in the dataset's row meaning; the label names the first few.
        distinct = "Distinct " + (", ".join(shown) if len(shown) <= 3 else f"{', '.join(shown[:2])} and {len(shown) - 2} more")
        rows = self.c.distinct_dataset(distinct, source, fields, " AND ".join(conditions) or None,
                                       "One distinct combination of " + ", ".join(labels))
        home = rows.split(":", 1)[1]
        steps = []
        for target, pairs, sites in related:
            rel = self.c.relationship(home, target, [(outputs[a], b) for a, b in pairs], False)
            steps.append({"relationship": rel.split(":", 1)[1], "exists": True, "where": [s.filter() for s in sites]})
        metric = self.c.metric("Count of " + distinct[0].lower() + distinct[1:], home, "COUNT(*)", question)
        query = {"type": "metric", "metrics": [{"metric": metric.split(":", 1)[1], "alias": alias}]}
        if steps:
            query["related"] = steps
        return query, []

    def eligibility(self, where, alias: str, outputs: dict[str, str]):
        """An outer `WHERE EXISTS (SELECT ... FROM t WHERE t.x = alias.y AND t.z = 'lit')`: keep counted rows that
        have a match in one table. Returns [(target dataset, [(output column, target field)], [literal sites])]."""
        if where is None:
            return []
        if not isinstance(where.this, exp.Exists) or not isinstance(where.this.this, exp.Select):
            raise Unsupported("Expected an outer EXISTS eligibility predicate")
        probe = where.this.this
        only(probe, "expressions", "from_", "where")
        target = self.source(probe.args["from_"].this)
        pairs, sites = [], []
        for term in parts(probe.args.get("where")):
            if isinstance(term, exp.EQ) and any(isinstance(side, exp.Column) and side.table.casefold() == alias
                                                for side in (term.left, term.right)):
                outer, mine = (term.left, term.right) if term.left.table.casefold() == alias else (term.right, term.left)
                if outer.name.casefold() not in outputs:
                    raise Unsupported(f"{outer.name} is not one of the counted columns")
                dataset, field = self.column(mine)
                if dataset != target:
                    raise Unsupported("The eligibility match must compare the counted rows with one table")
                pairs.append((outer.name.casefold(), field))
                continue
            site = self.site(term)
            if site.dataset != target:
                raise Unsupported("The eligibility filter must be on the matched table")
            sites.append(site)
        if not pairs:
            raise Unsupported("The eligibility predicate needs an equality with the counted rows")
        return [(target, pairs, sites)]

    def detail(self, tree):
        only(tree, "expressions", "from_", "joins", "where", "distinct")
        if tree.args.get("distinct") and any(tree.args["distinct"].args.values()):
            raise Unsupported("DISTINCT ON requires SQL-backed evaluation")
        base = self.source(tree.args["from_"].this)
        joins: list[Join] = []
        for join in tree.args.get("joins", []):
            only(join, "this", "side", "kind", "on")
            if join.side not in ("", "LEFT") or join.kind not in ("", "OUTER", "INNER"):
                raise Unsupported("This join type requires a SQL-backed recipe")
            target = self.source(join.this)
            joins.append(Join(target, join.side == "LEFT", self.terms(target, _conjuncts(join.args.get("on")))))
        home, routes = self.told_from(base, joins)
        label = {name: self.c.model.dataset(name)["label"] for name in [base, *(j.target for j in joins)]}
        hops = {id(hop.join): hop for route in routes.values() for hop in route}  # each once, nearest first
        optional = {join.target for join in joins if join.left}
        for join in joins:
            for owner, field, _ in join.terms:
                if owner in routes and owner in optional and (owner, field) in self.calculated:
                    # SQL computes the value from NULLs for a row with no match, and it may still match; a lookup
                    # of the calculated field reads no value there.
                    raise Unsupported(f"A key calculated from {label[owner]}, which the query joins with LEFT JOIN, "
                                      "is kept in the reviewed SQL")
        # A hop is a relationship that is many to one from the near side, since the far side is matched on its
        # key. The home's lookup fields follow them, and a hop from the home also adds the columns it shows.
        followed = {(hop.near, hop.far): self.c.relationship(hop.near, hop.far, hop.pairs, hop.join.left, one=True)
                    for hop in hops.values()}
        include: list[dict] = []
        by_dataset: dict[str, dict] = {}
        for join in joins:
            hop = hops.get(id(join))
            if hop and hop.near != home:
                continue  # further than one relationship from the home: read by its lookup fields only
            if hop:
                rel, other = followed[hop.near, hop.far], hop.far
            else:
                pairs = [(field if owner == home else self.c.lookup_field(
                    home, [followed[h.near, h.far].split(":", 1)[1] for h in routes[owner]], field), theirs)
                    for owner, field, theirs in join.terms]
                rel = self.c.relationship(home, join.target, pairs, join.left)
                other = join.target
            step = {"relationship": rel.split(":", 1)[1], "columns": [], "keep_unmatched": join.left}
            include.append(step)
            by_dataset[other] = step
        # A dataset further away shows no column, and its inner join drops a row with no match there. The typed
        # query drops that row too only when an inner join is keyed by a value read from it.
        relied = {hop.far for join in joins if not join.left and id(join) not in hops
                  for owner in join.owners - {home} for hop in routes[owner]}
        for far, route in routes.items():
            if len(route) > 1 and not route[-1].join.left and far not in relied:
                raise Unsupported("A join that only filters rows is kept in the reviewed SQL")
        columns, order, shown = [], [], []
        for output in tree.expressions:
            value = output.unalias()
            if value.is_star:
                raise Unsupported("SELECT * is kept in the reviewed SQL")
            dataset, field = self.column(value)
            if dataset != home and dataset not in by_dataset:
                raise Unsupported(f"A column of {label[dataset]}, which is more than one relationship from "
                                  f"{label[home]}, is kept in the reviewed SQL")
            shown.append((dataset, field))
            if dataset == home:
                columns.append(field)
                order.append(-1)
            else:
                by_dataset[dataset]["columns"].append(field)
                order.append(include.index(by_dataset[dataset]))
        if home == base and order != sorted(order):
            raise Unsupported("Columns of joined datasets are interleaved with the base columns")
        if home != base:
            # Told from another table than FROM, the typed query lists its columns in another order than the SQL.
            # Validation pairs them by table column, which needs each shown once and one of the home's own.
            if len(set(shown)) != len(shown):
                raise Unsupported("A column shown twice is kept in the reviewed SQL")
            if not columns:
                raise Unsupported(f"The query shows no column of {self.c.model.dataset(home)['label']}, "
                                  "the dataset its rows come from")
        if any(not step["columns"] for step in include):
            raise Unsupported("A join that only filters rows is kept in the reviewed SQL")
        sites = [self.site(t) for t in parts(tree.args.get("where"))]
        filters = []
        for site in sites:
            if site.dataset == home:
                filters.append(site.filter())
            elif (site.dataset, False) in {(hop.far, hop.join.left) for hop in hops.values() if hop.near == home}:
                # An inner join keeps the rows whose parent passes the filter, as the WHERE clause does.
                by_dataset[site.dataset].setdefault("where", []).append(site.filter())
            else:
                raise Unsupported("A filter on a joined dataset is kept in the reviewed SQL")
        query = {"type": "rows", "dataset": home, "columns": columns, "distinct": bool(tree.args.get("distinct")),
                 "filters": filters, "include": include}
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
    lowering = Lowering(work, datasets, analysis.dialect)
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
        ds = next((d for d in candidates.model.datasets(candidates.domain)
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
