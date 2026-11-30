"""Compile only the approved shape, using the source's identifier and literal syntax."""
from __future__ import annotations

import re
from sqlglot import exp

from .. import config, refs
from ..model import Model, field_column
from .contracts import (
    Column, ColumnCount, CountMetric, Detail, Equality, MappedColumn, MatchingRule, MatchUse, Membership,
    QueryDefinition, Rule, SqlValue, TupleMetric, ValueFilter,
)


def literal(v: SqlValue, dialect: str) -> str:
    if v.string:
        return exp.Literal.string(v.text).sql(dialect=dialect)
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", v.text):
        raise ValueError("Invalid numeric source literal")
    return v.text


class Compiler:
    def __init__(self, model: Model, dialect: str, inputs: dict[str, str], values: dict):
        self.model, self.dialect = model, dialect
        self.inputs, self.values, self.params = inputs, values, []
        self.aliases: dict[str, str] = {}
        self.grain: dict[tuple[str, str], str] = {}

    def ident(self, name):
        return exp.to_identifier(name, quoted=True).sql(dialect=self.dialect)

    def table(self, ds_id: str):
        ds = self.model.get("dataset", ds_id)
        if not ds or ds.get("filter") or ds["connection"] != config.CONNECTION:
            raise ValueError("The approved physical dataset binding has changed")
        if ds_id in self.aliases:
            raise ValueError("Duplicate dataset role in one source context")
        alias = f"s{len(self.aliases)}"
        self.aliases[ds_id] = alias
        return self.ident(ds["source"].split(".")[-1]) + " AS " + alias

    def column(self, col: Column):
        f = self.model.field(col.dataset, col.field)
        if not f or not field_column(f) or col.dataset not in self.aliases:
            raise ValueError("Field is missing a direct binding in this query scope")
        value = self.grain.get((col.dataset, col.field))
        if value is None:
            value = self.aliases[col.dataset] + "." + self.ident(field_column(f))
        if isinstance(col, MappedColumn) and col.vocabulary:
            mapping = self.model.value_mapping(col.vocabulary)
            if not mapping or not mapping["values"]:
                raise ValueError("Missing CASE mapping")
            cases = [f"WHEN {value} = {self.string(str(v['value']))} THEN {self.string(v['label'])}"
                     for v in mapping["values"]]
            return "CASE " + " ".join(cases) + " END"
        return value

    def string(self, value):
        return exp.Literal.string(value).sql(dialect=self.dialect)

    def rule(self, ref, cls):
        doc = refs.body_of(self.model, ref)
        spec = Rule.model_validate(doc).contract if doc and ref.startswith("rule:") else None
        if not isinstance(spec, cls):
            raise ValueError(f"Invalid rule contract at {ref}")
        return spec

    def filter(self, ref):
        pred = self.rule(ref, ValueFilter)
        col = self.column(pred.field)
        if ref in self.inputs:
            name = self.inputs[ref]
            if pred.operator != "equals" or len(pred.members) != 1 or name not in self.values:
                raise ValueError(f"Supply the approved parameter {name}")
            value = self.values[name]
            if type(value) is not (str if pred.members[0].string else int):
                raise ValueError(f"Parameter {name} has the wrong type")
            self.params.append(value)
            return f"{col} = ?"
        values = [literal(v, self.dialect) for v in pred.members]
        if pred.operator == "equals":
            if len(values) != 1:
                raise ValueError("Equality requires one literal")
            return f"{col} = {values[0]}"
        return f"{col} IN ({', '.join(values)})"

    def relation(self, ref):
        if ref.startswith("rule:"):
            return self.rule(ref, MatchingRule)
        rel = self.model.relationship(ref.removeprefix("relationship:")) if ref.startswith("relationship:") else None
        in_scope = [side for side in (rel["from"], rel["to"]) if side in self.aliases] if rel else []
        if len(in_scope) != 1:
            raise ValueError(f"Invalid field matching relationship {ref}")
        owner = in_scope[0]
        target = rel["to"] if owner == rel["from"] else rel["from"]
        return MatchingRule(target=target, conditions=[
            Equality(left=MappedColumn(dataset=owner, field=a), right=MappedColumn(dataset=target, field=b))
            for a, b in self.model.join_pairs(rel, owner)])

    def conditions(self, match: MatchUse, rule: MatchingRule):
        out = []
        for pair, reverse in zip(rule.conditions, match.reversed_terms, strict=True):
            a, b = self.column(pair.left), self.column(pair.right)
            out.append(f"{b} = {a}" if reverse else f"{a} = {b}")
        return out

    def count(self, plan: CountMetric, dimension: str | None = None):
        spec = self.rule(plan.metric, (ColumnCount, TupleMetric))
        alias = " AS " + self.ident(plan.alias) if plan.alias else ""
        if isinstance(spec, ColumnCount):
            if dimension:
                raise ValueError("This metric has no approved grouping")
            source = self.table(spec.field.dataset)
            where = " AND ".join(self.filter(ref) for ref in spec.population)
            return f"SELECT COUNT({self.column(spec.field)}){alias} FROM {source}" + (" WHERE " + where if where else "")
        base = self.table(spec.dataset)
        expressions = []
        for i, col in enumerate(spec.fields):
            if col.dataset != spec.dataset:
                raise ValueError("A tuple field must belong to the metric dataset")
            expressions.append(f"{self.column(col)} AS g{i}")
        inner = f"SELECT DISTINCT {', '.join(expressions)} FROM {base}"
        if spec.population:
            inner += " WHERE " + " AND ".join(self.filter(ref) for ref in spec.population)
        self.grain = {(c.dataset, c.field): f"units.g{i}" for i, c in enumerate(spec.fields)}
        exists = self.rule(spec.eligibility, Membership)
        match = self.relation(exists.match.relationship)
        if match.prerequisites:
            raise ValueError("Metric eligibility requires an independent related-record match")
        target = self.table(match.target)
        terms = self.conditions(exists.match, match) + [self.filter(f) for f in exists.target_filters]
        from_units = f"FROM ({inner}) AS units WHERE EXISTS (SELECT 1 FROM {target} WHERE {' AND '.join(terms)})"
        if dimension:
            key = (spec.dataset, dimension)
            if dimension not in spec.compatible_dimensions or key not in self.grain:
                raise ValueError("This grouping is outside the approved metric grain and attribution scope")
            group = self.grain[key]
            return f"SELECT {group} AS {self.ident(dimension)}, COUNT(*) AS {self.ident('count')} {from_units} GROUP BY {group}"
        return f"SELECT COUNT(*){alias} {from_units}"

    def detail(self, plan: Detail):
        source = self.table(plan.dataset)
        joined = set()
        for join in plan.joins:
            rule = self.relation(join.relationship)
            if not set(rule.prerequisites) <= joined:
                raise ValueError("Contextual lookup is missing a prerequisite relationship")
            target = self.table(rule.target)
            source += f" {join.join.upper()} JOIN {target} ON " + " AND ".join(self.conditions(join, rule))
            joined.add(join.relationship)
        cols = []
        for col in plan.projection:
            expr = self.column(col.column) if col.column else self.aliases[col.star_dataset] + ".*" if col.star_dataset else "*"
            cols.append(expr + (" AS " + self.ident(col.alias) if col.alias else ""))
        if not self.inputs.keys() <= set(plan.where):
            raise ValueError("An input is outside the approved detail filter scope")
        where = " AND ".join(self.filter(f) for f in plan.where)
        return f"SELECT {'DISTINCT ' if plan.distinct else ''}{', '.join(cols)} FROM {source}" + (f" WHERE {where}" if where else "")


