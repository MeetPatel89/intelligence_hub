"""Semantic and data validation of a model snapshot. Every issue points at one element."""

from __future__ import annotations

import re

from pydantic import ValidationError

from . import config, refs
from .sources import active_source
from .studio.contracts import dependencies
from .studio.analysis import fingerprint
from .compiler import dataset_select, q
from .db import QueryRejected, run_source_query, source_schema
from .model import Model
from .models import normalize
from .technical import dataset_match_stats


def _issue(level: str, element: str, message: str, check: str) -> dict:
    return {"level": level, "element": element, "message": message, "check": check}


def validate_structure(model: Model, physical_schema: list[dict] | None = None, physical: bool = True) -> list[dict]:
    """Schema, reference and completeness checks. With physical=False nothing reads the source, so a
    catalog directory can be checked in CI without a database connection."""
    issues = []
    schema: dict[str, set[str]] = {}
    if physical:
        tables = source_schema() if physical_schema is None else physical_schema
        schema = {t["name"]: {c["name"] for c in t["columns"]} for t in tables}
        missing = {ds["source"]["table"] for ds in model.datasets()
                   if ds["source"].get("table") and ds["source"]["table"] not in schema}
        if missing and physical_schema is None:
            schema.update({t["name"]: {c["name"] for c in t["columns"]} for t in active_source().metadata(missing)})
    governed = {}
    for kind, items in model.elements.items():
        for eid, body in items.items():
            try:
                normalize(kind, body)
            except ValidationError as e:
                issues.append(_issue("error", f"{kind}:{eid}", str(e).splitlines()[0], "schema"))
                continue
            if kind in ("concept", "rule") or (kind == "reference_query" and body.get("definition")):
                if not model.get("domain", body["domain"]):
                    issues.append(_issue("error", f"{kind}:{eid}", "Unknown domain", "references"))
                governed[f"{kind}:{eid}"] = links = dependencies(kind, body)
                for dep in links:
                    target = refs.body_of(model, dep)
                    if not target or (target.get("domain") and target["domain"] != body["domain"]):
                        issues.append(_issue("error", f"{kind}:{eid}", f"Missing or out-of-scope dependency {dep}", "references"))


    checked: set[str] = set()
    def check_cycle(ref, path):
        if ref in path:
            issues.append(_issue("error", ref, "Circular semantic dependency", "references"))
        elif ref in governed and ref not in checked:
            for dep in governed[ref]:
                check_cycle(dep, path | {ref})
            checked.add(ref)
    for ref in governed:
        check_cycle(ref, set())
    for query in model.all("reference_query"):
        definition = query.get("definition")
        if "reference_query:" + query["id"] in governed and definition and definition["artifact"] != fingerprint([definition["connection"], query["dialect"], query["sql"]]):
            issues.append(_issue("error", "reference_query:" + query["id"], "Original SQL does not match its immutable artifact", "references"))

    for ds in model.all("dataset"):
        ref = f"dataset:{ds['id']}"
        if not model.get("domain", ds["domain"]):
            issues.append(_issue("error", ref, f"Unknown domain '{ds['domain']}'", "references"))
        src = ds["source"]
        if physical and src.get("connection", "demo") != config.CONNECTION:
            issues.append(_issue("error", ref, f"Unknown source connection {src.get('connection')!r}", "references"))
            continue
        cols: set[str] | None = None
        if not physical:
            if not src.get("table") and not src.get("sql"):
                issues.append(_issue("error", ref, "Dataset needs a source table or SQL", "references"))
        elif src.get("table"):
            if src["table"] not in schema:
                issues.append(_issue("error", ref, f"Source table {src['table']} does not exist", "references"))
            else:
                cols = schema[src["table"]]
        elif src.get("sql"):
            try:
                res = run_source_query(f"SELECT * FROM ({src['sql']}) AS source_rows LIMIT 0")
                cols = set(res["columns"])
            except QueryRejected as e:
                issues.append(_issue("error", ref, f"Source SQL fails: {e}", "references"))
        else:
            issues.append(_issue("error", ref, "Dataset needs a source table or SQL", "references"))

        field_ids = [f["id"] for f in ds["fields"]]
        for dup in {x for x in field_ids if field_ids.count(x) > 1}:
            issues.append(_issue("error", ref, f"Duplicate field id '{dup}'", "references"))
        for f in ds["fields"]:
            fref = f"{ref}/fields/{f['id']}"
            if f.get("source") and cols is not None and f["source"] not in cols:
                issues.append(_issue("error", fref, f"Column {f['source']} not found in source", "references"))
            if not f.get("source") and not f.get("calculated"):
                issues.append(_issue("error", fref, "Field needs a source column or a calculation", "references"))
            if f.get("values") and not model.vocab(f["values"]):
                issues.append(_issue("error", fref, f"Unknown value set '{f['values']}'", "references"))
        for i in ds["identity"]:
            if i not in field_ids:
                issues.append(_issue("error", ref, f"Identity field '{i}' does not exist", "references"))
        if not ds["row_meaning"]:
            issues.append(_issue("warning", ref, "Row meaning is not defined", "completeness"))
        if not ds["identity"]:
            issues.append(_issue("warning", ref, "Identity is not defined", "completeness"))
        for c in ds["settings"]["default_columns"]:
            if c not in field_ids:
                issues.append(_issue("error", ref, f"Default column '{c}' does not exist", "references"))
        for r in ds["relationships"]:
            rref = f"{ref}/relationships/{r['id']}"
            target = model.dataset(r["to"])
            if not target:
                issues.append(_issue("error", rref, f"Target dataset '{r['to']}' does not exist", "references"))
                continue
            tfields = {f["id"] for f in target["fields"]}
            for a, b in r["match"]:
                if a not in field_ids:
                    issues.append(_issue("error", rref, f"Match field '{a}' not in {ds['label']}", "references"))
                if b not in tfields:
                    issues.append(_issue("error", rref, f"Match field '{b}' not in {target['label']}", "references"))
            if not r["match"]:
                issues.append(_issue("error", rref, "Relationship needs at least one match pair", "references"))
            if not r["uses"]:
                issues.append(_issue("error", rref, "Relationship needs at least one allowed use", "contract"))
            if "enrich" in r["uses"] and r["cardinality"] not in ("many_to_one", "one_to_one"):
                issues.append(_issue("error", rref, "Enrich requires at most one related row (many-to-one or "
                                                    "one-to-one); use Expand or Qualify instead", "contract"))

    for dom in model.all("domain"):
        ident = dom.get("identifier_default")
        if ident:
            ds_id, _, fid = ident["field"].partition(".")
            if not model.field(ds_id, fid):
                issues.append(_issue("error", f"domain:{dom['id']}",
                                     f"Identifier default field {ident['field']} does not exist", "references"))
            try:
                re.compile(ident["pattern"])
            except re.error as e:
                issues.append(_issue("error", f"domain:{dom['id']}", f"Bad identifier pattern: {e}", "schema"))
    for ex in model.all("verified_example"):
        if not model.dataset(ex["expects"]["dataset"]):
            issues.append(_issue("error", f"verified_example:{ex['id']}",
                                 f"Expected dataset {ex['expects']['dataset']} does not exist", "references"))
    return issues


