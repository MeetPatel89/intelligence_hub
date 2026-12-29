"""Strict Apache Ossie documents: export one semantic model per domain, and import one as catalog objects.

The catalog's own format is an Ossie superset (see models.py). Strict Ossie allows no extra keys, so export moves
ours into `nonportable_extensions` under the INTELLIGENCE_HUB vendor, and import restores them. A document
written by another tool imports with defaults for what Ossie does not say:

- labels come from names (`order_id` → "Order id");
- a relationship is `many_to_one`, since Ossie's `from` is the many side, and its `join_type` is `left_outer`,
  because Ossie leaves the join type to the tool;
- a dataset whose `source` is a SELECT over one table becomes a dataset over that table (anything else is
  rejected: save that SQL as a verified query);
- a dataset-scoped metric's single-part field names are qualified with its dataset.

Deviations from Ossie are deliberate and limited to this module:

- An Ossie field's `label` is a categorization tag. Ours is display text, exported as an extension. An imported
  Ossie label is kept as `ai_context.category` and exported back as the Ossie label.
- Metrics are exported model-scoped, because our expressions use `dataset.field` names, which Ossie requires
  there. A metric's home dataset travels in its extension.
- Value mappings, verified queries, concepts and tests have no Ossie counterpart. They travel whole in the
  model's extension, so a round trip through Ossie loses nothing.

The pinned spec version is OSSIE_VERSION. The models below mirror `core-spec/ossie-schema.json` of that version,
and a test compares them with the vendored schema.
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field as PField, ValidationError

from . import expressions as ex
from .compiler import PlanError, lookup_subquery
from .models import normalize
from .upgrade import dataset_from_select
from .yaml_io import Dumper, ParseIssue

OSSIE_VERSION = "0.3.0.dev0"
VENDOR = "INTELLIGENCE_HUB"

DataType = Literal["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz",
                   "Opaque"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class OAIContext(BaseModel):
    model_config = ConfigDict(extra="allow")
    instructions: str | None = None
    synonyms: list[str] | None = None
    examples: list[str] | None = None


class OExtension(_Strict):
    vendor_name: str = PField(min_length=1)
    data: dict


class ODialectExpression(_Strict):
    dialect: str = PField(min_length=1)
    expression: str = PField(min_length=1)


class OExpression(_Strict):
    sql: str | None = PField(default=None, min_length=1)
    dialects: list[ODialectExpression] | None = PField(default=None, min_length=1)


class ODimension(_Strict):
    is_time: bool | None = None


class OField(_Strict):
    name: str = PField(min_length=1)
    expression: OExpression
    dimension: ODimension | None = None
    label: str | None = None
    description: str | None = None
    datatype: DataType | None = None
    ai_context: str | OAIContext | None = None
    nonportable_extensions: list[OExtension] | None = None


class OMetric(_Strict):
    name: str = PField(min_length=1)
    expression: OExpression
    description: str | None = None
    datatype: DataType | None = None
    ai_context: str | OAIContext | None = None
    nonportable_extensions: list[OExtension] | None = None


class ODataset(_Strict):
    name: str = PField(min_length=1)
    source: str = PField(min_length=1)
    primary_key: list[str] | None = PField(default=None, min_length=1)
    unique_keys: list[list[str]] | None = PField(default=None, min_length=1)
    description: str | None = None
    ai_context: str | OAIContext | None = None
    fields: list[OField] | None = None
    metrics: list[OMetric] | None = None
    nonportable_extensions: list[OExtension] | None = None


class ORelationship(_Strict):
    name: str = PField(min_length=1)
    from_: str = PField(alias="from", min_length=1)
    to: str = PField(min_length=1)
    from_columns: list[str] = PField(min_length=1)
    to_columns: list[str] = PField(min_length=1)
    ai_context: str | OAIContext | None = None
    nonportable_extensions: list[OExtension] | None = None


class OSemanticModel(_Strict):
    version: Literal["0.3.0.dev0"]
    name: str = PField(min_length=1)
    description: str | None = None
    ai_context: str | OAIContext | None = None
    datasets: list[ODataset] = PField(min_length=1)
    relationships: list[ORelationship] | None = None
    metrics: list[OMetric] | None = None
    nonportable_extensions: list[OExtension] | None = None


# ---------------------------------------------------------------- export

def _clean(value):
    """Drop empty values, which strict Ossie rejects (`dialects: []`) or which only add noise."""
    if isinstance(value, dict):
        out = {k: _clean(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _ext(data: dict) -> list[dict] | None:
    data = _clean(data)
    return [{"vendor_name": VENDOR, "data": data}] if data else None


class _Export:
    def __init__(self, model=None):
        self.model = model
        self.moved: Counter[str] = Counter()
        self.dropped: list[str] = []

    def extra(self, body: dict, keys: tuple[str, ...]) -> dict:
        data = {k: body.get(k) for k in keys}
        self.moved.update(k for k, v in _clean(data).items())
        return data

    def ai(self, body: dict) -> dict | None:
        ai = _clean(copy.deepcopy(body.get("ai_context") or {}))
        ai.pop("category", None)
        return ai or None

    def field(self, f: dict, ds: dict | None = None) -> dict:
        category = (f.get("ai_context") or {}).get("category")
        return _clean({"name": f["name"], "expression": f.get("expression") or self.looked_up(f, ds),
                       "dimension": f.get("dimension"),
                       "label": category, "description": f.get("description"), "datatype": f.get("datatype"),
                       "ai_context": self.ai(f),
                       "nonportable_extensions": _ext(self.extra(f, ("label", "value_mapping", "lookup")))})

    def looked_up(self, f: dict, ds: dict | None) -> dict:
        """A lookup field as the subquery it stands for: an Ossie field is an expression. The `lookup` itself
        travels in the field's extension, and an import restores it from there."""
        try:
            text = lookup_subquery(self.model, ds, f).sql()
        except PlanError as e:
            self.dropped.append(f"field {ds['name']}.{f['name']}: its lookup cannot be followed ({e}), written as NULL")
            text = "NULL"
        return {"dialects": [{"dialect": "ANSI_SQL", "expression": text}]}

    def dataset(self, b: dict) -> dict:
        data = self.extra(b, ("label", "row_meaning", "connection", "settings", "filter", "distinct"))
        if b.get("settings") == {"default_columns": []}:
            data.pop("settings")
        return _clean({"name": b["name"], "source": b["source"], "primary_key": b.get("primary_key"),
                       "unique_keys": b.get("unique_keys"), "description": b.get("description"),
                       "ai_context": self.ai(b), "fields": [self.field(f, b) for f in b["fields"]],
                       "nonportable_extensions": _ext(data)})

    def relationship(self, r: dict) -> dict:
        return _clean({"name": r["name"], "from": r["from"], "to": r["to"], "from_columns": r["from_columns"],
                       "to_columns": r["to_columns"], "ai_context": self.ai(r),
                       "nonportable_extensions": _ext(self.extra(r, ("label", "description", "cardinality", "join_type")))})

    def metric(self, m: dict) -> dict:
        return _clean({"name": m["name"], "expression": m["expression"], "description": m.get("description"),
                       "datatype": m.get("datatype"), "ai_context": self.ai(m),
                       "nonportable_extensions": _ext(self.extra(m, ("label", "dataset")))})


