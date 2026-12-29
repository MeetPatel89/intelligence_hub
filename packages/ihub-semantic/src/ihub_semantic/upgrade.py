"""Upgrade catalog/v1 object bodies to catalog/v2 (the Ossie-aligned format).

The upgrade works on a whole bundle because v1 and v2 objects do not map one to one:

- a v1 dataset whose source is SQL becomes a dataset when the SQL reads one table, and otherwise a draft
  verified query (see `retire_base_queries`);
- relationships nested in a v1 dataset become top-level Relationship objects. Ossie fixes `from` as the
  many side, so a one-to-many relationship is flipped, and a name used by two datasets gets the owning
  dataset's name as a prefix;
- vocabularies become value mappings with one entry per stored code, owned by the domain of the
  datasets that use them;
- conventions become the instructions in their domain's `ai_context`, and verified examples become tests.

`upgrade` returns the new bundle, the reference renames ({old ref: new ref}) for everything that points
at objects, and notes about anything that could not be carried over.

Format 3 also had base queries: a reviewed SELECT queried like a dataset. `retire_base_queries` turns each one
into a dataset when its SELECT reads one table, and otherwise into a draft verified query that keeps its SQL.
"""

from __future__ import annotations

import copy
import re
from typing import Any

import sqlglot
from pydantic import ValidationError
from sqlglot import exp

from . import expressions as ex
from .models import normalize

LEGACY_QUERY_KIND = "base_query"  # format 3: a reviewed SELECT queried like a dataset

SIMPLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
V1_KINDS = ("domain", "vocabulary", "dataset", "reference_query", "rule", "concept", "verified_example",
            "convention")


def column_expression(column: str) -> dict:
    """Ossie expression for a source column, quoted when it is not a plain identifier."""
    if SIMPLE.match(column):
        try:
            node = ex.parse(column)
            if isinstance(node, exp.Column) and node.name == column and not node.table:
                return {"sql": column}
        except ex.ExpressionError:
            pass
    return {"sql": '"' + column.replace('"', '""') + '"'}


def sql_expression(sql: str) -> dict:
    """An expression over the v1 source row alias `t`. Portable text drops the alias; text that needs
    the source's own syntax (subqueries, for example) keeps it as an ANSI_SQL variant."""
    try:
        node = ex.parse(sql, ex.ANSI)
        stripped = node.transform(
            lambda n: exp.column(n.this.copy()) if isinstance(n, exp.Column) and n.table == "t" else n)
        text = stripped.sql()
        ex.validate(text)
        return {"sql": text}
    except ex.ExpressionError:
        return {"dialects": [{"dialect": ex.ANSI, "expression": sql.strip()}]}


