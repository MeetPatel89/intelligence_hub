"""Direct references from one semantic object to others.

One walker serves draft staging, validation, certification fingerprints and assistant context, so every
part of the product agrees on what an object depends on.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from . import lookups
from .model import Model


def dependencies(model: Model, kind: str, body: dict, *, earlier: bool = False) -> list[str]:
    """References (kind:name or kind:name/fields/field) that `body` uses, in a stable order.

    `earlier` gives a verified query's references as they were named before every field its typed query writes
    was read (`query_names`): the columns, filters and dimensions alone. An approval or a certification recorded
    then lists those, and is still read against them (`studio.provenance.receipt`, `refs.deps`)."""
    out: list[str] = []
    if body.get("domain"):
        out.append(f"domain:{body['domain']}")
    if kind == "domain" and (ident := body.get("identifier_default")):
        ds, _, field = ident["field"].partition(".")
        out += [model.ref(ds), model.field_ref(ds, field)]
    elif kind == "dataset":
        out += [f"value_mapping:{f['value_mapping']}" for f in body.get("fields", []) if f.get("value_mapping")]
        for f in body.get("fields", []):
            if lookups.is_lookup(f):  # the relationships it follows and the field it reads
                out += [f"relationship:{name}" for name in f["lookup"]["via"]]
                if reached := lookups.end(model, body["name"], f["lookup"]):
                    out.append(model.field_ref(reached, f["lookup"]["field"]))
    elif kind == "relationship":
        out += [model.ref(body["from"]), model.ref(body["to"])]
        out += [model.field_ref(body["from"], f) for f in body["from_columns"]]
        out += [model.field_ref(body["to"], f) for f in body["to_columns"]]
    elif kind == "test":
        out.append(model.ref(body["expects"]["dataset"]))
        out += [ref for ref, _ in model.expected_refs(body["expects"])]
    elif kind == "concept":
        out += body["bindings"]
    elif kind == "metric":
        out += _metric_refs(model, body)
    elif kind == "verified_query":
        for table in body.get("source_assets", []):
            ds = model.dataset_for_table(table, body["domain"])
            if ds:
                out.append(f"dataset:{ds['name']}")
        if body.get("semantic_query"):
            out += query_refs(model, body["semantic_query"], earlier=earlier)
        for p in body.get("parameters", []):
            if p.get("field"):
                ds, _, field = p["field"].partition(".")
                out.append(model.field_ref(ds, field))
    return list(dict.fromkeys(out))


def dependents(model: Model, ref: str) -> list[str]:
    """Objects (kind:name) that use `ref` or one of its fields: the inverse of `dependencies`."""
    out = []
    for kind, items in model.elements.items():
        for eid, body in items.items():
            if f"{kind}:{eid}" != ref and any(d == ref or d.startswith(ref + "/")
                                              for d in dependencies(model, kind, body)):
                out.append(f"{kind}:{eid}")
    return out


def _metric_refs(model: Model, body: dict) -> list[str]:
    from . import expressions as ex
    from .compiler import PlanError, metric_home
    try:
        home = metric_home(model, body)
    except PlanError:
        return []
    out = [model.ref(home)]
    if body["expression"].get("sql"):
        try:
            for qualifier, name in ex.columns(ex.parse(body["expression"]["sql"])):
                out.append(model.field_ref(qualifier or home, name))
        except ex.ExpressionError:
            pass
    return out


@dataclass
class Written:
    """One field name a typed query writes: where it is written and what it reads."""
    holder: dict | list
    key: str | int  # holder[key] is the name as written
    site: str  # one of FIELD_SITES
    dataset: str  # the dataset whose field it names
    field: str
    qualifier: str | None = None  # what is written before the field
    qualifies: str | None = None  # what the qualifier is: "dataset", "relationship", or the "alias" of a join
    crosses: str | None = None  # the relationship the name itself crosses, for a group, a dimension or an order
    suffix: str = ""  # what follows the field: the grain in a dated dimension's column

    def write(self, qualifier: str | None, field: str) -> None:
        self.holder[self.key] = (f"{qualifier}." if qualifier else "") + field + self.suffix


# Where a typed query names a field. The walk named the first three alone before it read them all; approvals and
# certifications recorded then list those (`dependencies(earlier=True)`).
FIELD_SITES = ("columns", "filters", "dimensions", "where", "include", "group_by", "order_by")
SITES_BEFORE = FIELD_SITES[:3]


def _kind(query: dict) -> str:
    return query.get("type") or ("metric" if "metrics" in query else "verified" if "query" in query else "rows")


def _metric_names(query: dict) -> list[str]:
    return [m if isinstance(m, str) else m.get("metric", "") for m in query.get("metrics") or []]


def _home(model: Model, query: dict) -> str | None:
    """The dataset a rows or metric query starts from, by name."""
    from .compiler import PlanError, metric_home
    if _kind(query) != "metric":
        return query.get("dataset")
    metric = model.get("metric", next(iter(_metric_names(query)), ""))
    try:
        return metric_home(model, metric) if metric else None
    except PlanError:
        return None


def _own(model: Model, holder, key, site: str, scope: str, *prefixes: tuple[str, str]) -> Written:
    """A name that is a field of `scope`, bare or behind the dataset's name or one of `prefixes` (text, what it
    is). A name the model does not hold, as after a rename the query has not followed, is split where such a
    qualifier ends."""
    from .compiler import unqualified
    text, ds = holder[key], model.dataset(scope)
    qualifier, field = unqualified(model, ds, text, *[p for p, _ in prefixes]) if ds else (None, text)
    if qualifier is None and not model.field(scope, text):
        for prefix in (scope, *[p for p, _ in prefixes]):
            if text.startswith(prefix + "."):
                qualifier, field = prefix, text[len(prefix) + 1:]
                break
    qualifies = None if qualifier is None else "dataset" if qualifier == scope else dict(prefixes)[qualifier]
    return Written(holder, key, site, scope, field, qualifier, qualifies)


def _reached(model: Model, holder, key, site: str, home: str) -> Written:
    """A name of a group, a dimension or an order: a field of `home`, or one across a relationship
    (`compiler.resolve_field`). A name that does not resolve is split where a qualifier the model knows ends."""
    from .compiler import PlanError, resolve_field
    text, ds = holder[key], model.dataset(home)
    try:
        found = resolve_field(model, ds, text) if ds else None
    except PlanError:
        found = None
    if found:
        rel = found.relationship
        qualifies = None if found.qualifier is None else "relationship" if rel and model.relationship(found.qualifier) else "dataset"
        return Written(holder, key, site, found.dataset["name"], found.field["name"], found.qualifier, qualifies,
                       rel and rel["name"])
    if not text.startswith(home + "."):
        for rel, other in model.relationships_of(home):
            for prefix, qualifies in ((rel["name"], "relationship"), (other, "dataset")):
                if text.startswith(prefix + "."):
                    return Written(holder, key, site, other, text[len(prefix) + 1:], prefix, qualifies, rel["name"])
    return _own(model, holder, key, site, home)


def _ordered(model: Model, order: dict, query: dict, home: str) -> Written | None:
    """The field an `order_by` names, when it names one: a column of the dataset, a group or a dimension as the
    query wrote it, an included column, or a dated dimension's column (`field_month`)."""
    by = order.get("by")
    count = query.get("count")
    taken = {*_metric_names(query), *(m.get("alias") for m in query.get("metrics") or [] if isinstance(m, dict)),
             *(d.get("alias") for d in query.get("dimensions") or [] if isinstance(d, dict))}
    if not isinstance(by, str) or by in taken or (by == "count" and isinstance(count, dict)):
        return None
    found = _reached(model, order, "by", "order_by", home)
    if model.field(found.dataset, found.field):
        return found
    for at, step in enumerate(query.get("include") or [], len(query.get("related") or []) + 1):
        rel = model.relationship(step.get("relationship", ""))
        if rel and home in (rel["from"], rel["to"]):
            other = rel["to"] if rel["from"] == home else rel["from"]
            included = _own(model, order, "by", "order_by", other, (rel["name"], "relationship"), (f"r{at}", "alias"))
            if included.qualifier is not None or model.field(other, included.field):
                return included
    for dim in query.get("dimensions") or []:
        if isinstance(dim, dict) and dim.get("grain") and not dim.get("alias"):
            read = _reached(model, dim, "field", "dimensions", home)
            if by == f"{read.field}_{dim['grain']}":
                return Written(order, "by", "order_by", read.dataset, read.field, crosses=read.crosses,
                               suffix=f"_{dim['grain']}")
    return found