def export_domain(model, domain: str) -> tuple[dict, dict]:
    """One strict Ossie document for a domain, and a report of what moved to extensions or was left out."""
    dom = model.get("domain", domain)
    if dom is None:
        raise ValueError(f"Unknown domain {domain}")
    e = _Export(model)
    tabular = [b for b in model.all("dataset") if b["domain"] == domain]
    if not tabular:
        raise ValueError(f"Domain {domain} has no datasets; an Ossie model needs at least one")
    names = {b["name"] for b in tabular}
    relationships = []
    for r in model.all("relationship"):
        if r["domain"] != domain and not (r["from"] in names and r["to"] in names):
            continue
        if r["from"] in names and r["to"] in names:
            relationships.append(e.relationship(r))
        else:
            e.dropped.append(f"relationship {r['name']}: joins a dataset outside domain {domain}")
    carried = {kind: [{k: v for k, v in b.items() if k != "domain"} for b in model.all(kind) if b["domain"] == domain]
               for kind in ("value_mapping", "verified_query", "concept", "test")}
    doc = _clean({
        "version": OSSIE_VERSION, "name": domain, "description": dom.get("description") or dom["label"],
        "ai_context": e.ai(dom),
        "datasets": [e.dataset(b) for b in tabular],
        "relationships": relationships,
        "metrics": [e.metric(m) for m in model.all("metric") if m["domain"] == domain],
        "nonportable_extensions": _ext({"domain": e.extra(dom, ("label", "owners", "identifier_default")),
                                        **{f"{k}s": v for k, v in carried.items()}}),
    })
    OSemanticModel.model_validate(doc)
    report = {"moved_to_extensions": dict(sorted(e.moved.items())),
              "carried_in_model_extension": {f"{k}s": len(v) for k, v in carried.items() if v},
              "dropped": e.dropped}
    return doc, report