def _replace_refs(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_replace_refs(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _replace_refs(v, mapping) for k, v in value.items()}
    return value


def _operation(op: dict, owner: str, rel_names: dict[tuple[str, str], str]) -> dict:
    (kind, spec), = op.items()

    def filt(f):
        values = f.get("values", [f["value"]] if "value" in f else [])
        return {"field": f["field"], "op": f.get("op", "in"), "values": [str(v) for v in values]}

    if kind == "filter":
        return {"filter": filt(spec)}
    name = rel_names.get((owner, spec["relationship"]), spec["relationship"])
    where = [filt(f) for f in spec.get("filters", [])]
    if kind in ("qualify", "exclude"):
        return {"related": {"relationship": name, "exists": kind == "qualify", "where": where}}
    return {"include": {"relationship": name, "where": where}}


def relationship_names(bundles: list[dict[str, dict[str, dict]]]) -> dict[tuple[str, str], str]:
    """Global names for nested v1 relationships. An id used by more than one dataset in any bundle gets the
    owning dataset's name as a prefix, so names stay the same across every version of a catalog."""
    owners: dict[str, set[str]] = {}
    for bundle in bundles:
        for ds_id, ds in bundle.get("dataset", {}).items():
            for r in ds.get("relationships", []):
                owners.setdefault(r["id"], set()).add(ds_id)
    return {(ds_id, rid): (rid if len(dss) == 1 else f"{ds_id}_{rid}") for rid, dss in owners.items() for ds_id in dss}


def upgrade(v1: dict[str, dict[str, dict]], rel_names: dict[tuple[str, str], str] | None = None, *,
            lossy: bool = False, retired: list[dict] | None = None
            ) -> tuple[dict[str, dict[str, dict]], dict[str, str], list[str]]:
    """`lossy` lets a v1 SQL dataset that reads several tables become a draft verified query; otherwise it is
    an error. `retired` collects the report items of `retire_base_queries`."""
    v1 = copy.deepcopy(v1)
    notes: list[str] = []
    refs: dict[str, str] = {}
    out: dict[str, dict[str, dict]] = {}
    datasets = v1.get("dataset", {})
    domains = v1.get("domain", {})
    default_domain = sorted(domains)[0] if domains else ""

    def put(kind, body):
        out.setdefault(kind, {})[body["name"]] = body if kind == LEGACY_QUERY_KIND else normalize(kind, body)

    # Relationship names are global in v2; nested ids repeat across datasets.
    nested = [(ds_id, r) for ds_id, ds in sorted(datasets.items()) for r in ds.get("relationships", [])]
    rel_names = {**relationship_names([v1]), **(rel_names or {})}

    conventions: dict[str, list[str]] = {}
    for cid, c in sorted(v1.get("convention", {}).items()):
        conventions.setdefault(c["domain"], []).append(c["text"])
        refs[f"convention:{cid}"] = f"domain:{c['domain']}"
    for did, d in sorted(domains.items()):
        ai = {}
        if conventions.get(did):
            ai["instructions"] = "\n\n".join(conventions[did])
        if d.get("example_questions"):
            ai["examples"] = d["example_questions"]
        body = {"name": did, "label": d["label"], "description": d.get("description", ""),
                "owners": d.get("owners", {}), "identifier_default": d.get("identifier_default")}
        if ai:
            body["ai_context"] = ai
        put("domain", body)

    vocab_domains: dict[str, list[str]] = {}
    for ds in datasets.values():
        for f in ds.get("fields", []):
            if f.get("values"):
                vocab_domains.setdefault(f["values"], [])
                if ds["domain"] not in vocab_domains[f["values"]]:
                    vocab_domains[f["values"]].append(ds["domain"])
    for vid, v in sorted(v1.get("vocabulary", {}).items()):
        owners = vocab_domains.get(vid) or [default_domain]
        if len(owners) > 1:
            notes.append(f"Value mapping {vid} is used by {', '.join(owners)}; it now belongs to {owners[0]}")
        values = []
        for item in v.get("values", []):
            if not item.get("literals"):
                notes.append(f"Value mapping {vid}: label {item['label']!r} has no stored code and was dropped")
            for literal in item.get("literals", []):
                values.append({"value": literal, "label": item["label"], "synonyms": item.get("aliases", [])})
        put("value_mapping", {"name": vid, "domain": owners[0], "label": v["label"],
                              "description": v.get("description", ""), "values": values})
        refs[f"vocabulary:{vid}"] = f"value_mapping:{vid}"

    for ds_id, ds in sorted(datasets.items()):
        src = ds.get("source", {})
        kind = "dataset" if src.get("table") else "base_query"
        fields = []
        for f in ds.get("fields", []):
            if f.get("calculated"):
                expression = sql_expression(f["calculated"]["sql"])
            elif f.get("source"):
                expression = column_expression(f["source"])
            else:
                expression = {"sql": "NULL"}
                notes.append(f"Field {ds_id}.{f['id']} had no source column or calculation")
            field = {"name": f["id"], "label": f["label"], "description": f.get("description", ""),
                     "expression": expression, "value_mapping": f.get("values")}
            if f.get("aliases"):
                field["ai_context"] = {"synonyms": f["aliases"]}
            fields.append(field)
            if kind == "base_query":
                refs[f"dataset:{ds_id}/fields/{f['id']}"] = f"base_query:{ds_id}/fields/{f['id']}"
        body = {"name": ds_id, "domain": ds["domain"], "label": ds["label"], "description": ds.get("description", ""),
                "row_meaning": ds.get("row_meaning", ""), "connection": src.get("connection", "demo"),
                "primary_key": ds.get("identity", []), "fields": fields, "settings": ds.get("settings", {})}
        if kind == "dataset":
            body["source"] = src["table"]
            if ds.get("population"):
                body["filter"] = sql_expression(ds["population"])
        else:
            body["source"] = src.get("sql", "").strip()
            body["dialect"] = "sqlite"
            refs[f"dataset:{ds_id}"] = f"base_query:{ds_id}"
            if ds.get("population"):
                body["source"] = f"SELECT * FROM (\n{body['source']}\n) AS t WHERE {ds['population']}"
        put(kind, body)

    for ds_id, r in nested:
        owner = datasets[ds_id]
        name = rel_names[(ds_id, r["id"])]
        here = [a for a, _ in r["match"]]
        there = [b for _, b in r["match"]]
        if r.get("cardinality") == "one_to_many":
            frm, to, fc, tc, card = r["to"], ds_id, there, here, "many_to_one"
        else:
            frm, to, fc, tc, card = ds_id, r["to"], here, there, r.get("cardinality", "many_to_many")
        if r.get("conditions"):
            notes.append(f"Relationship {name}: technical conditions {r['conditions']} cannot be expressed as an "
                         f"equi-join and were dropped; keep the match in a verified query")
        if not r["match"]:
            notes.append(f"Relationship {name} had no match pairs and was dropped")
            continue
        put("relationship", {"name": name, "domain": owner["domain"], "label": r["label"],
                             "description": r.get("description", ""), "from": frm, "to": to,
                             "from_columns": fc, "to_columns": tc, "cardinality": card,
                             "join_type": "left_outer" if r.get("keep_unmatched", True) else "inner"})
        refs[f"dataset:{ds_id}/relationships/{r['id']}"] = f"relationship:{name}"

    for eid, e in sorted(v1.get("verified_example", {}).items()):
        expects = dict(e["expects"])
        owner = expects["dataset"]
        expects["operations"] = [_operation(op, owner, rel_names) for op in expects.get("operations", [])]
        put("test", {"name": eid, "domain": e["domain"], "question": e["question"], "expects": expects,
                     "origin": e.get("origin", ""), "note": e.get("note", "")})
        refs[f"verified_example:{eid}"] = f"test:{eid}"

    studio = {kind: {eid: _replace_refs(body, refs) for eid, body in v1.get(kind, {}).items()}
              for kind in ("reference_query", "rule", "concept")}
    converted, studio_refs, studio_notes = upgrade_studio(out, studio)
    for kind, items in converted.items():
        out.setdefault(kind, {}).update(items)
    refs.update(studio_refs)
    notes += studio_notes
    out, renames, retire_notes, items = retire_base_queries(out, lossy=lossy)
    if retired is not None:
        retired.extend(items)
    return out, compose_refs(refs, renames), notes + retire_notes


def _studio_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48] or "item"


