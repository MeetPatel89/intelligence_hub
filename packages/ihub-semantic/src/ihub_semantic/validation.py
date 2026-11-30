"""Semantic and data validation of a model snapshot. Every issue points at one element."""

from __future__ import annotations

import re

from pydantic import ValidationError

from . import config, refs
from . import expressions as ex
from .compiler import PlanError, compile_semantic, dataset_select, metric_home, q
from .db import QueryRejected, run_source_query, source_schema
from .model import Model, value_groups
from .models import normalize
from .sources import active_source, read_tree
from .technical import dataset_match_stats


def _issue(level: str, element: str, message: str, check: str) -> dict:
    return {"level": level, "element": element, "message": message, "check": check}


def _expression_issues(expression: dict, element: str, what: str, portable_columns: set[str] | None) -> list[dict]:
    issues = [_issue("error", element, f"{what}: {e}", "expressions") for e in ex.validate_expression(expression)]
    if issues or not expression.get("sql"):
        return issues
    node = ex.parse(expression["sql"])
    if ex.is_aggregate(node):
        issues.append(_issue("error", element, f"{what} cannot aggregate rows", "expressions"))
    for qualifier, name in ex.columns(node):
        if qualifier:
            issues.append(_issue("error", element, f"{what} reads source columns; drop the qualifier {qualifier}.",
                                 "expressions"))
        elif portable_columns is not None and name.casefold() not in portable_columns:
            issues.append(_issue("error", element, f"Column {name} not found in source", "references"))
    return issues


def _metric_issues(model: Model, metric: dict) -> list[dict]:
    mref = f"metric:{metric['name']}"
    out = [] if model.get("domain", metric["domain"]) else [_issue("error", mref, "Unknown domain", "references")]
    out += [_issue("error", mref, f"Expression: {e}", "expressions") for e in ex.validate_expression(metric["expression"])]
    if out:
        return out
    try:
        home = metric_home(model, metric)
    except PlanError as e:
        return [_issue("error", mref, str(e), "references")]
    ds = model.dataset(home)
    if not ds:
        return [_issue("error", mref, f"Dataset '{home}' does not exist", "references")]
    if metric["expression"].get("sql"):
        node = ex.parse(metric["expression"]["sql"])
        if not ex.is_aggregate(node):
            out.append(_issue("error", mref, "A metric must aggregate rows (SUM, COUNT, AVG, ...)", "expressions"))
        for qualifier, name in ex.columns(node):
            if qualifier and qualifier != home:
                out.append(_issue("error", mref, f"{qualifier}.{name}: this release evaluates metrics over one dataset "
                                                 f"({home})", "expressions"))
            elif not model.field(home, name):
                out.append(_issue("error", mref, f"Field '{name}' not in {ds['label']}", "references"))
    return out


def _verified_query_issues(model: Model, query: dict) -> list[dict]:
    from .compiler import bind_parameters
    from .semantic_query import parse_query

    vref = f"verified_query:{query['name']}"
    out = [] if model.get("domain", query["domain"]) else [_issue("error", vref, "Unknown domain", "references")]
    if query["status"] in ("evidence", "retired"):
        return out  # kept for reference only; never executed
    try:
        read_tree(query["sql"], query["dialect"])
    except QueryRejected as e:
        out.append(_issue("error", vref, f"SQL: {e}", "references"))
    try:
        bind_parameters(query["sql"], query["dialect"], {p["name"]: p.get("default") for p in query["parameters"]})
    except PlanError as e:
        out.append(_issue("error", vref, f"{e}: declare it as a parameter", "references"))
    for p in query["parameters"]:
        if p.get("field"):
            ds, _, fid = p["field"].partition(".")
            if not model.field(ds, fid):
                out.append(_issue("error", vref, f"Parameter {p['name']} filters unknown field {p['field']}", "references"))
    if query.get("semantic_query"):
        try:
            compile_semantic(parse_query(query["semantic_query"]), model, "sqlite")
        except (PlanError, ValidationError, ValueError) as e:
            message = e.errors()[0]["msg"] if isinstance(e, ValidationError) else str(e)
            out.append(_issue("error", vref, f"Semantic query: {message}", "references"))
    return out