def dump(doc: dict) -> str:
    return yaml.dump(doc, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=110)


# ---------------------------------------------------------------- import

def _ours(extensions: list[OExtension] | None, where: str, report: dict) -> dict:
    data = {}
    for x in extensions or []:
        if x.vendor_name == VENDOR:
            data.update(x.data)
        else:
            report["dropped"].append(f"{where}: {x.vendor_name} extension (kept only by its own tool)")
    return data


def _label(name: str) -> str:
    text = re.sub(r"[_\-]+", " ", name).strip()
    return text[:1].upper() + text[1:] if text else name


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "model"


def _ai(value, extra: dict | None = None) -> dict | None:
    ai = {"instructions": value} if isinstance(value, str) else (value.model_dump(exclude_none=True) if value else {})
    ai.update(extra or {})
    return ai or None


def _expr(e: OExpression) -> dict:
    return e.model_dump(exclude_none=True)


def _is_query(source: str) -> bool:
    return bool(re.match(r"\s*(select|with)\b", source, re.I))


def _qualify(expression: dict, dataset: str, fields: set[str]) -> dict:
    """A dataset-scoped metric names its dataset's fields by single-part name; ours use dataset.field.

    Rewritten by token position, so the rest of the expression stays exactly as written."""
    if not expression.get("sql"):
        return expression
    text = expression["sql"]
    for name in fields:
        text = ex.rename_reference(text, (None, name), (dataset, name))
    return {**expression, "sql": text}