def _literal(member: dict) -> str:
    return "'" + member["text"].replace("'", "''") + "'" if member["string"] else member["text"]


def _value(member: dict):
    if member["string"]:
        return member["text"]
    text = member["text"]
    return float(text) if any(c in text for c in ".eE") else int(text)


def upgrade_studio(model_bodies: dict[str, dict[str, dict]], studio: dict[str, dict[str, dict]]
                   ) -> tuple[dict[str, dict[str, dict]], dict[str, str], list[str]]:
    """Convert stored Knowledge Studio contracts (rules, reference queries, concepts with `id`) to metrics,
    relationships, distinct-row sources, verified queries and concepts. Distinct-row sources are written as
    format 3 base queries; the caller retires them with `retire_base_queries`. `model_bodies` holds the already
    upgraded catalog the contracts refer to; it is extended in place with reused relationships."""
    from .model import Model

    out: dict[str, dict[str, dict]] = {}
    refs: dict[str, str] = {}
    notes: list[str] = []
    model = Model({k: dict(v) for k, v in model_bodies.items()})
    model.elements.setdefault(LEGACY_QUERY_KIND, {})
    rules = studio.get("rule", {})
    queries = studio.get("reference_query", {})

    def put(kind, body):
        body = body if kind == LEGACY_QUERY_KIND else normalize(kind, body)
        out.setdefault(kind, {})[body["name"]] = body
        model.put(kind, body["name"], body)
        return f"{kind}:{body['name']}"

    def unique(kind, base):
        name, n = base, 2
        while model.get(kind, name) or (kind == LEGACY_QUERY_KIND and model.dataset(name)):
            name, n = f"{base}_{n}", n + 1
        return name

    def contract(ref):
        rule = rules.get(ref.removeprefix("rule:")) if ref.startswith("rule:") else None
        return (rule or {}).get("contract") or {}

    def predicate(ref):
        c = contract(ref)
        if c.get("kind") != "value_set":
            return None
        column = f"{c['field']['dataset']}.{c['field']['field']}"
        literals = [_literal(m) for m in c["members"]]
        return f"{column} = {literals[0]}" if c["operator"] == "equals" else f"{column} IN ({', '.join(literals)})"

    def relationship_ref(ref, owner=None):
        if ref.startswith("relationship:"):
            return ref
        c = contract(ref)
        if c.get("kind") != "relationship" or c.get("prerequisites") or any(
                side.get("vocabulary") for eq in c["conditions"] for side in eq.values()):
            return None
        left = c["conditions"][0]["left"]["dataset"]
        pairs = [(eq["left"]["field"], eq["right"]["field"]) for eq in c["conditions"]]
        for rel in model.relationships_between(left, c["target"]):
            if model.join_pairs(rel, left) == pairs:
                return f"relationship:{rel['name']}"
        rule = rules[ref.removeprefix("rule:")]
        return put("relationship", {"name": unique("relationship", f"{left}_to_{c['target']}"), "domain": rule["domain"],
                                    "label": rule["label"], "description": rule.get("description", ""), "from": left,
                                    "to": c["target"], "from_columns": [a for a, _ in pairs],
                                    "to_columns": [b for _, b in pairs], "cardinality": "many_to_many"})

    for rid, rule in sorted(rules.items()):
        c = rule["contract"]
        ref = f"rule:{rid}"
        if c["kind"] == "value_set":
            refs[ref] = f"dataset:{c['field']['dataset']}/fields/{c['field']['field']}"
        elif c["kind"] == "count_non_null":
            preds = [p for p in (predicate(r) for r in c["population"]) if p]
            expression = f"COUNT({c['field']['dataset']}.{c['field']['field']})"
            if preds:
                expression += " FILTER (WHERE " + " AND ".join(preds) + ")"
            refs[ref] = put("metric", {"name": unique("metric", _studio_slug(rule["label"])), "domain": rule["domain"],
                                       "label": rule["label"], "description": rule.get("description", ""),
                                       "dataset": c["field"]["dataset"], "expression": {"sql": expression},
                                       "datatype": "Integer"})
        elif c["kind"] == "relationship":
            rel = relationship_ref(ref)
            if rel:
                refs[ref] = rel
            else:
                notes.append(f"Rule {rid}: a contextual or mapped lookup stays in its query's reviewed SQL")
        elif c["kind"] == "exists_related":
            match = relationship_ref(c["match"]["relationship"])
            if match:
                refs[ref] = match

    def tuple_metric(rid, query):
        """A distinct-tuple count: the query's counted rows become a base query with a COUNT(*) metric."""
        import sqlglot
        from sqlglot import exp
        tree = sqlglot.parse_one(query["sql"], read=query["dialect"])
        sub = tree.args["from_"].this
        rows = tree.copy()
        rows.set("expressions", [exp.Column(this=exp.Star(), table=exp.to_identifier(sub.alias))])
        for table in rows.find_all(exp.Table):
            ds = model.dataset_for_table(table.name, query["domain"])
            if ds:
                table.set("db", None)
                table.set("catalog", None)
                table.set("this", exp.to_identifier(ds["source"].split(".")[-1]))
        c = rules[rid]["contract"]
        fields = []
        for output, column in zip(sub.this.expressions, c["fields"]):
            bound = model.field(column["dataset"], column["field"]) or {}
            name = output.alias_or_name
            fields.append({k: v for k, v in {"name": _studio_slug(name), "label": bound.get("label", name),
                           "expression": column_expression(name), "datatype": bound.get("datatype"),
                           "value_mapping": bound.get("value_mapping")}.items() if v is not None})
        label = rules[rid]["label"]
        shown = [f["label"].lower() for f in fields]
        distinct = "Distinct " + (", ".join(shown) if len(shown) <= 3 else f"{', '.join(shown[:2])} and {len(shown) - 2} more")
        base = put("base_query", {"name": unique("base_query", _studio_slug(distinct)), "domain": query["domain"],
                                  "label": distinct, "connection": query["definition"]["connection"],
                                  "source": rows.sql(dialect=query["dialect"], pretty=True), "dialect": query["dialect"],
                                  "row_meaning": "One distinct combination of " + ", ".join(f["label"] for f in fields),
                                  "fields": fields, "primary_key": [f["name"] for f in fields],
                                  "settings": {"default_columns": [f["name"] for f in fields]}})
        metric = put("metric", {"name": unique("metric", _studio_slug(label)), "domain": query["domain"], "label": label,
                                "description": rules[rid].get("description", ""), "dataset": base.split(":", 1)[1],
                                "expression": {"sql": "COUNT(*)"}, "datatype": "Integer"})
        refs[f"rule:{rid}"] = metric
        names = {col["field"]: f["name"] for col, f in zip(c["fields"], fields)}
        return metric, [names[d] for d in c.get("compatible_dimensions", []) if d in names]

    def sites(query, ref):
        """Literal spans of an approved input: recorded spans, or the equality in WHERE on that field."""
        definition = query["definition"]
        if definition.get("parameter_sites", {}).get(ref):
            return [tuple(span) for span in definition["parameter_sites"][ref]]
        import sqlglot
        from sqlglot import exp
        from .model import field_column
        c = contract(ref)
        column = field_column(model.field(c["field"]["dataset"], c["field"]["field"])) or ""
        tree = sqlglot.parse_one(query["sql"], read=query["dialect"])
        found = []
        for eq in tree.find_all(exp.EQ):
            if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Literal) and \
                    eq.left.name.casefold() == column.casefold() and eq.right.this == c["members"][0]["text"] and \
                    "start" in eq.right.meta:
                found.append((eq.right.meta["start"], eq.right.meta["end"] + 1))
        return found

    for qid, query in sorted(queries.items()):
        definition = query.get("definition")
        refs[f"reference_query:{qid}"] = f"verified_query:{qid}"
        if not definition:
            status = "verified" if query.get("status") in ("verified", "promoted") else "evidence"
            put("verified_query", {"name": qid, "domain": query["domain"], "question": query.get("question") or qid,
                                   "dialect": query["dialect"], "sql": query["sql"], "status": status,
                                   "connection": query.get("connection", "demo")})
            if query.get("parameters"):
                notes.append(f"Query {qid}: detected literal parameters were not carried over; review its inputs")
            continue
        mode, impl = definition["mode"], definition.get("implementation") or {}
        semantic, dimensions = None, []
        if mode == "fully_modeled" and impl.get("kind") == "metric":
            metric = refs.get(impl["metric"])
            if contract(impl["metric"]).get("kind") == "count_distinct_tuples":
                metric, dimensions = tuple_metric(impl["metric"].removeprefix("rule:"), query)
            if metric:
                semantic = {"type": "metric", "metrics": [{"metric": metric.split(":", 1)[1], "alias": impl.get("alias")}]}
        elif mode == "fully_modeled" and impl.get("kind") == "detail":
            semantic = _detail_query(impl, contract, relationship_ref)
            if semantic is None:
                notes.append(f"Query {qid}: its detail shape stays reviewed SQL")
        sql, parameters = query["sql"], []
        edits = []
        for ref, name in sorted(definition.get("inputs", {}).items()):
            c = contract(ref)
            field = c.get("field") or {}
            pname = field.get("field") or "value"
            if pname in [p["name"] for p in parameters]:
                pname = f"{pname}_{len(parameters) + 1}"
            spans = sites(query, ref)
            if not spans:
                notes.append(f"Query {qid}: input {name} could not be located in the SQL and was dropped")
                continue
            edits += [(start, end, pname) for start, end in spans]
            parameters.append({"name": pname, "datatype": "String" if c["members"][0]["string"] else "Integer",
                               "default": _value(c["members"][0]), "field": f"{field['dataset']}.{field['field']}"})
        for start, end, pname in sorted(edits, reverse=True):
            sql = sql[:start] + ":" + pname + sql[end:]
        status = {"evidence_only": "evidence"}.get(mode, "retired" if query.get("status") == "retired" else
                                                        "verified" if query.get("status") == "verified" else "draft")
        questions = definition.get("questions", [])
        put("verified_query", {"name": qid, "domain": query["domain"], "question": query.get("question") or questions[0],
                               "questions": [q for q in questions if q != query.get("question")],
                               "connection": definition["connection"], "dialect": query["dialect"], "sql": sql,
                               "parameters": parameters, "status": status, "semantic_query": semantic,
                               "dimensions": dimensions, "scope": definition.get("scope", ""),
                               "owner": definition.get("owner", ""), "tags": definition.get("tags", []),
                               "artifact": definition.get("artifact", ""),
                               "source_assets": definition.get("source_assets", []),
                               "result_columns": definition.get("result_columns", [])})

    for cid, concept in sorted(studio.get("concept", {}).items()):
        bindings = [refs.get(b, b) for b in concept["bindings"]]
        ai = {"synonyms": concept["aliases"]} if concept.get("aliases") else None
        put("concept", {"name": concept.get("name") or cid, "domain": concept["domain"], "label": concept["label"],
                        "description": concept.get("description") or concept["label"],
                        "category": concept.get("category", "concept"),
                        "bindings": list(dict.fromkeys(bindings)), "ai_context": ai})
        refs[f"concept:{cid}"] = f"concept:{concept.get('name') or cid}"
    refs.update({ref: target for ref, target in refs.items()})
    return out, {k: v for k, v in refs.items() if k != v}, notes


