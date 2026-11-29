"""Recognize bounded relational shapes without rewriting unsupported SQL."""
from __future__ import annotations

from sqlglot import exp

from .. import config, refs
from ..extract import _conjuncts, discovered_dataset
from ..model import Model
from ..models import normalize
from .analysis import Analysis, fingerprint, parsed
from .contracts import (
    Column, ColumnCount, CountMetric, Detail, Equality, Join, MappedColumn, MatchingRule, MatchUse,
    Membership, Projection, SqlValue, TupleMetric, ValueFilter,
)


class Unsupported(ValueError):
    """Retain the artifact and offer an explicitly reviewed implementation mode."""


def only(node: exp.Expression, *keys: str):
    unexpected = [k for k, v in node.args.items() if v and k not in keys]
    if unexpected:
        raise Unsupported(f"{node.key} with {', '.join(unexpected)} requires a SQL-backed recipe")


def parts(node):
    return _conjuncts(node.this) if node is not None else []


class Candidates:
    """One evolving proposal model shared by all queries in a reconciliation pass."""

    def __init__(self, model: Model, domain: str):
        self.model, self.domain = model, domain
        self.used: set[str] = set()

    def put(self, kind: str, body: dict) -> str:
        eid = body["id"]
        if not self.model.get(kind, eid):
            self.model.put(kind, eid, normalize(kind, body))
        return self.use(f"{kind}:{eid}")

    def use(self, ref: str) -> str:
        self.used.add(ref)
        return ref

    def rule(self, spec, label: str) -> str:
        contract = spec.model_dump(mode="json")
        for rule in self.model.all("rule"):
            stored = rule["contract"]
            if isinstance(spec, TupleMetric) and stored.get("kind") == spec.kind:
                stored = {**stored, "grain_scope": spec.grain_scope, "compatible_dimensions": spec.compatible_dimensions}
            if rule["domain"] == self.domain and stored == contract:
                return self.use(f"rule:{rule['id']}")
        eid = spec.kind + "_" + fingerprint([self.domain, contract])[:20]
        if self.model.get("rule", eid):
            raise Unsupported("An existing definition has changed. Its original identifier needs review.")
        return self.put("rule", {"id": eid, "label": label, "domain": self.domain, "contract": contract})

    def dataset(self, table: dict) -> dict:
        matches = [ds for ds in self.model.datasets(self.domain)
                   if ds["source"]["connection"] == config.CONNECTION and
                   (ds["source"].get("table") or "").casefold() == table["name"].casefold()]
        if len(matches) > 1:
            raise Unsupported(f"Multiple datasets bind {table['name']}. Select an unambiguous binding.")
        if matches:
            ds = matches[0]
            if ds.get("population"):
                raise Unsupported(f"{ds['label']} has an approved population. Its raw rows require review.")
        else:
            ds = discovered_dataset(table, self.domain)
            if self.model.get("dataset", ds["id"]):
                ds["id"] += "_" + fingerprint([self.domain, config.CONNECTION, table["name"]])[:12]
            if self.model.get("dataset", ds["id"]):
                raise Unsupported("The physical binding collides with a different catalog identifier")
            if len({f["id"] for f in ds["fields"]}) != len(ds["fields"]):
                raise Unsupported(f"Column identifiers collide in {table['name']}. Create explicit field bindings.")
            self.put("dataset", ds)
        self.use(f"dataset:{ds['id']}")
        return ds