def compile_query(model: Model, query: dict, parameters: dict | None = None, *, dimension: str | None = None) -> tuple[str, tuple]:
    definition = QueryDefinition.model_validate(query["definition"])
    if dimension and not isinstance(definition.implementation, CountMetric):
        raise ValueError("This query has no approved grouping")
    if definition.connection != config.CONNECTION:
        raise ValueError("The query belongs to a different source")
    if set(parameters or {}) != set(definition.inputs.values()):
        raise ValueError("Expected approved parameters: " + (", ".join(definition.inputs.values()) or "none"))
    if definition.mode == "verified_sql_backed":
        sql = query["sql"]
        bindings = []
        replacements = []
        for ref, name in definition.inputs.items():
            spec = Compiler(model, query["dialect"], {}, {}).rule(ref, ValueFilter)
            value = (parameters or {})[name]
            if spec.operator != "equals" or len(spec.members) != 1 or type(value) is not (str if spec.members[0].string else int):
                raise ValueError(f"Invalid input for {name}")
            sites = definition.parameter_sites.get(ref)
            if not sites:
                raise ValueError("The approved input has no immutable SQL binding")
            for start, end in sites:
                if not 0 <= start < end <= len(sql) or sql[start:end] != literal(spec.members[0], query["dialect"]):
                    raise ValueError("The input no longer matches the reference SQL literal")
                replacements.append((start, end, value))
        last = 0
        chunks = []
        for start, end, value in sorted(replacements):
            if start < last:
                raise ValueError("Overlapping SQL input bindings")
            chunks.extend((sql[last:start], "?"))
            last = end
            bindings.append(value)
        return "".join(chunks) + sql[last:], tuple(bindings)
    if definition.mode != "fully_modeled" or not definition.implementation:
        raise ValueError("This query is available as evidence only")
    compiler = Compiler(model, query["dialect"], definition.inputs, parameters or {})
    impl = definition.implementation
    sql = compiler.count(impl, dimension) if isinstance(impl, CountMetric) else compiler.detail(impl)
    return sql, tuple(compiler.params)


def reference_values(model: Model, definition: dict) -> dict:
    values = {}
    for ref, name in definition.get("inputs", {}).items():
        value = refs.body_of(model, ref)["contract"]["members"][0]
        values[name] = value["text"] if value["string"] else int(value["text"])
    return values