def _detail_query(impl: dict, contract, relationship_ref) -> dict | None:
    """The typed rows query for a stored detail implementation, when it has one."""
    columns, include = [], []
    for join in impl.get("joins", []):
        rel = relationship_ref(join["relationship"])
        if not rel:
            return None
        include.append({"relationship": rel.split(":", 1)[1], "columns": [], "keep_unmatched": join["join"] == "left",
                        "_dataset": None})
    filters = []
    for ref in impl.get("where", []):
        c = contract(ref)
        if c.get("kind") != "value_set" or c["field"]["dataset"] != impl["dataset"]:
            return None
        values = [_value(m) for m in c["members"]]
        filters.append({"field": c["field"]["field"], "op": "eq" if c["operator"] == "equals" else "in", "values": values})
    for projection in impl.get("projection", []):
        column = projection.get("column")
        if not column or column.get("vocabulary"):
            return None
        if column["dataset"] != impl["dataset"]:
            return None
        columns.append(column["field"])
    if include:
        return None
    return {"type": "rows", "dataset": impl["dataset"], "columns": columns, "distinct": impl.get("distinct", False),
            "filters": filters}


def is_v1(kind: str, body: dict) -> bool:
    """Whether a stored or uploaded body is in the v1 shape."""
    if kind in ("vocabulary", "verified_example", "convention"):
        return True
    if kind in ("domain", "dataset"):
        return "id" in body and "name" not in body
    return False