class Lowering:
    def __init__(self, candidates: Candidates, tables: dict[str, dict]):
        self.c, self.tables = candidates, tables
        self.aliases: dict[str, dict] = {}
        self.derived: dict[tuple[str, str], MappedColumn] = {}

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
        return ds["id"]

    def column(self, node) -> MappedColumn:
        if not isinstance(node, exp.Column) or node.is_star:
            raise Unsupported("Expected a directly bound column")
        alias, name = node.table.casefold(), node.name.casefold()
        if (alias, name) in self.derived:
            return self.derived[alias, name]
        datasets = [ds for a, ds in self.aliases.items() if not alias or a == alias]
        choices = [MappedColumn(dataset=ds["id"], field=f["id"]) for ds in datasets for f in ds["fields"]
                   if (f.get("source") or "").casefold() == name and not f.get("calculated")]
        if len(choices) != 1:
            raise Unsupported(f"Column {node.name} needs an unambiguous raw field binding")
        return choices[0]

    def operand(self, node) -> MappedColumn:
        if not isinstance(node, exp.Case):
            return self.column(node)
        only(node, "ifs")
        field = None
        values = []
        for branch in node.args["ifs"]:
            when, then = branch.this, branch.args["true"]
            if not isinstance(when, exp.EQ) or not isinstance(when.right, exp.Literal) or not when.right.is_string \
                    or not isinstance(then, exp.Literal) or not then.is_string:
                raise Unsupported("This CASE mapping needs reviewed SQL")
            current = self.column(when.left)
            if (field and field != current) or any(v["literals"] == [when.right.this] for v in values):
                raise Unsupported("This CASE has overlapping or mixed inputs")
            field = current
            values.append({"id": f"v{len(values) + 1}", "label": then.this, "literals": [when.right.this]})
        if not field:
            raise Unsupported("Empty CASE expression")
        physical = self.c.model.field(field.dataset, field.field)
        existing = self.c.model.vocab(physical.get("values"))
        signature = [(v["label"], v["literals"]) for v in values]
        if existing and [(v["label"], v["literals"]) for v in existing["values"]] == signature:
            vid = existing["id"]
        else:
            vid = "mapping_" + fingerprint([self.c.domain, field.model_dump(), signature])[:20]
        previous = self.c.model.vocab(vid)
        if previous and [(v["label"], v["literals"]) for v in previous["values"]] != signature:
            raise Unsupported("The observed CASE conflicts with the existing approved mapping")
        self.c.put("vocabulary", {"id": vid, "label": physical["label"] + " mapping", "values": values,
                                   "description": "Ordered labels observed in CASE. Unmapped inputs return NULL."})
        return field.model_copy(update={"vocabulary": vid})

    def population(self, term) -> str:
        if isinstance(term, exp.EQ):
            right, op = [term.right], "equals"
        elif isinstance(term, exp.In):
            only(term, "this", "expressions")
            right, op = term.expressions, "in"
        else:
            raise Unsupported("The population uses an expression outside the modeled subset")
        col = self.column(term.this)
        if not right or any(not isinstance(v, exp.Literal) for v in right):
            raise Unsupported("Expected a comparison with source literals")
        if op == "in":
            # Positive IN over scalar literals has set membership semantics.
            right = sorted({(v.is_string, v.this): v for v in right}.values(), key=lambda v: (v.is_string, v.this))
        spec = ValueFilter(field=Column(dataset=col.dataset, field=col.field), operator=op,
                           members=[SqlValue(text=v.this, string=v.is_string) for v in right])
        field = self.c.model.field(col.dataset, col.field)
        return self.c.rule(spec, field["label"] + " in " + ", ".join(v.this for v in right))

    def match(self, target: str, terms, prior: dict[str, str], usage: str) -> MatchUse:
        pairs, reversed_terms, prerequisites = [], [], []
        for term in terms:
            if not isinstance(term, exp.EQ):
                raise Unsupported("The relationship includes a non-equality condition")
            left, right = self.operand(term.left), self.operand(term.right)
            reverse = left.dataset == target
            if reverse:
                left, right = right, left
            if left.dataset == target or right.dataset != target:
                raise Unsupported("The relationship cannot bind both sides of its comparison")
            if left.dataset in prior and prior[left.dataset] not in prerequisites:
                prerequisites.append(prior[left.dataset])
            pairs.append(Equality(left=left, right=right))
            reversed_terms.append(reverse)
        if not pairs:
            raise Unsupported("A relationship requires an explicit matching condition")
        owners = {p.left.dataset for p in pairs}
        if len(owners) == 1 and not prerequisites and not any(p.left.vocabulary or p.right.vocabulary for p in pairs):
            owner = self.c.model.dataset(pairs[0].left.dataset)
            fields = [[p.left.field, p.right.field] for p in pairs]
            for rel in owner["relationships"]:
                if rel["to"] == target and rel["match"] == fields and not rel["conditions"] and usage in rel["uses"]:
                    ref = self.c.use(refs.make("dataset", owner["id"], "relationships", rel["id"]))
                    return MatchUse(relationship=ref, reversed_terms=reversed_terms)
        spec = MatchingRule(target=target, conditions=pairs, prerequisites=prerequisites)
        labels = [self.c.model.dataset(d)["label"] for d in sorted(owners)]
        ref = self.c.rule(spec, " and ".join(labels) + " to " + self.c.model.dataset(target)["label"])
        return MatchUse(relationship=ref, reversed_terms=reversed_terms)

    def metric(self, tree, question):
        only(tree, "expressions", "from_", "where")
        if len(tree.expressions) != 1 or not isinstance(tree.expressions[0].unalias(), exp.Count):
            raise Unsupported("The outer projection requires a SQL-backed recipe")
        count = tree.expressions[0].unalias()
        only(count, "this", "big_int")
        if isinstance(tree.args["from_"].this, exp.Table) and isinstance(count.this, exp.Column) and not count.args.get("big_int"):
            self.source(tree.args["from_"].this)
            field = self.column(count.this)
            population = [self.population(term) for term in parts(tree.args.get("where"))]
            metric = self.c.rule(ColumnCount(field=Column(dataset=field.dataset, field=field.field),
                                             population=population), question)
            return CountMetric(metric=metric, alias=tree.expressions[0].alias or None)
        if not isinstance(count.this, exp.Star) or count.args.get("big_int"):
            raise Unsupported("Only COUNT(*) over a distinct projection is modeled")
        sub = tree.args["from_"].this
        if not isinstance(sub, exp.Subquery) or not isinstance(sub.this, exp.Select) or not sub.alias:
            raise Unsupported("Expected a named DISTINCT subquery")
        only(sub, "this", "alias")
        only(sub.args["alias"], "this")
        inner = sub.this
        only(inner, "expressions", "from_", "where", "distinct")
        if not inner.args.get("distinct") or any(inner.args["distinct"].args.values()):
            raise Unsupported("Expected a SELECT DISTINCT projection")
        if not inner.args.get("from_"):
            raise Unsupported("The distinct projection needs a bound source")
        base = self.source(inner.args["from_"].this)
        fields = []
        for output in inner.expressions:
            named = self.column(output.unalias())
            fields.append(Column(dataset=named.dataset, field=named.field))
            self.derived[sub.alias.casefold(), output.alias_or_name.casefold()] = named
        filters = [self.population(t) for t in parts(inner.args.get("where"))]
        where = tree.args.get("where")
        if not where or not isinstance(where.this, exp.Exists) or not isinstance(where.this.this, exp.Select):
            raise Unsupported("Expected an outer EXISTS eligibility predicate")
        exists = where.this.this
        only(exists, "expressions", "from_", "where")
        if len(exists.expressions) != 1 or not (isinstance(exists.expressions[0], exp.Star)
                                              or isinstance(exists.expressions[0], exp.Literal)):
            raise Unsupported("The EXISTS projection requires SQL-backed evaluation")
        self.aliases.clear()  # The inner SELECT source alias is out of scope.
        if not exists.args.get("from_"):
            raise Unsupported("The related-record predicate needs a bound source")
        target = self.source(exists.args["from_"].this)
        if target == base:
            raise Unsupported("A self-correlated metric requires distinct source roles")
        matches, eligibility = [], []
        for term in parts(exists.args.get("where")):
            if isinstance(term, exp.EQ) and isinstance(term.right, exp.Column):
                matches.append(term)
            else:
                pred = self.population(term)
                if self.c.model.get("rule", pred[5:])["contract"]["field"]["dataset"] != target:
                    raise Unsupported("Eligibility uses a filter outside its related dataset")
                eligibility.append(pred)
        match = self.match(target, matches, {}, "qualify")
        related = self.c.rule(Membership(match=match, target_filters=eligibility),
                              "At least one matching " + self.c.model.dataset(target)["label"] + " record")
        metric = self.c.rule(TupleMetric(dataset=base, fields=fields, population=filters, eligibility=related),
                             question)
        return CountMetric(metric=metric, alias=tree.expressions[0].alias or None)

    def detail(self, tree):
        only(tree, "expressions", "from_", "joins", "where", "distinct")
        if tree.args.get("distinct") and any(tree.args["distinct"].args.values()):
            raise Unsupported("DISTINCT ON requires SQL-backed evaluation")
        base = self.source(tree.args["from_"].this)
        joins, prior = [], {}
        for join in tree.args.get("joins", []):
            only(join, "this", "side", "kind", "on")
            if join.side not in ("", "LEFT") or join.kind not in ("", "OUTER", "INNER"):
                raise Unsupported("This join type requires a SQL-backed recipe")
            target = self.source(join.this)
            rule = self.match(target, _conjuncts(join.args.get("on")), prior, "expand")
            joins.append(Join(**rule.model_dump(), join="left" if join.side == "LEFT" else "inner"))
            prior[target] = rule.relationship
        project = []
        for output in tree.expressions:
            value = output.unalias()
            if value.is_star:
                only(value if isinstance(value, exp.Star) else value.this)
                star_ds = self.aliases[value.table.casefold()]["id"] if isinstance(value, exp.Column) else None
                project.append(Projection(star_dataset=star_ds))
            else:
                if not isinstance(value, exp.Column) and not output.alias:
                    raise Unsupported("An expression projection needs an explicit output name")
                project.append(Projection(column=self.operand(value), alias=output.alias or None))
        return Detail(dataset=base, joins=joins, projection=project, distinct=bool(tree.args.get("distinct")),
                      where=[self.population(t) for t in parts(tree.args.get("where"))])