def import_document(raw: dict, *, connection: str = "demo", dialect: str = "sqlite",
                    filename: str = "ossie.yaml") -> tuple[list[dict], dict]:
    """Catalog objects from a strict Ossie document, as `[{kind, id, body, file}]` ready for files.propose."""
    try:
        doc = OSemanticModel.model_validate(raw)
    except ValidationError as e:
        raise ParseIssue([{"file": filename, "path": ".".join(map(str, err["loc"])),
                           "message": f"{'.'.join(map(str, err['loc']))}: {err['msg']}"} for err in e.errors()])
    report: dict = {"defaults": [], "dropped": []}
    model_ext = _ours(doc.nonportable_extensions, "model", report)
    domain = _slug(doc.name)
    dom_ext = model_ext.get("domain") or {}
    out: list[tuple[str, dict]] = [("domain", {
        "name": domain, "label": dom_ext.get("label") or doc.name, "description": doc.description or "",
        "owners": dom_ext.get("owners") or {}, "identifier_default": dom_ext.get("identifier_default"),
        "ai_context": _ai(doc.ai_context)})]
    for ds in doc.datasets:
        data = _ours(ds.nonportable_extensions, f"dataset {ds.name}", report)
        query = data.get("kind") == "base_query" or _is_query(ds.source)
        if not data:
            report["defaults"].append(f"dataset {ds.name}: label, row meaning and connection set by default")
        fields = []
        for f in ds.fields or []:
            fdata = _ours(f.nonportable_extensions, f"field {ds.name}.{f.name}", report)
            fields.append({"name": f.name, "label": fdata.get("label") or _label(f.name),
                           "description": f.description or "",
                           # Our lookup, when the field carries one: its expression is the subquery written for it.
                           **({"lookup": fdata["lookup"]} if fdata.get("lookup") else {"expression": _expr(f.expression)}),
                           "datatype": f.datatype, "dimension": f.dimension.model_dump() if f.dimension else None,
                           "value_mapping": fdata.get("value_mapping"),
                           "ai_context": _ai(f.ai_context, {"category": f.label} if f.label else None)})
        body = {"name": ds.name, "domain": domain, "label": data.get("label") or _label(ds.name),
                "description": ds.description or "", "row_meaning": data.get("row_meaning") or ds.description or "",
                "connection": data.get("connection") or connection, "source": ds.source,
                "primary_key": ds.primary_key or [], "unique_keys": ds.unique_keys or [], "fields": fields,
                "settings": data.get("settings") or {}, "ai_context": _ai(ds.ai_context)}
        if query:
            # Our earlier exports carried base queries: a dataset whose source is a SELECT. One that reads a single
            # table becomes a dataset over that table; anything else stays outside the semantic model.
            converted, reason, _ = dataset_from_select({**body, "dialect": data.get("dialect") or dialect})
            if converted is None:
                raise ParseIssue([{"file": filename, "path": f"datasets.{ds.name}.source",
                                   "message": f"Dataset {ds.name}: its source is a query that cannot become a dataset "
                                              f"({reason}). A dataset reads one table or view; save that SQL as a "
                                              "verified query."}])
            body = converted
        else:
            if data.get("filter"):
                body["filter"] = data["filter"]
            if data.get("distinct"):
                body["distinct"] = True
        out.append(("dataset", body))
        for m in ds.metrics or []:
            out.append(("metric", _metric(m, domain, report, ds.name, {f.name for f in ds.fields or []})))
    for r in doc.relationships or []:
        data = _ours(r.nonportable_extensions, f"relationship {r.name}", report)
        if "cardinality" not in data:
            report["defaults"].append(f"relationship {r.name}: many_to_one, left_outer")
        out.append(("relationship", {
            "name": r.name, "domain": domain, "label": data.get("label") or _label(r.name),
            "description": data.get("description", ""), "from": r.from_, "to": r.to,
            "from_columns": r.from_columns, "to_columns": r.to_columns,
            "cardinality": data.get("cardinality", "many_to_one"), "join_type": data.get("join_type", "left_outer"),
            "ai_context": _ai(r.ai_context)}))
    for m in doc.metrics or []:
        out.append(("metric", _metric(m, domain, report)))
    for kind in ("value_mapping", "verified_query", "concept", "test"):
        for b in model_ext.get(f"{kind}s", []):
            out.append((kind, {**b, "domain": domain}))
    docs, errors = [], []
    for kind, body in out:
        try:
            normal = normalize(kind, body)
        except ValidationError as e:
            errors += [{"file": filename, "element": f"{kind}:{body.get('name')}",
                        "path": ".".join(map(str, err["loc"])),
                        "message": f"{kind} {body.get('name')}: {'.'.join(map(str, err['loc']))}: {err['msg']}"}
                       for err in e.errors()]
            continue
        docs.append({"kind": kind, "id": normal["name"], "body": normal, "file": filename})
    if errors:
        raise ParseIssue(errors)
    return docs, report


def _metric(m: OMetric, domain: str, report: dict, home: str | None = None, fields: set[str] | None = None) -> dict:
    data = _ours(m.nonportable_extensions, f"metric {m.name}", report)
    expression = _expr(m.expression)
    if home:
        expression = _qualify(expression, home, fields or set())
    return {"name": m.name, "domain": domain, "label": data.get("label") or _label(m.name),
            "description": m.description or "", "dataset": data.get("dataset") or home,
            "expression": expression, "datatype": m.datatype, "ai_context": _ai(m.ai_context)}


def read(text: str, filename: str = "ossie.yaml") -> dict:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise ParseIssue([{"file": filename, "line": mark.line + 1 if mark else None, "message": f"Cannot parse: {e}"}])
    if not isinstance(raw, dict):
        raise ParseIssue([{"file": filename, "message": "An Ossie document is a mapping"}])
    return raw