def replace_refs(value: Any, mapping: dict[str, str]) -> Any:
    """Rewrite every string that is exactly an old reference."""
    return _replace_refs(value, mapping)


# ---------------------------------------------------------------- format 3 base queries

def compose_refs(refs: dict[str, str], then: dict[str, str]) -> dict[str, str]:
    """Reference renames followed by a second set of renames; identity entries are dropped."""
    out = {k: _follow(v, then) for k, v in refs.items()}
    out.update({k: v for k, v in then.items() if k not in out})
    return {k: v for k, v in out.items() if k != v}


def _follow(ref: str, mapping: dict[str, str]) -> str:
    for old, new in mapping.items():
        if ref == old or ref.startswith(old + "/"):
            return new + ref[len(old):] if new.startswith("dataset:") or ref == old else ref
    return ref


def _alias_free(node: exp.Expression, alias: str) -> tuple[exp.Expression, list[str]]:
    """The expression with columns of `alias` written bare; columns of any other table are reported."""
    others = []

    def bare(n):
        if isinstance(n, exp.Column) and not isinstance(n.parent, exp.Dot) and not n.is_star:
            if n.table and n.table.casefold() != alias.casefold():
                others.append(n.sql())
            return exp.column(n.this.copy())
        return n
    return node.copy().transform(bare), others