def validate_structure(model: Model, physical_schema: list[dict] | None = None, physical: bool = True) -> list[dict]:
    """Schema, reference and completeness checks. With physical=False nothing reads the source, so a
    catalog directory can be checked in CI without a database connection."""
    issues = []
    schema: dict[str, set[str]] = {}
    if physical:
        tables = source_schema() if physical_schema is None else physical_schema
        schema = {t["name"].casefold(): {c["name"].casefold() for c in t["columns"]} for t in tables}
        missing = {ds["source"] for ds in model.tables() if ds["source"].split(".")[-1].casefold() not in schema}
        if missing and physical_schema is None:
            schema.update({t["name"].casefold(): {c["name"].casefold() for c in t["columns"]}
                           for t in active_source().metadata({m.split(".")[-1] for m in missing})})
    for kind, items in model.elements.items():
        for eid, body in items.items():
            try:
                normalize(kind, body)
            except ValidationError as e:
                issues.append(_issue("error", f"{kind}:{eid}", str(e).splitlines()[0], "schema"))
    for concept in model.all("concept"):
        cref = f"concept:{concept['name']}"
        if not model.get("domain", concept["domain"]):
            issues.append(_issue("error", cref, "Unknown domain", "references"))
        for dep in concept["bindings"]:
            target = refs.body_of(model, dep)
            if not target or (target.get("domain") and target["domain"] != concept["domain"]):
                issues.append(_issue("error", cref, f"Missing or out-of-scope binding {dep}", "references"))
    for metric in model.all("metric"):
        issues += _metric_issues(model, metric)
    for query in model.all("verified_query"):
        issues += _verified_query_issues(model, query)

    for name in set(model.elements["dataset"]) & set(model.elements["base_query"]):
        issues.append(_issue("error", f"base_query:{name}", f"A dataset is also called {name}", "references"))

    for ds in model.datasets():
        kind = model.kind_of(ds["name"])
        ref = f"{kind}:{ds['name']}"
        if not model.get("domain", ds["domain"]):
            issues.append(_issue("error", ref, f"Unknown domain '{ds['domain']}'", "references"))
        if physical and ds.get("connection", "demo") != config.CONNECTION:
            issues.append(_issue("error", ref, f"Unknown source connection {ds.get('connection')!r}", "references"))
            continue
        cols: set[str] | None = None
        if kind == "base_query":
            try:
                read_tree(ds["source"], ds["dialect"])
            except QueryRejected as e:
                issues.append(_issue("error", ref, f"Base query: {e}", "references"))
            else:
                if physical:
                    try:
                        sql = f"SELECT * FROM ({ds['source']}) AS source_rows LIMIT 0"
                        res = run_source_query(sql, dialect="sqlite" if ds["dialect"] == "sqlite" else ds["dialect"])
                        cols = {c.casefold() for c in res["columns"]}
                    except QueryRejected as e:
                        issues.append(_issue("error", ref, f"Base query fails: {e}", "references"))
        elif physical:
            table = ds["source"].split(".")[-1].casefold()
            if table not in schema:
                issues.append(_issue("error", ref, f"Source table {ds['source']} does not exist", "references"))
            else:
                cols = schema[table]
        if ds.get("filter"):
            issues += _expression_issues(ds["filter"], ref, "Dataset filter", cols)

        field_names = [f["name"] for f in ds["fields"]]
        for dup in {x for x in field_names if field_names.count(x) > 1}:
            issues.append(_issue("error", ref, f"Duplicate field name '{dup}'", "references"))
        for f in ds["fields"]:
            fref = f"{ref}/fields/{f['name']}"
            issues += _expression_issues(f["expression"], fref, "Expression", cols)
            if f.get("value_mapping") and not model.value_mapping(f["value_mapping"]):
                issues.append(_issue("error", fref, f"Unknown value mapping '{f['value_mapping']}'", "references"))
        for key_name, key in [("Primary key", ds["primary_key"])] + [("Unique key", k) for k in ds["unique_keys"]]:
            for i in key:
                if i not in field_names:
                    issues.append(_issue("error", ref, f"{key_name} field '{i}' does not exist", "references"))
        if not ds["row_meaning"]:
            issues.append(_issue("warning", ref, "Row meaning is not defined", "completeness"))
        if not ds["primary_key"]:
            issues.append(_issue("warning", ref, "Primary key is not defined", "completeness"))
        for c in ds["settings"]["default_columns"]:
            if c not in field_names:
                issues.append(_issue("error", ref, f"Default column '{c}' does not exist", "references"))

    for rel in model.all("relationship"):
        rref = f"relationship:{rel['name']}"
        if not model.get("domain", rel["domain"]):
            issues.append(_issue("error", rref, f"Unknown domain '{rel['domain']}'", "references"))
        for side, cols in (("from", rel["from_columns"]), ("to", rel["to_columns"])):
            target = model.dataset(rel[side])
            if not target:
                issues.append(_issue("error", rref, f"Dataset '{rel[side]}' does not exist", "references"))
                continue
            names = {f["name"] for f in target["fields"]}
            for c in cols:
                if c not in names:
                    issues.append(_issue("error", rref, f"Field '{c}' not in {target['label']}", "references"))
        if rel["from"] == rel["to"]:
            issues.append(_issue("error", rref, "A relationship needs two different datasets", "references"))

    for vm in model.all("value_mapping"):
        vref = f"value_mapping:{vm['name']}"
        if not model.get("domain", vm["domain"]):
            issues.append(_issue("error", vref, f"Unknown domain '{vm['domain']}'", "references"))
        codes = [str(v["value"]) for v in vm["values"]]
        for dup in sorted({c for c in codes if codes.count(c) > 1}):
            issues.append(_issue("error", vref, f"Code {dup} is listed twice", "values"))

    for dom in model.all("domain"):
        ident = dom.get("identifier_default")
        if ident:
            ds_id, _, fid = ident["field"].partition(".")
            if not model.field(ds_id, fid):
                issues.append(_issue("error", f"domain:{dom['name']}",
                                     f"Identifier default field {ident['field']} does not exist", "references"))
            try:
                re.compile(ident["pattern"])
            except re.error as e:
                issues.append(_issue("error", f"domain:{dom['name']}", f"Bad identifier pattern: {e}", "schema"))
    for t in model.all("test"):
        if not model.dataset(t["expects"]["dataset"]):
            issues.append(_issue("error", f"test:{t['name']}",
                                 f"Expected dataset {t['expects']['dataset']} does not exist", "references"))
        for dep, _ in model.expected_refs(t["expects"]):
            if refs.body_of(model, dep) is None:
                issues.append(_issue("error", f"test:{t['name']}", f"Expected operation uses missing {dep}",
                                     "references"))
    return issues


