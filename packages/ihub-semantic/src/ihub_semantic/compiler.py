"""Typed query plan, validation against the model, and compilation to SQL with a business-language trace."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field as PField

from . import config
from .describe import USE_SHORT
from .model import Model


class Filter(BaseModel):
    field: str
    op: Literal["in", "not_in", "is_null", "not_null"] = "in"
    values: list[str] = PField(default_factory=list)
    resolved_from: str | None = None


class RelStep(BaseModel):
    relationship: str
    use: Literal["qualify", "exclude", "enrich", "expand"]
    filters: list[Filter] = PField(default_factory=list)
    keep_unmatched: bool | None = PField(default=None, description="Session override of the relationship default.")
    overridden: str | None = None


class Aggregate(BaseModel):
    count: bool = True
    group_by: list[str] = PField(default_factory=list)


class Plan(BaseModel):
    dataset: str
    filters: list[Filter] = PField(default_factory=list)
    relations: list[RelStep] = PField(default_factory=list)
    columns: list[str] = PField(default_factory=list)
    aggregate: Aggregate | None = None
    limit: int = 200


class PlanError(Exception):
    def __init__(self, message: str, element: str | None = None):
        super().__init__(message)
        self.element = element


def q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def dataset_select(ds: dict) -> str:
    src = ds["source"]
    if src.get("connection", "demo") != config.CONNECTION:
        raise PlanError(f"Unknown source connection {src.get('connection')!r}", f"dataset:{ds['id']}")
    if src.get("table"):
        from_ = q(src["table"])
    elif src.get("sql"):
        from_ = f"(\n{src['sql']}\n)"
    else:
        raise PlanError(f"Dataset {ds['id']} has no source", f"dataset:{ds['id']}")
    cols = []
    for f in ds["fields"]:
        if f.get("calculated"):
            expr = f"({f['calculated']['sql']})"
        elif f.get("source"):
            expr = f"t.{q(f['source'])}"
        else:
            expr = "NULL"
        cols.append(f"{expr} AS {q(f['id'])}")
    where = f"\nWHERE {ds['population']}" if ds.get("population") else ""
    return f"SELECT {', '.join(cols)}\nFROM {from_} AS t{where}"


def value_label(model: Model, ds: dict, field_id: str, literal: str) -> str:
    f = model.field(ds["id"], field_id)
    vocab = model.vocab(f.get("values")) if f else None
    for v in (vocab or {}).get("values", []):
        if literal in v["literals"]:
            return f"{v['label']} ({literal})"
    return literal


def _filter_sql(alias: str, flt: Filter, params: list) -> str:
    col = f"{alias}.{q(flt.field)}"
    if flt.op == "is_null":
        return f"{col} IS NULL"
    if flt.op == "not_null":
        return f"{col} IS NOT NULL"
    params.extend(flt.values)
    marks = ", ".join("?" for _ in flt.values)
    return f"{col} {'NOT IN' if flt.op == 'not_in' else 'IN'} ({marks})"


def _filter_text(model: Model, ds: dict, flt: Filter) -> str:
    f = model.field(ds["id"], flt.field)
    label = f["label"] if f else flt.field
    if flt.op == "is_null":
        return f"{label} is empty"
    if flt.op == "not_null":
        return f"{label} is not empty"
    vals = ", ".join(value_label(model, ds, flt.field, v) for v in flt.values)
    neg = "is not" if flt.op == "not_in" else "is"
    return f"{label} {neg} {vals}"


def _check_field(model: Model, ds: dict, field_id: str, ctx: str) -> dict:
    f = model.field(ds["id"], field_id)
    if not f:
        raise PlanError(f"{ctx}: field '{field_id}' does not exist in {ds['label']}", f"dataset:{ds['id']}")
    return f


def compile_plan(plan: Plan, model: Model) -> dict:
    ds = model.dataset(plan.dataset)
    if not ds:
        raise PlanError(f"Unknown dataset '{plan.dataset}'")
    params: list = []
    ctes = {ds["id"]: dataset_select(ds)}
    steps = [{
        "kind": "dataset",
        "text": f"Start from {ds['label']} — one row = {ds['row_meaning'] or '(row meaning not defined)'}",
        "element": f"dataset:{ds['id']}",
    }]
    where: list[str] = []
    joins: list[tuple[str, list]] = []
    out_cols: list[tuple[str, str, str]] = []  # (sql expr, key, label)
    grain = ds["row_meaning"] or ds["label"]

    for flt in plan.filters:
        _check_field(model, ds, flt.field, "Filter")
        where.append(_filter_sql("b", flt, params))
        note = f" ({flt.resolved_from})" if flt.resolved_from else ""
        steps.append({"kind": "filter", "text": f"Where {_filter_text(model, ds, flt)}{note}",
                      "element": f"dataset:{ds['id']}/fields/{flt.field}"})

    for n, step in enumerate(plan.relations, start=1):
        rel = model.relationship(ds["id"], step.relationship)
        el = f"dataset:{ds['id']}/relationships/{step.relationship}"
        if not rel:
            raise PlanError(f"Unknown relationship '{step.relationship}' on {ds['label']}", el)
        if step.use not in rel["uses"]:
            raise PlanError(
                f"Relationship '{rel['label']}' does not allow use {USE_SHORT[step.use]} "
                f"(allowed: {', '.join(USE_SHORT[u] for u in rel['uses'])})", el)
        target = model.dataset(rel["to"])
        if not target:
            raise PlanError(f"Relationship '{rel['label']}' points to missing dataset '{rel['to']}'", el)
        ctes.setdefault(target["id"], dataset_select(target))
        alias = f"r{n}"
        keep_unmatched = rel["keep_unmatched"] if step.keep_unmatched is None else step.keep_unmatched
        conds = [f"{alias}.{q(tf)} = b.{q(bf)}" for bf, tf in rel["match"]]
        conds += [re.sub(r"\br\.", f"{alias}.", c) for c in rel.get("conditions", [])]
        tparams: list = []
        tconds = []
        for flt in step.filters:
            _check_field(model, target, flt.field, "Related filter")
            tconds.append(_filter_sql(alias, flt, tparams))
        ftext = " and ".join(_filter_text(model, target, f) for f in step.filters)
        via = f"via “{rel['label']}” [{USE_SHORT[step.use]}]"
        if step.overridden:
            via += f" · session override: {step.overridden}"
        if step.use in ("qualify", "exclude"):
            sub = f"SELECT 1 FROM {q('ds_' + target['id'])} {alias} WHERE " + " AND ".join(conds + tconds)
            where.append(f"{'NOT ' if step.use == 'exclude' else ''}EXISTS ({sub})")
            params.extend(tparams)
            what = f"{target['label'].lower()} where {ftext}" if ftext else f"{target['label'].lower()}"
            has = "that have" if step.use == "qualify" else "that have no"
            steps.append({"kind": "relationship", "use": step.use,
                          "text": f"Keep only {ds['label'].lower()} {has} matching {what} — {via}", "element": el})
        else:
            if step.use == "enrich" and rel["cardinality"] not in ("many_to_one", "one_to_one"):
                raise PlanError(f"Enrich needs at most one related row, but '{rel['label']}' is "
                                f"{rel['cardinality'].replace('_', ' ')}", el)
            kind = "LEFT JOIN" if keep_unmatched else "JOIN"
            if step.use == "expand":
                on, jparams = conds + tconds, tparams
            else:
                on, jparams = conds, []
                where.extend(tconds)
                params.extend(tparams)
            joins.append((f"{kind} {q('ds_' + target['id'])} {alias} ON " + " AND ".join(on), jparams))
            show = [f.field for f in step.filters] or [
                c for c in target["settings"]["default_columns"] if c not in {tf for _, tf in rel["match"]}
            ]
            for fid in show:
                f = model.field(target["id"], fid)
                out_cols.append((f"{alias}.{q(fid)}", f"{alias}.{fid}", f"{target['label']} › {f['label'] if f else fid}"))
            keep = ", keeping rows with no match" if keep_unmatched else ""
            if step.use == "expand":
                grain = f"{grain} × each matching {target['label'].lower()} row"
                cond = f" where {ftext}" if ftext else ""
                steps.append({"kind": "relationship", "use": step.use,
                              "text": f"Show each row with its matching {target['label'].lower()}"
                                      f"{cond}{keep} (one row per match) — {via}", "element": el})
            else:
                steps.append({"kind": "relationship", "use": step.use,
                              "text": f"Add {target['label'].lower()} details to each row{keep} — {via}",
                              "element": el})

    join_sql = [j for j, _ in joins]
    params = [p for _, jp in joins for p in jp] + params

    with_sql = "WITH " + ",\n".join(f"{q('ds_' + k)} AS (\n{v}\n)" for k, v in ctes.items())
    from_sql = f"FROM {q('ds_' + ds['id'])} b" + ("\n" + "\n".join(join_sql) if join_sql else "")
    where_sql = ("\nWHERE " + "\n  AND ".join(where)) if where else ""

    if plan.aggregate:
        for g in plan.aggregate.group_by:
            _check_field(model, ds, g, "Group by")
        groups = [(f"b.{q(g)}", g, model.field(ds["id"], g)["label"]) for g in plan.aggregate.group_by]
        select = ", ".join([f"{e} AS {q(k)}" for e, k, _ in groups] + ['COUNT(*) AS "count"'])
        group_sql = ("\nGROUP BY " + ", ".join(e for e, _, _ in groups)) if groups else ""
        order_sql = '\nORDER BY "count" DESC' if groups else ""
        sql = f"{with_sql}\nSELECT {select}\n{from_sql}{where_sql}{group_sql}{order_sql}\nLIMIT {int(plan.limit)}"
        columns = [{"key": k, "label": lbl} for _, k, lbl in groups] + [{"key": "count", "label": "Count"}]
        by = ", ".join(lbl for _, _, lbl in groups)
        steps.append({"kind": "aggregate",
                      "text": f"Count rows ({grain})" + (f" by {by}" if by else ""),
                      "element": f"dataset:{ds['id']}"})
        grain = f"one row per {by}" if by else "a single count"
    else:
        cols = plan.columns or ds["settings"]["default_columns"] or [f["id"] for f in ds["fields"]]
        for c in cols:
            _check_field(model, ds, c, "Column")
        base_cols = [(f"b.{q(c)}", c, model.field(ds["id"], c)["label"]) for c in cols]
        all_cols = base_cols + out_cols
        select = ", ".join(f"{e} AS {q(k)}" for e, k, _ in all_cols)
        order = ", ".join(f"b.{q(i)}" for i in ds["identity"]) or "1"
        sql = f"{with_sql}\nSELECT {select}\n{from_sql}{where_sql}\nORDER BY {order}\nLIMIT {int(plan.limit)}"
        columns = [{"key": k, "label": lbl} for _, k, lbl in all_cols]
        src = "requested" if plan.columns else "dataset defaults"
        steps.append({"kind": "columns", "text": f"Show {', '.join(label for _, _, label in base_cols)} ({src})",
                      "element": f"dataset:{ds['id']}"})
        grain = f"each row = {grain[:1].lower()}{grain[1:]}"

    return {"sql": sql, "params": params, "steps": steps, "columns": columns, "grain": grain}