def _portable(node: exp.Expression, what: str) -> str:
    if ex.is_aggregate(node) or node.find(exp.Window):
        raise ValueError(f"{what} aggregates rows")
    text = node.sql(dialect=ex.READ)
    try:
        ex.validate(text)
    except ex.ExpressionError as e:
        raise ValueError(f"{what}: {e}") from e
    return text


def dataset_from_select(body: dict) -> tuple[dict | None, str, list[str]]:
    """A format 3 base query as a dataset when its SELECT reads one table.

    Returns (dataset, "", fields to review) or (None, reason, []). The dataset keeps the base query's name and
    metadata; each field's expression is composed over the projection it read, the WHERE becomes the dataset
    filter and DISTINCT becomes distinct rows, so the dataset has exactly the base query's rows. Fields over a
    computed projection are listed for review, because the projection was rewritten in the portable language."""
    try:
        tree = sqlglot.parse_one(body.get("source") or "", read=body.get("dialect") or "sqlite")
    except sqlglot.errors.SqlglotError as e:
        return None, f"its SQL does not parse ({str(e).splitlines()[0]})", []
    # Knowledge Studio wrote the counted rows of a distinct count as SELECT x.* FROM (SELECT DISTINCT ...) AS x.
    if isinstance(tree, exp.Select) and tree.args.get("from_") is not None and \
            isinstance(tree.args["from_"].this, exp.Subquery) and tree.expressions and \
            all(e.is_star for e in tree.expressions) and \
            not [k for k, v in tree.args.items() if v and k not in ("expressions", "from_")]:
        tree = tree.args["from_"].this.this
    if not isinstance(tree, exp.Select):
        return None, "it is not a single SELECT", []
    extra = [k for k, v in tree.args.items() if v and k not in ("expressions", "from_", "where", "distinct")]
    if extra:
        return None, f"its SELECT uses {', '.join(sorted(extra))}", []
    table = tree.args["from_"].this if tree.args.get("from_") is not None else None
    if not isinstance(table, exp.Table) or [k for k, v in table.args.items() if v and k not in ("this", "db", "catalog", "alias")]:
        return None, "it does not read one table", []
    distinct = tree.args.get("distinct")
    if distinct is not None and (distinct.args.get("on") or distinct.expressions):
        return None, "it uses DISTINCT ON", []
    alias = table.alias_or_name
    outputs: dict[str, exp.Expression] = {}
    computed: set[str] = set()
    try:
        for e in tree.expressions:
            if e.is_star:
                return None, "it selects *", []
            name = e.alias_or_name
            if not name:
                return None, "an output column has no name", []
            node, others = _alias_free(e.unalias(), alias)
            if others:
                return None, f"it reads {others[0]} from another table", []
            if not isinstance(node, exp.Column):
                computed.add(name.casefold())
            outputs[name.casefold()] = node
        fields, review = [], []
        for f in body.get("fields") or []:
            expression = f.get("expression") or {}
            if not expression.get("sql"):
                return None, f"field {f['name']} has only a dialect-specific expression", []
            node = ex.parse(expression["sql"])
            names = ex.columns(node)
            unknown = [n for q, n in names if q or n.casefold() not in outputs]
            if unknown:
                return None, f"field {f['name']} reads {unknown[0]}, which is not an output column", []
            composed = ex.resolve(node, lambda _q, n: outputs[n.casefold()])
            fields.append({**f, "expression": {"sql": _portable(composed, f"field {f['name']}")}})
            if not isinstance(node, exp.Column) or any(n.casefold() in computed for _, n in names):
                review.append(f["name"])
        where = None
        if tree.args.get("where") is not None:
            node, others = _alias_free(tree.args["where"].this, alias)
            if others:
                return None, f"its WHERE reads {others[0]} from another table", []
            where = {"sql": _portable(node, "its WHERE")}
    except (ValueError, ex.ExpressionError) as e:
        return None, str(e), []
    dataset = {k: body[k] for k in ("name", "domain", "label", "description", "row_meaning", "connection",
                                    "primary_key", "unique_keys", "settings", "ai_context") if k in body}
    dataset.update(source=".".join(part.name for part in table.parts), fields=fields, filter=where,
                   distinct=distinct is not None)
    try:
        return normalize("dataset", dataset), "", review
    except ValidationError as e:
        return None, f"the dataset is not valid ({e.errors()[0]['msg']})", []