def lower(candidates: Candidates, analysis: Analysis, sql: str, question: str, metadata: list[dict]):
    """Never publish partially lowered expressions as a complete implementation."""
    if analysis.errors or analysis.restrictions:
        return "evidence_only", None, analysis.errors + analysis.restrictions
    assets = {t["name"].casefold(): t for t in metadata}
    try:
        datasets = {name.casefold(): candidates.dataset(assets[name.casefold()]) for name in analysis.tables}
    except Unsupported as exc:
        return "evidence_only", None, [str(exc)]
    # Incomplete lowering must leave no orphan rule or guessed partial relationship.
    work = Candidates(candidates.model.copy(), candidates.domain)
    lowering = Lowering(work, datasets)
    tree = parsed(sql, analysis.dialect)
    try:
        if not isinstance(tree, exp.Select) or not tree.args.get("from_"):
            raise Unsupported("This query needs an exact SQL implementation")
        if isinstance(tree.args["from_"].this, exp.Subquery) or (
                len(tree.expressions) == 1 and isinstance(tree.expressions[0].unalias(), exp.Count)):
            plan = lowering.metric(tree, question)
        else:
            plan = lowering.detail(tree)
    except Unsupported as exc:
        return "verified_sql_backed", None, [str(exc)]
    candidates.model, candidates.used = work.model, candidates.used | work.used
    return "fully_modeled", plan, []