def validate_data(model: Model, only: set[str] | None = None) -> list[dict]:
    """Bounded checks against source data: identity uniqueness, declared cardinality, unmapped values."""
    issues = []
    for ds in model.all("dataset"):
        if only is not None and ds["id"] not in only:
            continue
        ref = f"dataset:{ds['id']}"
        try:
            sel = dataset_select(ds)
            if ds["identity"]:
                cols = ", ".join(q(i) for i in ds["identity"])
                dup = run_source_query(
                    f"SELECT COUNT(*) FROM (SELECT 1 AS duplicate_key FROM ({sel}) AS d GROUP BY {cols} HAVING COUNT(*) > 1) AS duplicates"
                )["rows"][0][0]
                if dup:
                    issues.append(_issue("error", ref, f"Identity ({', '.join(ds['identity'])}) is not unique: "
                                                       f"{dup} duplicated key(s)", "identity"))
            for f in ds["fields"]:
                vocab = model.vocab(f.get("values"))
                if not vocab:
                    continue
                known = {lit for v in vocab["values"] for lit in v["literals"]}
                rows = run_source_query(
                    f"SELECT {q(f['id'])}, COUNT(*) AS frequency FROM ({sel}) AS d WHERE {q(f['id'])} IS NOT NULL "
                    f"GROUP BY {q(f['id'])} ORDER BY frequency DESC LIMIT 50"
                )["rows"]
                unknown = [(v, n) for v, n in rows if str(v) not in known]
                if unknown:
                    desc = ", ".join(f"{v} ({n} rows)" for v, n in unknown[:5])
                    issues.append(_issue("warning", f"{ref}/fields/{f['id']}",
                                         f"Values in data with no mapping in “{vocab['label']}”: {desc}", "values"))
            for r in ds["relationships"]:
                if not model.dataset(r["to"]):
                    continue
                stats = dataset_match_stats(model, ds["id"], r["to"], [tuple(p) for p in r["match"]])
                declared = r["cardinality"]
                rref = f"{ref}/relationships/{r['id']}"
                if declared in ("many_to_one", "one_to_one") and not stats["right_key_unique"]:
                    issues.append(_issue("error", rref, f"Declared {declared.replace('_', ' ')} but the target has "
                                                        f"several rows per key (max {stats['matches_per_left']['max']})",
                                         "cardinality"))
        except QueryRejected as e:
            issues.append(_issue("error", ref, f"Data check failed: {e}", "data"))
    return issues


def validate(model: Model, data: bool = True, only: set[str] | None = None) -> list[dict]:
    issues = validate_structure(model)
    if data and not any(i["level"] == "error" and i["check"] == "references" for i in issues):
        issues += validate_data(model, only)
    return issues