def _qualifiers(expression: dict) -> set[str]:
    texts = [expression.get("sql") or ""] + [v["expression"] for v in expression.get("dialects") or []]
    out = set()
    for text in filter(None, texts):
        try:
            out |= {q for q, _ in ex.columns(ex.parse(text, ex.ANSI)) if q}
        except ex.ExpressionError:
            continue
    return out


def _query_hits(query: dict | None, names: set[str], relationships: set[str], metrics: set[str]) -> bool:
    if not query:
        return False
    if query.get("dataset") in names:
        return True
    if any((m["metric"] if isinstance(m, dict) else m) in metrics for m in query.get("metrics", [])):
        return True
    if any(step["relationship"] in relationships for step in query.get("related", []) + query.get("include", [])):
        return True
    return any(str(d["field"] if isinstance(d, dict) else d).split(".")[0] in names for d in query.get("dimensions", []))


def retire_base_queries(bundle: dict[str, dict[str, dict]], *, lossy: bool
                        ) -> tuple[dict[str, dict[str, dict]], dict[str, str], list[str], list[dict]]:
    """Replace format 3 base queries. Returns (bundle, reference renames, notes, one report item per query).

    A base query whose SELECT reads one table becomes a dataset with the same name, so nothing that names it
    changes. Any other one becomes a draft verified query that keeps its SQL (when `lossy`; otherwise it is a
    ValueError). Then what needed it as a row source goes: relationships that join it, metrics measured over it,
    tests that expect its rows or use a removed relationship. Verified queries keep their reviewed SQL but lose a
    semantic query or parameter field that used it; concept bindings point at the new verified query."""
    queries = bundle.get(LEGACY_QUERY_KIND) or {}
    out = {k: dict(v) for k, v in bundle.items() if k != LEGACY_QUERY_KIND}
    if not queries:
        return out, {}, [], []
    renames: dict[str, str] = {}
    items: dict[str, dict] = {}
    gone: dict[str, str] = {}
    for name, body in sorted(queries.items()):
        dataset, reason, review = dataset_from_select(body)
        if dataset and name not in out.get("dataset", {}):
            out.setdefault("dataset", {})[name] = dataset
            renames[f"{LEGACY_QUERY_KIND}:{name}"] = f"dataset:{name}"
            items[name] = {"name": name, "outcome": "dataset", "target": f"dataset:{name}", "reason": "",
                           "review": review, "removed": [], "edited": []}
            continue
        reason = reason or f"a dataset is already called {name}"
        if not lossy:
            raise ValueError(f"The SQL of {name} cannot become a dataset ({reason}). A dataset reads one table or "
                             f"view; save the SQL as a verified query.")
        taken = out.setdefault("verified_query", {})
        target, n = name, 1
        while target in taken:
            target, n = (f"{name}_rows" if n == 1 else f"{name}_rows_{n}"), n + 1
        taken[target] = normalize("verified_query", {
            "name": target, "domain": body["domain"], "label": body.get("label", ""),
            "question": body.get("label") or name.replace("_", " "), "description": body.get("description", ""),
            "connection": body.get("connection", "demo"), "dialect": body.get("dialect") or "sqlite",
            "sql": body.get("source") or "", "status": "draft", "tags": ["converted_base_query"],
            "ai_context": body.get("ai_context")})
        gone[name] = target
        renames[f"{LEGACY_QUERY_KIND}:{name}"] = f"verified_query:{target}"
        items[name] = {"name": name, "outcome": "verified_query", "target": f"verified_query:{target}",
                       "reason": reason, "review": [], "removed": [], "edited": []}

    names = set(gone)
    dead_relationships: set[str] = set()
    for rid, r in sorted(out.get("relationship", {}).items()):
        hit = next((n for n in (r["from"], r["to"]) if n in names), None)
        if hit:
            del out["relationship"][rid]
            dead_relationships.add(rid)
            items[hit]["removed"].append(f"relationship:{rid}")
    dead_metrics: set[str] = set()
    for mid, m in sorted(out.get("metric", {}).items()):
        hit = m.get("dataset") if m.get("dataset") in names else next(iter(_qualifiers(m["expression"]) & names), None)
        if hit:
            del out["metric"][mid]
            dead_metrics.add(mid)
            items[hit]["removed"].append(f"metric:{mid}")
    owner = min(names) if names else ""
    for tid, t in sorted(out.get("test", {}).items()):
        expects = t["expects"]
        uses = {(spec or {}).get("relationship") for op in expects.get("operations", []) for spec in op.values()
                if isinstance(spec, dict)}
        if expects.get("dataset") in names or uses & dead_relationships:
            del out["test"][tid]
            items[expects["dataset"] if expects.get("dataset") in names else owner]["removed"].append(f"test:{tid}")
    for qid, q in sorted(out.get("verified_query", {}).items()):
        if qid in gone.values():
            continue
        changed = dict(q)
        if _query_hits(q.get("semantic_query"), names, dead_relationships, dead_metrics):
            changed.update(semantic_query=None, dimensions=[])
        params = [{**p, "field": None} if str(p.get("field") or "").split(".")[0] in names else p
                  for p in q.get("parameters", [])]
        changed["parameters"] = params
        if changed != q:
            out["verified_query"][qid] = normalize("verified_query", changed)
            items[owner]["edited"].append(f"verified_query:{qid}")
    for did, d in sorted(out.get("domain", {}).items()):
        ident = d.get("identifier_default") or {}
        if ident.get("field", "").split(".")[0] in names:
            out["domain"][did] = {**d, "identifier_default": None}
            items[ident["field"].split(".")[0]]["edited"].append(f"domain:{did}")

    def binding(ref: str) -> str | None:
        kind, _, rest = ref.partition(":")
        eid, _, sub = rest.partition("/")
        if kind == "relationship" and eid in dead_relationships or kind == "metric" and eid in dead_metrics:
            return None
        if kind != LEGACY_QUERY_KIND:
            return ref
        if eid in gone:
            return None if sub else f"verified_query:{gone[eid]}"
        return f"dataset:{rest}"
    for cid, concept in sorted(out.get("concept", {}).items()):
        bindings = [b for b in (binding(r) for r in concept.get("bindings", [])) if b]
        if bindings != concept.get("bindings", []):
            out["concept"][cid] = {**concept, "bindings": list(dict.fromkeys(bindings))}
    notes = [f"Base query {i['name']} became {i['target']}" + (f" ({i['reason']})" if i["reason"] else "")
             for i in items.values()]
    return out, renames, notes, list(items.values())