def recipe_inputs(candidates: Candidates, sql: str, dialect: str, analysis: Analysis):
    """Offer only direct literal equalities in a top-level, conjunctive WHERE over physical sources."""
    tree = parsed(sql, dialect)
    sites = {}
    if not isinstance(tree, exp.Select) or not tree.args.get("where") or not tree.args.get("from_"):
        return sites
    lowering = Lowering(candidates, {})
    bound_sources = analysis.scopes[-1].sources if analysis.scopes else {}
    for node in [tree.args["from_"].this, *(j.this for j in tree.args.get("joins", []))]:
        if not isinstance(node, exp.Table) or not isinstance(bound_sources.get(node.alias_or_name.casefold()), str):
            return {}
        ds = next((d for d in candidates.model.datasets(candidates.domain) if (d["source"].get("table") or "").casefold() == node.name.casefold()), None)
        if not ds:
            return {}
        lowering.aliases[node.alias_or_name.casefold()] = ds
    for term in parts(tree.args.get("where")):
        if not isinstance(term, exp.EQ) or not isinstance(term.left, exp.Column) or not isinstance(term.right, exp.Literal):
            continue
        literal = term.right
        if not (literal.is_string or literal.this.isdigit()) or "start" not in literal.meta:
            continue
        try:
            ref = lowering.population(term)
        except Unsupported:
            continue
        sites.setdefault(ref, []).append((literal.meta["start"], literal.meta["end"] + 1))
    return sites