def validate_data(model: Model, only: set[str] | None = None) -> list[dict]:
    """Bounded checks against source data: key uniqueness, declared cardinality, unmapped values."""
    issues = []
    for ds in model.datasets():
        if only is not None and ds["name"] not in only:
            continue
        ref = model.ref(ds["name"])
        try:
            sel = dataset_select(ds)
            if ds["primary_key"]:
                cols = ", ".join(q(i) for i in ds["primary_key"])
                dup = run_source_query(
                    f"SELECT COUNT(*) FROM (SELECT 1 AS duplicate_key FROM ({sel}) AS d GROUP BY {cols} HAVING COUNT(*) > 1) AS duplicates"
                )["rows"][0][0]
                if dup:
                    issues.append(_issue("error", ref, f"Primary key ({', '.join(ds['primary_key'])}) is not unique: "
                                                       f"{dup} duplicated key(s)", "identity"))
            for f in ds["fields"]:
                mapping = model.value_mapping(f.get("value_mapping"))
                if not mapping:
                    continue
                known = {str(c) for codes in value_groups(mapping).values() for c in codes}
                rows = run_source_query(
                    f"SELECT {q(f['name'])}, COUNT(*) AS frequency FROM ({sel}) AS d WHERE {q(f['name'])} IS NOT NULL "
                    f"GROUP BY {q(f['name'])} ORDER BY frequency DESC LIMIT 50"
                )["rows"]
                unknown = [(v, n) for v, n in rows if str(v) not in known]
                if unknown:
                    desc = ", ".join(f"{v} ({n} rows)" for v, n in unknown[:5])
                    issues.append(_issue("warning", f"{ref}/fields/{f['name']}",
                                         f"Values in data with no mapping in “{mapping['label']}”: {desc}", "values"))
        except (QueryRejected, PlanError) as e:
            issues.append(_issue("error", ref, f"Data check failed: {e}", "data"))
    for rel in model.all("relationship"):
        if only is not None and not ({rel["from"], rel["to"]} & only):
            continue
        if not model.dataset(rel["from"]) or not model.dataset(rel["to"]):
            continue
        rref = f"relationship:{rel['name']}"
        try:
            stats = dataset_match_stats(model, rel["from"], rel["to"], list(zip(rel["from_columns"], rel["to_columns"])))
        except (QueryRejected, PlanError) as e:
            issues.append(_issue("error", rref, f"Data check failed: {e}", "data"))
            continue
        declared = rel["cardinality"]
        if declared in ("many_to_one", "one_to_one") and not stats["right_key_unique"]:
            issues.append(_issue("error", rref, f"Declared {declared.replace('_', ' ')} but "
                                                f"{model.dataset(rel['to'])['label']} has several rows per key "
                                                f"(max {stats['matches_per_left']['max']})", "cardinality"))
    return issues


def validate(model: Model, data: bool = True, only: set[str] | None = None) -> list[dict]:
    issues = validate_structure(model)
    if data and not any(i["level"] == "error" and i["check"] == "references" for i in issues):
        issues += validate_data(model, only)
    return issues