def query_names(model: Model, query: dict) -> Iterator[Written]:
    """Every field name a rows or metric query writes, each with the dataset whose field it is.

    The one reading of a stored query's names: `query_refs` lists what they refer to, and `rename` writes
    them again through `Written.write`. The filters and columns are fields of the query's own dataset, a
    step's `where` and `columns` of the dataset across its relationship, and a group, a dimension or an order
    may cross a relationship by its name (`compiler.resolve_field`)."""
    home = _home(model, query) if _kind(query) != "verified" else None
    if not home:
        return
    columns = query.get("columns") or []
    yield from (_own(model, columns, at, "columns", home) for at in range(len(columns)))
    yield from (_own(model, flt, "field", "filters", home) for flt in query.get("filters") or [])
    for step in (query.get("related") or []) + (query.get("include") or []):
        rel = model.relationship(step.get("relationship", ""))
        if not rel or home not in (rel["from"], rel["to"]):
            continue
        other, across = rel["to"] if rel["from"] == home else rel["from"], (rel["name"], "relationship")
        yield from (_own(model, flt, "field", "where", other, across) for flt in step.get("where") or [])
        shown = step.get("columns") or []
        yield from (_own(model, shown, at, "include", other, across) for at in range(len(shown)))
    count = query.get("count")
    groups = (count.get("group_by") if isinstance(count, dict) else None) or []
    yield from (_reached(model, groups, at, "group_by", home) for at in range(len(groups)))
    dimensions = query.get("dimensions") or []
    for at, dim in enumerate(dimensions):
        yield _reached(model, dimensions, at, "dimensions", home) if isinstance(dim, str) else \
            _reached(model, dim, "field", "dimensions", home)
    for order in query.get("order_by") or []:
        if named := _ordered(model, order, query, home):
            yield named


def query_refs(model: Model, query: dict, *, earlier: bool = False) -> list[str]:
    """Catalog objects a typed semantic query names. `earlier`: as the walk named them before it read a step's
    `where` and `columns`, a count's groups and an order (see `dependencies`)."""
    out: list[str] = []
    kind = _kind(query)
    if kind == "verified":
        return [f"verified_query:{query['query']}"]
    if kind == "metric":
        for name in _metric_names(query):
            out.append(f"metric:{name}")
            metric = model.get("metric", name)
            if metric:
                out += _metric_refs(model, metric)
    else:
        out.append(model.ref(query["dataset"]))
    names = list(query_names(model, query))

    def told(*sites: str) -> None:
        for name in names:
            if name.site not in sites or (name.site == "order_by" and not model.field(name.dataset, name.field)):
                continue
            if name.crosses and not earlier:
                out.append(f"relationship:{name.crosses}")
            out.append(model.field_ref(name.dataset, name.field))

    told("columns", "filters")
    for step in (query.get("related") or []) + (query.get("include") or []):
        out.append(f"relationship:{step['relationship']}")
    told("dimensions")
    if not earlier:
        told(*(site for site in FIELD_SITES if site not in SITES_BEFORE))
    return list(dict.fromkeys(out))
