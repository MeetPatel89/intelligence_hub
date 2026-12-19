"""Reference query extraction: SQL -> findings, each with options that become proposals.

Parsing gives structure, profiling gives evidence, people give intent. Join types, WHERE filters and CASE
expressions are treated as hints that need confirmation, never as facts about business meaning.
"""

from __future__ import annotations

import re
from functools import reduce
from itertools import count

import sqlglot
from sqlglot import exp

from . import expressions as ex, refs, store
from .compiler import PlanError, field_tree, q, source_tree
from .config import CONNECTION
from .sources import active_source, read_tree
from .db import QueryRejected, catalog_transaction, run_source_query, source_foreign_keys, source_table
from .diff import diff, item_key
from .lookups import keyed, looked_up
from .model import Model, field_column, is_raw, value_groups
from .models import normalize
from .studio.analysis import fingerprint
from .technical import dataset_match_stats, datatype
from .upgrade import column_expression


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "x"


def humanize(col: str) -> str:
    words = re.sub(r"[_\s]+", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", col)).strip().lower()
    words = re.sub(r"\b(c|id c)$", lambda m: "id" if "id" in m.group(0) else "", words).strip()
    return words[:1].upper() + words[1:]


def _span(node: exp.Expression) -> list[int] | None:
    starts, ends = [], []
    for n in node.walk():
        meta = getattr(n, "meta", None) or {}
        if "start" in meta:
            starts.append(meta["start"])
            ends.append(meta["end"] + 1)
    return [min(starts), max(ends)] if starts else None


def _conjuncts(node: exp.Expression | None) -> list[exp.Expression]:
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _literal(node) -> str | None:
    if isinstance(node, exp.Literal):
        return node.this
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        return "-" + node.this.this
    return None


def _sql_literal(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def discovered_field(column: dict) -> dict:
    field = {"name": slug(column["name"]), "label": humanize(column["name"]),
             "expression": column_expression(column["name"])}
    if dt := datatype(column.get("type")):
        field["datatype"] = dt
        if dt in ("Date", "DateTime", "DateTimeTz", "Time"):
            field["dimension"] = {"is_time": True}
    return field


def discovered_dataset(t: dict, domain: str, model: Model | None = None) -> dict:
    ds_id = slug(t["name"])
    if model and model.dataset(ds_id):
        ds_id += "_" + fingerprint([domain, CONNECTION, t["name"]])[:12]
    return {
        "name": ds_id, "label": humanize(t["name"]).title(), "domain": domain, "connection": CONNECTION,
        "source": t["name"], "row_meaning": "",
        "primary_key": [slug(c["name"]) for c in t["columns"] if c["pk"]],
        "fields": [discovered_field(c) for c in t["columns"]],
        "settings": {"default_columns": [slug(c["name"]) for c in t["columns"][:5]]},
    }


def _bound_dataset(model: Model, table: str, domain: str, prefer: dict) -> dict | None:
    """The raw dataset of `domain` that reads `table` on this connection, preferring `prefer`."""
    t = table.casefold()
    bound = [d for d in model.datasets(domain) if d["connection"] == CONNECTION and is_raw(d)
             and d["source"].split(".")[-1].casefold() == t]
    return next((d for d in bound if d["name"] == prefer["name"]), next(iter(bound), None))


def _fields_for(ds: dict, columns: list[str]) -> list[dict] | None:
    """The fields that read each column unchanged, in order, or None when a column has no such field."""
    found = []
    for column in columns:
        field = next((f for f in ds["fields"] if (field_column(f) or "").casefold() == column.casefold()), None)
        if not field:
            return None
        found.append(field)
    return found


def _key_text(table: str, columns: list[str]) -> str:
    return f"{table}.{columns[0]}" if len(columns) == 1 else f"{table} ({', '.join(columns)})"


def discovered_relationships(model: Model, dataset: str, constraints: list[dict]) -> list[dict]:
    """Relationships the source declares for `dataset` as foreign keys, with the datasets already in its domain.

    Each result is {"body", "evidence"}. A constraint becomes a relationship when both of its tables have a raw
    dataset in the domain on this connection, one of them is `dataset`, and every key column still has a field that
    reads it unchanged. The table holding the key is `from`; the relationship is one-to-one when the source declares
    the key columns unique (`unique`) or they include that dataset's whole primary key, and many-to-one otherwise.
    Constraints the model already expresses (a relationship between the same datasets on the same fields, whatever
    its cardinality) and keys of a table to itself are skipped."""
    ds = model.dataset(dataset)
    if not ds:
        return []
    domain = ds["domain"]
    resolved = []
    for fk in constraints:
        frm = _bound_dataset(model, fk["table"], domain, ds)
        to = _bound_dataset(model, fk["ref_table"], domain, ds)
        if not frm or not to or frm["name"] == to["name"] or ds["name"] not in (frm["name"], to["name"]):
            continue
        from_fields, to_fields = _fields_for(frm, fk["columns"]), _fields_for(to, fk["ref_columns"])
        if from_fields is None or to_fields is None:
            continue
        resolved.append((fk, frm, to, from_fields, to_fields))
    per_pair: dict[tuple[str, str], int] = {}
    for _, frm, to, _, _ in resolved:
        per_pair[frm["name"], to["name"]] = per_pair.get((frm["name"], to["name"]), 0) + 1
    taken = {r["name"] for r in model.all("relationship")}
    seen = set()
    out = []
    for fk, frm, to, from_fields, to_fields in resolved:
        pairs = [(a["name"], b["name"]) for a, b in zip(from_fields, to_fields)]
        key = (frm["name"], to["name"], frozenset(pairs))
        if model.relationship_joining(frm["name"], to["name"], pairs) or key in seen:
            continue
        seen.add(key)
        label, base = f"{frm['label']} to {to['label']}", f"{frm['name']}_to_{to['name']}"
        if per_pair[frm["name"], to["name"]] > 1:  # several keys to one table: name each by its fields
            label += f" ({', '.join(f['label'] for f in from_fields)})"
            base = f"{frm['name']}_{'_'.join(a for a, _ in pairs)}_to_{to['name']}"
        name, n = slug(base), 2
        while name in taken:
            name, n = f"{slug(base)}_{n}", n + 1
        taken.add(name)
        # Each key value appears once on the holder's side too when the source declares the key columns unique, or
        # when they include the holder's whole primary key.
        keyed = bool(frm["primary_key"]) and set(frm["primary_key"]) <= {a for a, _ in pairs}
        body = {"name": name, "domain": domain, "label": label, "from": frm["name"], "to": to["name"],
                "from_columns": [a for a, _ in pairs], "to_columns": [b for _, b in pairs],
                "cardinality": "one_to_one" if fk.get("unique") or keyed else "many_to_one"}
        title = f"Foreign key {fk['name']}" if fk["name"] else "Foreign key"
        out.append({"body": body, "evidence": [f"{title}: {_key_text(fk['table'], fk['columns'])} → "
                                               f"{_key_text(fk['ref_table'], fk['ref_columns'])}"]})
    return out


def seed_relationships(cs_id: str, dataset: str, constraints: list[dict], *, author: str, channel: str = "ui",
                       needs_confirmation_by: str | None = None) -> list[dict]:
    """Stage the relationships the source's foreign keys declare for a newly added dataset.

    Called once, when a table becomes a dataset; nothing re-applies them later, so a person's edit or deletion of a
    seeded relationship stands. Returns the proposals."""
    created = []
    with catalog_transaction():
        for found in discovered_relationships(store.get_model(cs_id), dataset, constraints):
            body = found["body"]
            proposal = store.add_proposal(cs_id, "relationship", body["name"], after=body, channel=channel,
                                          author=author, evidence=found["evidence"],
                                          needs_confirmation_by=needs_confirmation_by,
                                          summary=f"Add relationship “{body['label']}” from the source's foreign key")
            if proposal:
                created.append(proposal)
    return created


class _SourceTables:
    """Source tables by lowercased name, each looked up once when the extractor first asks for it."""

    def __init__(self):
        self._found: dict[str, dict | None] = {}

    def get(self, name: str) -> dict | None:
        key = name.lower()
        if key not in self._found:
            self._found[key] = source_table(name)
        return self._found[key]

    def __contains__(self, name: str) -> bool:
        return self.get(name) is not None


class Extractor:
    def __init__(self, sql: str, dialect: str, model: Model, question: str = "", domain: str | None = None):
        self.sql, self.dialect, self.model, self.question = sql, dialect, model, question
        self.domain = domain if domain and model.get("domain", domain) else model.default_domain()
        self.query_key = refs.digest([sql, dialect, question, self.domain])
        self.param_filters: list[dict] = []
        self.cte_names: set[str] = set()
        self.findings: list[dict] = []
        self.ids = count(1)
        self.schema = _SourceTables()
        self.aliases: dict[str, dict] = {}
        self.base_alias: str | None = None
        self.left_joined: set[str] = set()
        self.null_rejected: set[str] = set()
        self.parameters: list[dict] = []
        self.composite = False
        self.ds_drafts: dict[str, dict] = {}

    # ------------------------------------------------------------ helpers
    def add(self, kind: str, title: str, *, detail: str = "", node=None, spans=None, evidence=None,
            severity: str = "info", options=None, conflict: str | None = None, targets=()) -> dict:
        f = {
            "kind": kind, "title": title, "detail": detail,
            "spans": spans if spans is not None else ([s] if node is not None and (s := _span(node)) else []),
            "evidence": evidence or [], "severity": severity, "conflict": conflict, "options": options or [],
        }
        # A familiar title and ordinal can describe a different option after the draft changes.
        f["id"] = f"f{next(self.ids)}-{refs.digest([self.query_key, f])}"
        links = list(targets)
        if node is not None:
            for column in node.find_all(exp.Column):
                alias, name = self.col(column)
                ds, field = self.ds_for(alias), self.field_for(alias, name)
                if ds and field:
                    links.append(self.model.field_ref(ds["name"], field["name"]))
        f["targets"] = [{"ref": ref, "label": (refs.body_of(self.model, ref) or {}).get("label", ref)}
                        for ref in dict.fromkeys(links)]
        for option in f["options"]:
            proposed = {}
            for prop in option["proposals"]:
                kind, eid, after = prop["kind"], prop["element_id"], prop["after"]
                if not after:
                    continue
                for change in diff(prop.get("base"), after):
                    ref, _, _ = refs.change_targets(kind, eid, change["path"])
                    _, _, section, child = refs.parse(ref)
                    body = next((v for v in after[section] if str(item_key(v)) == child), None) if section else after
                    if body:
                        proposed[ref] = body.get("label") or body.get("question") or eid
            option["targets"] = [{"ref": ref, "label": label} for ref, label in proposed.items()]
        self.findings.append(f)
        return f

    def ds_for(self, alias: str | None) -> dict | None:
        info = self.aliases.get(alias or "")
        return self.model.dataset(info["dataset"]) if info and info["dataset"] else None

    def draft(self, ds: dict) -> dict:
        """Working copy so several options from one extraction can be expressed relative to the same base."""
        return self.ds_drafts.setdefault(ds["name"], ds)

    def col(self, c: exp.Column) -> tuple[str | None, str]:
        alias = c.table or (self.base_alias if len(self.aliases) == 1 else None)
        return alias, c.name

    def field_for(self, alias: str | None, column: str) -> dict | None:
        ds = self.ds_for(alias)
        if not ds:
            return None
        return next((f for f in ds["fields"] if (field_column(f) or "").lower() == column.lower()), None)

    def top_aliases(self, node: exp.Expression) -> set[str]:
        return {c.table for c in node.find_all(exp.Column) if c.table in self.aliases}

    def label_of(self, alias: str) -> str:
        ds = self.ds_for(alias)
        return ds["label"] if ds else self.aliases[alias]["table"]

    # ------------------------------------------------------------ main
    def run(self) -> dict:
        try:
            tree = active_source().qualify(read_tree(self.sql, self.dialect), None, self.dialect)
        except (QueryRejected, sqlglot.errors.SqlglotError) as e:
            return {"findings": [], "errors": [str(e).splitlines()[0]], "parameters": []}
        self.tree = tree
        select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
        if select is None:
            return {"findings": [], "errors": ["Only SELECT queries can be extracted"], "parameters": []}
        self.ctes()
        self.unions()
        self.flatten_prefilters(select)
        self.collect_tables(select)
        self.scan_where_aliases(select)
        self.joins(select)
        self.where(select)
        self.cases(select)
        self.columns(select)
        self.measures(select)
        self.windows()
        self.save_option(select)
        for f in self.findings:
            # "safe" = can be accepted in bulk: no conflict, nothing a person has to confirm, no new meaning
            f["safe"] = bool(f["options"]) and f["severity"] != "conflict" and f["kind"] != "dataset" \
                and f["options"][0]["needs_confirmation_by"] is None
        return {"findings": self.findings, "errors": [], "parameters": self.parameters,
                "tables": [{"alias": a, **v} for a, v in self.aliases.items()]}

    # ------------------------------------------------------------ CTEs, UNION, window functions
    def ctes(self) -> None:
        found = list(self.tree.find_all(exp.CTE))
        self.cte_names = {c.alias.lower() for c in found}
        for cte in found:
            self.add("dataset", f"CTE {cte.alias}: intermediate result", node=cte, severity="warning",
                     detail="A dataset reads one table or view, so this intermediate result stays inside the reviewed "
                            "SQL: save the query as a verified query. If the result has a meaning of its own (a row "
                            "meaning someone would name), publish it as a database view and a dataset over that view.")

    def unions(self) -> None:
        if not isinstance(self.tree, exp.Union):
            return
        branches, stack = [], [self.tree]
        while stack:
            node = stack.pop()
            if isinstance(node, exp.Union):
                stack += [node.right, node.left]
            else:
                branches.append(node)
        evidence = []
        try:
            counts = [run_source_query(f"SELECT COUNT(*) FROM ({self._portable(b).sql(dialect='sqlite')}) AS branch")["rows"][0][0]
                      for b in branches]
            sqls = [self._portable(b).sql(dialect="sqlite") for b in branches]
            distinct = run_source_query(f"SELECT COUNT(*) FROM ({' UNION '.join(sqls)}) AS combined")["rows"][0][0]
            evidence.append("Rows per branch: " + ", ".join(str(n) for n in counts))
            dup = sum(counts) - distinct
            evidence.append(f"{dup} row(s) would be duplicated across or within branches" if dup else
                            "No identical rows across branches in current data")
        except QueryRejected as e:
            evidence.append(f"Could not profile the branches: {e}")
        keeps = "keeps" if self.tree.args.get("distinct") is False else "removes"
        self.add("dataset", f"UNION of {len(branches)} branches: candidate dataset with a union implementation",
                 node=self.tree, severity="warning", evidence=evidence,
                 detail=f"What does one row mean across the branches, and can the same record legitimately come "
                        f"from more than one branch? This query {keeps} duplicates. A union stays as reviewed SQL: "
                        f"save the query as a verified query. The findings below describe the first "
                        f"branch only.")

    def windows(self) -> None:
        for w in self.tree.find_all(exp.Window):
            fn = type(w.this).__name__
            part = list(w.args.get("partition_by") or [])
            order = w.args.get("order")
            order_cols = [o.this for o in order.expressions] if order else []
            ptext = ", ".join(x.sql(dialect=self.dialect) for x in part) or "(whole result)"
            otext = ", ".join(o.sql(dialect=self.dialect) for o in order.expressions) if order else "(no order)"
            ranking = fn in ("RowNumber", "Rank", "DenseRank")
            evidence = []
            sel = w.find_ancestor(exp.Select)
            src = (sel.args.get("from_") or sel.args.get("from")) if sel is not None else None
            cols = part + order_cols
            if ranking and src is not None and isinstance(src.this, exp.Table) and cols and \
                    all(isinstance(c, exp.Column) for c in cols) and src.this.name.lower() in self.schema:
                names = ", ".join(q(c.name) for c in cols)
                try:
                    ties = run_source_query(f"SELECT COUNT(*) FROM (SELECT 1 AS tied FROM {q(src.this.name)} GROUP BY {names} "
                                            f"HAVING COUNT(*) > 1) AS ties")["rows"][0][0]
                    evidence.append(f"{ties} partition/order combination(s) are tied in {src.this.name}, so the "
                                    f"surviving row is not fully determined" if ties else
                                    f"No ties on ({ptext}; {otext}) in current {src.this.name} data")
                except QueryRejected as e:
                    evidence.append(f"Could not check ties: {e}")
            if ranking:
                self.add("survivor", f"Survivor rule candidate: {fn} per {ptext}, ordered by {otext}", node=w,
                         severity="warning", evidence=evidence,
                         detail=f"If the query keeps only the first row, this defines a grain: one row per {ptext}. "
                                "Confirm that this is the dataset's row meaning and identity, and that the ordering "
                                "breaks every tie. Survivor rules stay as reviewed SQL: save the query as a "
                                "verified query.")
            else:
                self.add("measure", f"Window function {w.sql(dialect=self.dialect)[:80]}", node=w,
                         detail="Window calculations are kept as reviewed SQL (a calculated field or a verified "
                                "query); confirm what the value means at the row's grain.")

    def _portable(self, node: exp.Expression) -> exp.Expression:
        return active_source().qualify(node.copy(), None, self.dialect)

    def flatten_prefilters(self, select: exp.Select) -> None:
        """`FROM (SELECT * FROM t WHERE ...) x` is the table t with filters written earlier. Treat it as the
        table plus those filters, so the rest of the query is extracted like the un-nested form."""
        from_ = select.args.get("from_") or select.args.get("from")
        sources = [(from_.this, None)] if from_ is not None else []
        sources += [(j.this, j) for j in select.args.get("joins") or []]
        for src, join in sources:
            inner = src.this if isinstance(src, exp.Subquery) else None
            if not isinstance(inner, exp.Select) or not src.alias:
                continue
            inner_from = inner.args.get("from_") or inner.args.get("from")
            plain = (len(inner.expressions) == 1 and isinstance(inner.expressions[0], exp.Star)
                     and inner_from is not None and isinstance(inner_from.this, exp.Table)
                     and not any(inner.args.get(k) for k in ("joins", "group", "having", "limit", "distinct",
                                                             "order", "qualify", "with_", "with")))
            if not plain:
                continue
            table, where = inner_from.this, inner.args.get("where")
            conds = list(_conjuncts(where.this if where else None))
            if any(c.find(exp.Subquery, exp.Exists) for c in conds):
                continue
            span = _span(src)
            for c in conds:
                for col in c.find_all(exp.Column):
                    col.set("table", exp.to_identifier(src.alias))
            table.set("alias", exp.TableAlias(this=exp.to_identifier(src.alias)))
            src.replace(table)
            for c in conds:
                if join is not None and (join.side or "").upper() == "LEFT":
                    join.set("on", exp.and_(join.args.get("on"), c, copy=False) if join.args.get("on") else c)
                else:
                    select.where(c, copy=False)
            self.add("dataset", f"Derived table {src.alias}: {table.name} filtered early", spans=[span] if span else [],
                     detail=f"The subquery only pre-filters {table.name}, so it is read as the table plus "
                            f"{len(conds)} filter(s). Writing the filters earlier does not change the result.")

    def collect_tables(self, select: exp.Select) -> None:
        from_ = select.args.get("from_") or select.args.get("from")
        sources = [from_.this] if from_ is not None else []
        sources += [j.this for j in select.args.get("joins") or []]
        for n, src in enumerate(sources):
            if not isinstance(src, exp.Table):
                self.add("warning", "Derived table not extracted", node=src, severity="warning",
                         detail="Subqueries in FROM/JOIN are not decomposed; the query stays reviewed SQL.")
                continue
            alias = src.alias_or_name
            ds = next((d for d in self.model.datasets(self.domain) if d["connection"] == CONNECTION and
                       d["source"].split(".")[-1].casefold() == src.name.casefold() and is_raw(d)), None)
            self.aliases[alias] = {"table": src.name, "dataset": ds["name"] if ds else None}
            if n == 0:
                self.base_alias = alias
            if src.name.lower() in self.cte_names and not ds:
                continue
            if ds:
                self.add("dataset", f"{src.name} → dataset “{ds['label']}”", node=src, targets=[self.model.ref(ds["name"])],
                         detail=f"One row = {ds['row_meaning'] or '(row meaning not defined)'}")
            else:
                self.new_dataset_finding(src)

    def new_dataset_finding(self, src: exp.Table) -> None:
        t = self.schema.get(src.name.lower())
        if not t:
            self.add("warning", f"Table {src.name} is not in the technical catalog", node=src, severity="warning")
            return
        body = discovered_dataset(t, self.domain, self.model)
        ds_id = body["name"]
        if self.model.dataset(ds_id):
            self.add("warning", f"{t['name']} needs an explicit dataset binding", node=src, severity="warning")
            return
        self.add("dataset", f"{t['name']} is not published yet", node=src, severity="warning",
                 detail=f"{len(t['columns'])} columns. Publishing it lets the rest of this "
                        "query be extracted; row meaning and identity still need confirmation.",
                 options=[{"label": "Publish as draft dataset", "needs_confirmation_by": None,
                           "proposals": [{"kind": "dataset", "element_id": ds_id, "base": None, "after": body}]}])

    def scan_where_aliases(self, select: exp.Select) -> None:
        for j in select.args.get("joins") or []:
            if (j.side or "").upper() == "LEFT":
                self.left_joined.add(j.this.alias_or_name)
        where = select.args.get("where")
        for c in _conjuncts(where.this if where else None):
            if isinstance(c, exp.Is) or (isinstance(c, exp.Not) and isinstance(c.this, exp.Is)):
                continue
            self.null_rejected |= self.top_aliases(c) & self.left_joined

    # ------------------------------------------------------------ joins -> relationships
    def joins(self, select: exp.Select) -> None:
        linked: dict[tuple[str, str], list[tuple[str, str]]] = {}  # equal columns of two tables joined so far
        for j in select.args.get("joins") or []:
            if not isinstance(j.this, exp.Table):
                continue
            right = j.this.alias_or_name
            join_type = "LEFT" if (j.side or "").upper() == "LEFT" else "INNER"
            effective = "INNER" if right in self.null_rejected else join_type
            on = j.args.get("on")
            pairs: dict[str, list] = {}
            technical: list[tuple[str, str, exp.Expression]] = []
            complex_parts = []
            for c in _conjuncts(on):
                if isinstance(c, exp.EQ) and isinstance(c.left, exp.Column) and isinstance(c.right, exp.Column):
                    (a1, c1), (a2, c2) = self.col(c.left), self.col(c.right)
                    if a1 != a2:
                        if a1 == right:
                            (a1, c1), (a2, c2) = (a2, c2), (a1, c1)
                        pairs.setdefault(a1, []).append((c1, c2, c))
                        continue
                if isinstance(c, (exp.EQ, exp.In)) and isinstance(c.this, exp.Column) and self.top_aliases(c) == {right}:
                    technical.append((right, c.sql(dialect=self.dialect), c))
                    continue
                complex_parts.append(c)
            involved = set(pairs) | {right}
            for c in complex_parts:
                involved |= self.top_aliases(c)
            if len(involved) > 2 or complex_parts:
                self.composite = True
                told = None if complex_parts or technical or len(pairs) != 2 else \
                    self.lookup_finding(right, pairs, linked, join_type, effective, on)
                if told is True:
                    continue
                names = ", ".join(self.label_of(a) for a in sorted(involved))
                self.add("relationship", f"Join of {self.label_of(right)} depends on {len(involved)} tables",
                         node=on, severity="warning",
                         detail=f"The conditions involve {names} together. A pairwise relationship would lose a "
                                f"condition, and conditions must match the same row. {told or ''}Recommended: save "
                                "this query as a verified query (see “Save this query”).")
                continue
            for left, plist in pairs.items():
                if not technical:
                    linked[left, right] = [(mine, theirs) for mine, theirs, _ in plist]
                self.relationship_finding(left, right, plist, technical, join_type, effective, on)

    def lookup_finding(self, right, pairs, linked, join_type, effective, on_node) -> bool | str | None:
        """A join whose key comes from two tables already joined to each other, as one relationship: the table
        between them (the home) reads the other's column through a looked-up field, which needs the other
        (the parent) matched on a declared key. True when the finding was added, text naming the key to declare
        when neither side has one, None when the shape does not apply."""
        first, second = pairs
        link = linked.get((first, second)) or [(b, a) for a, b in linked.get((second, first), [])]
        target, datasets = self.ds_for(right), {alias: self.ds_for(alias) for alias in (first, second)}
        if not link or not target or not all(datasets.values()):
            return None
        keys = {first: [self.field_for(first, a) for a, _ in link], second: [self.field_for(second, b) for _, b in link]}
        if not all(keys[first]) or not all(keys[second]):
            return None  # the finding for the join between them asks for these fields first

        def named(fields: list[dict]) -> str:
            return ", ".join(f["label"] for f in fields)

        choice = next(((home, parent) for home, parent in ((first, second), (second, first))
                       if keyed(datasets[parent], [f["name"] for f in keys[parent]])), None)
        if not choice:
            return (f"To model it, declare a key: {named(keys[second])} of {datasets[second]['label']}, or "
                    f"{named(keys[first])} of {datasets[first]['label']}. The dataset matched on its key can then "
                    "lend its column to the other as a looked-up field. ")
        home, parent = choice
        hds, pds = self.draft(datasets[home]), datasets[parent]
        key = [(mine["name"], theirs["name"]) for mine, theirs in zip(keys[home], keys[parent])]
        after, match, read = hds, [], []
        for column, target_column, _ in pairs[home]:
            mine, theirs = self.field_for(home, column), self.field_for(right, target_column)
            if not mine or not theirs:
                return None
            match.append((mine["name"], theirs["name"]))
        for column, target_column, _ in pairs[parent]:
            lent, theirs = self.field_for(parent, column), self.field_for(right, target_column)
            if not lent or not theirs:
                return None
            name, added = looked_up(after, pds, key, lent["name"])
            if added:
                after = normalize("dataset", {**after, "fields": [*after["fields"], added]})
            read.append(f"{pds['label']} › {lent['label']}")
            match.append((name, theirs["name"]))
        title = f"Join of {target['label']} takes its key from {hds['label']} and {pds['label']}"
        spans = [s for plist in pairs.values() for _, _, n in plist if (s := _span(n))]
        existing = after is hds and self.model.relationship_joining(hds["name"], target["name"], match)
        if existing:
            self.add("relationship", title, spans=spans, targets=[f"relationship:{existing['name']}"],
                     detail=f"Matches published “{existing['label']}”, which reads {' and '.join(read)} on {hds['label']}.")
            return True
        trial = self.model.copy()
        trial.put("dataset", hds["name"], after)
        stats, evidence = self.match_evidence(trial, hds, target, match)
        evidence.insert(0, f"{pds['label']} is matched on its key ({named(keys[parent])}), so each {hds['label']} row "
                           f"reads one value of {' and '.join(read)}.")
        observed = stats["observed_cardinality"] if stats else "many_to_many"
        if observed == "one_to_many":  # Ossie puts the many side in `from`
            frm, to, columns, cardinality = target, hds, [(b, a) for a, b in match], "many_to_one"
        else:
            frm, to, columns, cardinality = hds, target, match, observed
        rel_name = slug(f"{frm['name']}_to_{to['name']}")
        while self.model.relationship(rel_name):
            rel_name = f"{rel_name}_{next(self.ids)}"
        body = {"name": rel_name, "domain": self.domain, "label": f"{frm['label']} to {to['label']}",
                "from": frm["name"], "to": to["name"], "from_columns": [a for a, _ in columns],
                "to_columns": [b for _, b in columns], "cardinality": cardinality}
        suggested = "inner" if effective == "INNER" else "left_outer"
        choices = sorted([("left_outer", "keep rows with no match when adding columns"),
                          ("inner", "drop rows with no match when adding columns")], key=lambda c: c[0] != suggested)
        field = [] if after is hds else [{"kind": "dataset", "element_id": hds["name"], "base": hds, "after": after}]
        self.add("relationship", title, spans=spans, evidence=evidence, options=[{
            "label": f"Read {' and '.join(read)} on {hds['label']} and create the relationship ({text})"
                     + (" — suggested" if jt == suggested else ""),
            "needs_confirmation_by": "reviewer",
            "proposals": [*field, {"kind": "relationship", "element_id": rel_name, "base": None,
                                   "after": {**body, "join_type": jt}}]} for jt, text in choices],
            detail=f"From {join_type} JOIN. {hds['label']} reads {' and '.join(read)} as a looked-up field, so the "
                   f"join is one relationship from {hds['label']} to {target['label']} and no condition is lost. "
                   f"Ask the query from {hds['label']}: it reaches {pds['label']} and {target['label']} in one step each.")
        return True

    def match_evidence(self, model: Model, lds: dict, rds: dict, match: list[tuple[str, str]]) -> tuple[dict | None, list[str]]:
        """How the rows of two datasets match on `match`, measured within the check limits, as evidence lines."""
        try:
            stats = dataset_match_stats(model, lds["name"], rds["name"], match)
        except (QueryRejected, PlanError) as e:
            self.add("warning", "Could not profile the join", detail=str(e), severity="warning")
            return None, []
        evidence = [
            f"{stats['unmatched_left']} of {stats['left_rows']} {lds['label'].lower()} rows have no match "
            f"({stats['unmatched_share']:.0%}); matches per row: min {stats['matches_per_left']['min']}, "
            f"max {stats['matches_per_left']['max']}, avg {stats['matches_per_left']['avg']}",
            f"Observed cardinality: {stats['observed_cardinality'].replace('_', ' ')}"]
        if stats["left_truncated"] or stats["right_truncated"]:
            evidence.append(f"Measured on the first {stats['rows_limit']:,} rows of each side; the rows after "
                            "them were not read.")
        return stats, evidence

    def relationship_finding(self, left, right, plist, technical, join_type, effective, on_node) -> None:
        lds, rds = self.ds_for(left), self.ds_for(right)
        spans = [s for _, _, n in plist if (s := _span(n))]
        if not lds or not rds:
            self.add("relationship", f"Relationship {self.label_of(left)} → {self.label_of(right)}", spans=spans,
                     detail="Publish both tables as datasets first, then extract again.", severity="warning")
            return
        match, missing = [], []
        for lc, rc, _ in plist:
            lf, rf = self.field_for(left, lc), self.field_for(right, rc)
            if not lf:
                missing.append((lds, lc))
            if not rf:
                missing.append((rds, rc))
            if lf and rf:
                match.append((lf["name"], rf["name"]))
        for ds, column in missing:
            self.missing_field_finding(ds, column)
        if missing:
            self.add("relationship", f"Relationship {lds['label']} → {rds['label']} needs fields first", spans=spans,
                     severity="warning", detail="Add the missing fields above, then extract again.")
            return
        title = f"{lds['label']} → {rds['label']} on " + " and ".join(f"{a} = {b}" for a, b in match)
        if technical:
            self.composite = True
            conditions = "; ".join(text for _, text, _ in technical)
            self.add("relationship", title, spans=spans, severity="warning",
                     detail=f"The join also requires {conditions}. A relationship matches equal fields only, so "
                            "this join is reviewed SQL: save the query as a verified query (see “Save this query”).")
            return
        stats, evidence = self.match_evidence(self.model, lds, rds, match)
        if effective != join_type:
            evidence.append("The WHERE clause filters on the LEFT-joined table, so it behaves like an INNER JOIN.")
        join_text = f"{join_type} JOIN" + (" (effectively INNER)" if effective != join_type else "")
        suggested = "inner" if effective == "INNER" else "left_outer"
        match_set = set(match)
        for rel in self.model.relationships_between(lds["name"], rds["name"]):
            rel_set = set(self.model.join_pairs(rel, lds["name"]))
            ref = f"relationship:{rel['name']}"
            if rel_set == match_set:
                note = "" if rel["join_type"] == suggested else (
                    f" The query's {join_text} keeps only rows that have a match; asking for such rows uses an "
                    f"existence filter, so the relationship needs no change.")
                self.add("relationship", title, spans=spans, evidence=evidence, targets=[ref],
                         detail=f"Matches published “{rel['label']}”.{note}")
                return
            union = sorted(rel_set | match_set)
            pairs = union if rel["from"] == lds["name"] else [(b, a) for a, b in union]
            after = {**rel, "from_columns": [a for a, _ in pairs], "to_columns": [b for _, b in pairs]}
            self.add("relationship", title, spans=spans, evidence=evidence, severity="conflict",
                     conflict=f"Published “{rel['label']}” matches on "
                              f"{' and '.join(f'{a} = {b}' for a, b in sorted(rel_set))}; this query also requires "
                              f"{' and '.join(f'{a} = {b}' for a, b in sorted(match_set - rel_set)) or 'different fields'}.",
                     options=[{"label": "Add the query's match conditions to the published relationship",
                               "needs_confirmation_by": "reviewer",
                               "proposals": [{"kind": "relationship", "element_id": rel["name"], "base": rel,
                                              "after": after}]}])
            return
        observed = stats["observed_cardinality"] if stats else "many_to_many"
        if observed == "one_to_many":  # Ossie puts the many side in `from`
            frm, to, pairs, cardinality = rds, lds, [(b, a) for a, b in match], "many_to_one"
        else:
            frm, to, pairs, cardinality = lds, rds, match, observed
        rel_name = slug(f"{frm['name']}_to_{to['name']}")
        while self.model.relationship(rel_name):
            rel_name = f"{rel_name}_{next(self.ids)}"
        body = {"name": rel_name, "domain": self.domain, "label": f"{frm['label']} to {to['label']}",
                "from": frm["name"], "to": to["name"], "from_columns": [a for a, _ in pairs],
                "to_columns": [b for _, b in pairs], "cardinality": cardinality}
        choices = [("left_outer", "keep rows with no match when adding columns"),
                   ("inner", "drop rows with no match when adding columns")]
        choices.sort(key=lambda c: c[0] != suggested)
        options = [{"label": f"Create relationship ({text})" + (" — suggested" if jt == suggested else ""),
                    "needs_confirmation_by": "reviewer",
                    "proposals": [{"kind": "relationship", "element_id": rel_name, "base": None,
                                   "after": {**body, "join_type": jt}}]} for jt, text in choices]
        self.add("relationship", f"New relationship: {title}", spans=spans, evidence=evidence, options=options,
                 detail=f"From {join_text}. A query keeps rows that have (or lack) a match with an existence filter, "
                        f"or shows the related rows; the relationship itself only states how rows match.")

    def missing_field_finding(self, ds: dict, column: str) -> None:
        draft = self.draft(ds)
        fid = slug(column)
        if any(f["name"] == fid for f in draft["fields"]):
            fid = f"{fid}_{next(self.ids)}"
        field = {"name": fid, "label": humanize(column), "expression": column_expression(column)}
        after = {**draft, "fields": draft["fields"] + [field]}
        self.add("field", f"Column {column} is not a field of {ds['label']}", severity="warning",
                 options=[{"label": f"Add field “{humanize(column)}”", "needs_confirmation_by": None,
                           "proposals": [{"kind": "dataset",
                                          "element_id": ds["name"], "base": draft, "after": after}]}])

    # ------------------------------------------------------------ WHERE -> parameters, population, values
    def where(self, select: exp.Select) -> None:
        where = select.args.get("where")
        if not where:
            return
        dom = self.model.get("domain", self.domain or "") or {}
        ident = (dom.get("identifier_default") or {}).get("pattern")
        column_count = any(isinstance(a.this, exp.Column) for a in select.find_all(exp.Count)
                           if a.find_ancestor(exp.Select) is select)
        for alias in self.null_rejected:
            self.add("warning", f"WHERE removes rows kept by LEFT JOIN {self.label_of(alias)}", severity="warning",
                     detail="A condition on a LEFT-joined table in WHERE discards the unmatched rows the LEFT JOIN "
                            "preserved. If that is intended, the join is really an INNER JOIN (Qualify). If not, "
                            "move the condition into ON.")
        for c in _conjuncts(where.this):
            column, literals = None, []
            if isinstance(c, exp.EQ):
                if isinstance(c.left, exp.Column) and _literal(c.right) is not None:
                    column, literals = c.left, [_literal(c.right)]
                elif isinstance(c.right, exp.Column) and _literal(c.left) is not None:
                    column, literals = c.right, [_literal(c.left)]
            elif isinstance(c, exp.In) and isinstance(c.this, exp.Column):
                lits = [_literal(x) for x in c.expressions]
                if lits and all(x is not None for x in lits):
                    column, literals = c.this, lits
            if column is None:
                if c.find(exp.Case):
                    continue  # handled by CASE extraction
                self.add("filter", "Filter not extracted", node=c, detail=c.sql(dialect=self.dialect),
                         severity="warning")
                continue
            alias, col = self.col(column)
            ds, f = self.ds_for(alias), self.field_for(alias, col)
            if not ds or not f:
                self.add("filter", f"Filter on {col} = {', '.join(literals)}", node=c, severity="warning",
                         detail="Column is not a published field; publish/add it to interpret this filter.")
                continue
            for lit in literals:
                self.parameters.append({"literal": lit, "field": f"{ds['name']}.{f['name']}"})
            self.param_filters.append({"sql": c.sql(), "alias": alias, "column": col, "literals": literals,
                                       "field": f"{ds['name']}.{f['name']}"})
            is_ident = ident and all(re.fullmatch(ident, x) for x in literals)
            draft = self.draft(ds)
            column_sql = column_expression(col)["sql"]
            pred = (f"{column_sql} = {_sql_literal(literals[0])}" if len(literals) == 1 else
                    f"{column_sql} IN ({', '.join(_sql_literal(x) for x in literals)})")
            options = [
                {"label": "Always apply as the dataset's filter", "needs_confirmation_by": "business_owner",
                 "proposals": [{"kind": "dataset", "element_id": ds["name"], "base": draft,
                                "after": {**draft, "filter": {"sql": pred}}}]}]
            self.add("filter", f"{ds['label']} › {f['label']} = {', '.join(literals)}", node=c,
                     detail="Analyze the query to model this filter within the count." if column_count else (
                             "Looks like an identifier, so it is treated as a question input (parameter). "
                             if is_ident else "Treated as a question input (parameter) by default. ")
                            + "Is it part of what the dataset means, or just this question's input?",
                     options=[] if is_ident or column_count else options)
            mapping = self.model.value_mapping(f.get("value_mapping"))
            if mapping:
                labels = {str(code): label for label, codes in value_groups(mapping).items() for code in codes}
                for lit in literals:
                    if lit in labels:
                        self.add("values", f"{lit} → {labels[lit]} in “{mapping['label']}”", node=c,
                                 targets=[f"value_mapping:{mapping['name']}"])
                    else:
                        after = {**mapping, "values": mapping["values"] + [{"value": lit, "label": lit}]}
                        self.add("values", f"{lit} is not in value mapping “{mapping['label']}”", node=c,
                                 severity="warning",
                                 options=[{"label": f"Add {lit} to “{mapping['label']}” (business name to confirm)",
                                           "needs_confirmation_by": "business_owner",
                                           "proposals": [{"kind": "value_mapping", "element_id": mapping["name"],
                                                          "base": mapping, "after": after}]}])
            elif not is_ident and all(len(x) <= 6 for x in literals):
                self.value_set_option(ds, f, col, c)

    def value_set_option(self, ds: dict, f: dict, col: str, node) -> None:
        try:
            rows = run_source_query(f"SELECT {q(col)}, COUNT(*) FROM {q(ds['source'])} "
                                    f"WHERE {q(col)} IS NOT NULL GROUP BY {q(col)} ORDER BY 2 DESC LIMIT 25")["rows"]
        except (QueryRejected, KeyError, TypeError):
            return
        vid = slug(f"{ds['name']}_{f['name']}")
        mapping = {"name": vid, "domain": ds["domain"], "label": f"{ds['label']} {f['label'].lower()}",
                   "values": [{"value": str(v), "label": str(v)} for v, _ in rows]}
        draft = self.draft(ds)
        fields = [{**x, "value_mapping": vid} if x["name"] == f["name"] else x for x in draft["fields"]]
        self.add("values", f"{f['label']} looks like a code field without a value mapping", node=node,
                 evidence=[f"Distinct values: {', '.join(f'{v} ({n})' for v, n in rows[:10])}"],
                 options=[{"label": "Create a value mapping from the data (business names to confirm)",
                           "needs_confirmation_by": "business_owner",
                           "proposals": [{"kind": "value_mapping", "element_id": vid, "base": None, "after": mapping},
                                         {"kind": "dataset", "element_id": ds["name"], "base": draft,
                                          "after": {**draft, "fields": fields}}]}])

    # ------------------------------------------------------------ CASE -> value sets or calculated fields
    def cases(self, select: exp.Select) -> None:
        for case in select.find_all(exp.Case):
            if case.find_ancestor(exp.Case) is not None:
                continue
            ifs = case.args.get("ifs") or []
            subject = case.this
            simple = []
            for i in ifs:
                cond, val = i.this, _literal(i.args.get("true"))
                if subject is not None and isinstance(subject, exp.Column) and _literal(cond) is not None and val:
                    simple.append((subject, _literal(cond), val))
                elif isinstance(cond, exp.EQ) and isinstance(cond.left, exp.Column) and _literal(cond.right) and val:
                    simple.append((cond.left, _literal(cond.right), val))
            columns = {(c.table, c.name.lower()) for c, _, _ in simple}
            if simple and len(simple) == len(ifs) and len(columns) == 1:
                self.simple_case(case, simple)
            else:
                self.calculated_case(case)

    def simple_case(self, case, simple) -> None:
        column = simple[0][0]
        alias, col = self.col(column)
        ds, f = self.ds_for(alias), self.field_for(alias, col)
        groups: dict[str, list[str]] = {}
        for _, lit, label in simple:
            groups.setdefault(label, []).append(lit)
        mapping = "; ".join(f"{label} ← {', '.join(lits)}" for label, lits in groups.items())
        if not ds or not f:
            self.add("values", f"CASE maps {col} literals to labels", node=case, detail=mapping, severity="warning")
            return
        vid = slug(f"{ds['name']}_{f['name']}")
        body = {"name": vid, "domain": ds["domain"], "label": f"{f['label']}",
                "values": [{"value": lit, "label": label} for label, lits in groups.items() for lit in lits]}
        draft = self.draft(ds)
        fields = [{**x, "value_mapping": vid} if x["name"] == f["name"] else x for x in draft["fields"]]
        existing = self.model.value_mapping(f.get("value_mapping"))
        self.add("values", f"CASE maps {f['label']} codes to business names", node=case, detail=mapping,
                 severity="conflict" if existing else "info",
                 conflict=f"Field already uses value mapping “{existing['label']}”; compare before replacing."
                 if existing else None,
                 options=[{"label": "Create a value mapping and attach it to the field",
                           "needs_confirmation_by": "business_owner",
                           "proposals": [{"kind": "value_mapping", "element_id": vid, "base": None, "after": body},
                                         {"kind": "dataset",
                                          "element_id": ds["name"], "base": draft,
                                          "after": {**draft, "fields": fields}}]}])

    def calculated_case(self, case: exp.Case) -> None:
        owners = self.top_aliases(case)
        if len(owners) != 1:
            self.add("calculated", "Calculated expression spans several tables", node=case, severity="warning",
                     detail="Keep this logic in a verified query (reviewed SQL).")
            return
        alias = owners.pop()
        ds = self.ds_for(alias)
        if not ds:
            self.add("calculated", "Calculated expression found", node=case, severity="warning",
                     detail="Its table is not a published dataset.")
            return
        expr = case.copy()
        for c in expr.find_all(exp.Column):
            if c.table == alias:
                c.replace(exp.column(c.this.copy()))
        bare = expr.sql(dialect=self.dialect)
        try:
            ex.validate(bare)
            expression = {"sql": bare}
        except ex.ExpressionError:
            with_alias = case.copy()
            for c in with_alias.find_all(exp.Column):
                if c.table == alias:
                    c.replace(exp.column(c.this.copy(), table="t"))
            # Outside the portable subset: keep the source-row alias t and write generic SQL that the
            # compiler transpiles for the source, as calculated fields always were.
            expression = {"dialects": [{"dialect": ex.ANSI, "expression": with_alias.sql(pretty=True)}]}
        fid = f"calc_{next(self.ids)}"
        candidate = {"name": fid, "label": "Calculated value", "expression": expression,
                     "description": "Extracted from a reference query; rename."}
        evidence, conflict, severity = [], None, "info"
        tables = {t.name.lower() for t in case.find_all(exp.Table)}
        try:
            new_sql = field_tree(ds, candidate, "sqlite").sql(dialect="sqlite")
        except PlanError as e:
            new_sql = None
            evidence.append(f"Could not compare with published fields: {e}")
        for f in ds["fields"]:
            if field_column(f) is not None or new_sql is None:
                continue
            try:
                tree = field_tree(ds, f, "sqlite")
            except PlanError:
                continue
            ftables = {t.name.lower() for t in tree.find_all(exp.Table)}
            if not tables or not (tables & ftables):
                continue
            try:
                rows = run_source_query(
                    f"SELECT published, proposed, COUNT(*) AS n FROM (SELECT ({tree.sql(dialect='sqlite')}) AS published, "
                    f"({new_sql}) AS proposed FROM {q(ds['source'])} AS t) AS compared "
                    "GROUP BY published, proposed ORDER BY n DESC")["rows"]
            except QueryRejected as e:
                evidence.append(f"Could not compare with {f['label']}: {e}")
                continue
            evidence.append({"crosstab": {"against": f["label"], "rows": rows}})
            null_diff = sum(n for p, qv, n in rows if (p is None) != (qv is None))
            severity = "conflict"
            conflict = (f"Similar to published field “{f['label']}” but behaves differently"
                        + (f": {null_diff} rows are empty on one side and not the other (e.g. missing key handling)."
                           if null_diff else "; compare the value crosstab below."))
        draft = self.draft(ds)
        after = {**draft, "fields": draft["fields"] + [candidate]}
        self.add("calculated", f"Calculated expression on {ds['label']}", node=case,
                 detail=expression.get("sql") or expression["dialects"][0]["expression"],
                 evidence=evidence, severity=severity, conflict=conflict,
                 options=[{"label": "Add as a new calculated field", "needs_confirmation_by": "developer",
                           "proposals": [{"kind": "dataset", "element_id": ds["name"], "base": draft, "after": after}]}])

    # ------------------------------------------------------------ SELECT list, measures
    def columns(self, select: exp.Select) -> None:
        ds = self.ds_for(self.base_alias)
        if not ds:
            return
        cols = []
        for e in select.expressions:
            node = e.this if isinstance(e, exp.Alias) else e
            if isinstance(node, exp.Column):
                alias, col = self.col(node)
                if alias == self.base_alias and (f := self.field_for(alias, col)):
                    cols.append(f["name"])
        if cols and cols != ds["settings"]["default_columns"]:
            draft = self.draft(ds)
            self.add("columns", f"Selected {ds['label']} columns differ from the defaults",
                     detail=f"Query: {', '.join(cols)}. Defaults: {', '.join(ds['settings']['default_columns'])}.",
                     options=[{"label": "Use the query's columns as defaults", "needs_confirmation_by": "business_owner",
                               "proposals": [{"kind": "dataset",
                                              "element_id": ds["name"], "base": draft,
                                              "after": {**draft, "settings": {"default_columns": cols}}}]}])

    def measures(self, select: exp.Select) -> None:
        aggs = [a for e in select.expressions for a in e.find_all(exp.AggFunc)]
        for a in aggs:
            evidence = []
            detail = "This aggregate is kept only with the saved reference query."
            distinct_count = isinstance(a, exp.Count) and isinstance(a.this, exp.Distinct)
            if distinct_count:
                detail += " COUNT(DISTINCT …) can hide a fan-out from a join. Verify which identity should be counted."
            elif isinstance(a, exp.Count) and isinstance(a.this, (exp.Star, exp.Column)) and not a.expressions \
                    and a.find_ancestor(exp.Select) is select and not a.find_ancestor(exp.Window, exp.Filter):
                detail, evidence = self.row_count(a.this, select)
            self.add("measure", f"Aggregate {a.sql(dialect=self.dialect)}", node=a,
                     severity="warning" if distinct_count else "info", detail=detail, evidence=evidence)

    def row_count(self, argument: exp.Expression, select: exp.Select) -> tuple[str, list[str]]:
        column = argument.name if isinstance(argument, exp.Column) else None
        alias = self.col(argument)[0] if column else self.base_alias
        ds = self.ds_for(alias)
        if not ds:
            return "Identify the dataset being counted to verify this row count.", []
        table = ds["source"].split(".")[-1]
        schema = self.schema.get(table.lower())
        if schema is None:
            return f"The source table for {ds['label']} is unavailable. Its row count could not be checked.", []
        detail = f"The catalog answers counts by counting {ds['label']} dataset rows with the requested filters and grouping."
        if select.args.get("joins"):
            detail += " This SQL counts joined rows. Check repeated and unmatched rows when verifying the result."
        filtered = source_tree(ds, "sqlite").args.get("where") if ds.get("filter") else None
        where = f" WHERE {filtered.this.sql(dialect='sqlite')}" if filtered else ""
        source = f"FROM {q(table)} AS t{where}"
        try:
            if column:
                name = next((c["name"] for c in schema["columns"] if c["name"].lower() == column.lower()), None)
                if not name:
                    return detail, [f"Could not find {column} in the discovered columns of {table}."]
                detail += f" COUNT({column}) excludes NULL. Count rows where {column} is present to match it."
                total, empty = run_source_query(f"SELECT COUNT(*), COUNT(*) - COUNT(t.{q(name)}) {source}")["rows"][0]
                return detail, [f"{empty} of {total} dataset rows have {name} empty (NULL) before query filters or joins."]
            # Evidence must be exact, so count this one table within the query budget rather than use statistics.
            total = run_source_query(f"SELECT COUNT(*) {source}")["rows"][0][0]
            return detail, [f"COUNT(*) includes all {total} dataset rows before query filters or joins."]
        except QueryRejected:
            return detail, ["The source could not provide row-count evidence for this dataset."]

    # ------------------------------------------------------------ save
    def _ensure_output(self, select: exp.Select, alias: str | None, column: str) -> str:
        """Name of the SELECT output that carries alias.column, adding it to the SELECT if it is not there."""
        names = []
        for e in select.expressions:
            node = e.this if isinstance(e, exp.Alias) else e
            if isinstance(node, exp.Column) and node.name.lower() == column.lower() and \
                    (node.table or alias) == alias:
                return e.alias_or_name
            names.append(e.alias_or_name.lower())
        name = column if column.lower() not in names else f"{alias}_{column}"
        select.select(exp.column(column, table=alias).as_(name), copy=False)
        return name

    def build_promoted(self, strip: set[str] | None = None) -> dict | None:
        """The query with question-specific filters (parameters) removed and their columns exposed as outputs,
        so variants can be compared for any value. `strip` limits which parameter fields are removed (None = all)."""
        portable = self._portable(self.tree)
        select = portable if isinstance(portable, exp.Select) else None
        stripped: dict[str, str] = {}
        identity: list[tuple[str, str]] | None = None
        plain = select is not None and not select.args.get("group") and \
            not any(e.find(exp.AggFunc) or e.find(exp.Star) for e in select.expressions)
        if plain:
            by_sql = {p["sql"]: p for p in self.param_filters}
            where = select.args.get("where")
            keep = []
            for c in _conjuncts(where.this if where else None):
                pf = by_sql.get(c.sql())
                if pf and (strip is None or pf["field"] in strip):
                    stripped[pf["field"]] = self._ensure_output(select, pf["alias"], pf["column"])
                    if pf["alias"] in self.left_joined:  # the filter also rejected unmatched rows; keep that
                        keep.append(exp.column(pf["column"], table=pf["alias"]).is_(exp.null()).not_())
                else:
                    keep.append(c)
            if where:
                select.set("where", exp.Where(this=reduce(lambda a, b: exp.and_(a, b), keep)) if keep else None)
            base = self.ds_for(self.base_alias)
            if base and base["primary_key"]:
                fields = [self.model.field(base["name"], i) for i in base["primary_key"]]
                if all(f and field_column(f) for f in fields):
                    identity = [(f["name"], self._ensure_output(select, self.base_alias, field_column(f)))
                                for f in fields]
        first = select if select is not None else portable.find(exp.Select)
        outputs = [e.alias_or_name for e in first.expressions]
        if not outputs or any(not o or o == "*" for o in outputs) or \
                len({o.lower() for o in outputs}) != len(outputs):
            return None
        return {"sql": portable.sql(dialect="sqlite", pretty=True), "outputs": outputs, "stripped": stripped,
                "identity": identity}

    def save_option(self, select: exp.Select) -> None:
        dom = self.domain
        base = slug(self.question)[:40] if self.question else f"query_{refs.digest(self.sql)[:6]}"
        rq_id = base
        rq = {"name": rq_id, "domain": dom, "question": self.question or rq_id.replace("_", " "),
              "connection": CONNECTION, "dialect": self.dialect, "sql": self.sql, "status": "draft"}
        options = [{"label": "Save as a draft verified query", "needs_confirmation_by": None,
                    "proposals": [{"kind": "verified_query", "element_id": rq_id, "base": None, "after": rq}]}]
        params = ", ".join(f"{p['literal']} → {p['field']}" for p in self.parameters) or "none"
        self.add("save", "Save this query", detail=f"Parameters detected: {params}.",
                 severity="warning" if self.composite else "info", options=options)


def extract(sql: str, model: Model, dialect: str = "sqlite", question: str = "",
            domain: str | None = None) -> dict:
    return Extractor(sql, dialect, model, question, domain).run()


def apply_option(cs_id: str | None, option: dict, evidence: list, user: str, *, as_assistant: bool = False) -> dict:
    """Stage every part of a finding together, including the first change set if needed."""
    confirmation = option.get("needs_confirmation_by") or ("developer" if as_assistant else None)
    channel = "assistant" if as_assistant else "reference_query"
    author = f"assistant (for {user})" if as_assistant else user
    # A new dataset brings the relationships its table's foreign keys declare; read them before taking the lock.
    adds_dataset = any(p["kind"] == "dataset" and p.get("base") is None for p in option["proposals"])
    # An invalid body is refused when its proposal is added; it only contributes no table here.
    new_tables = {str(p["after"].get("source") or "").split(".")[-1] for p in option["proposals"]
                  if p["kind"] == "dataset" and p.get("base") is None} - {""}
    constraints = source_foreign_keys(new_tables) if adds_dataset else []
    created = []
    with catalog_transaction():
        cs_id = cs_id or store.create_change_set("Reference query extraction", user)["id"]
        for prop in option["proposals"]:
            proposal = store.add_proposal(cs_id, prop["kind"], prop["element_id"], after=prop["after"],
                base=prop.get("base"), use_base=True, channel=channel, author=author,
                evidence=evidence, needs_confirmation_by=confirmation)
            if proposal:
                created.append(proposal)
                if prop["kind"] == "dataset" and prop.get("base") is None:
                    created += seed_relationships(cs_id, prop["element_id"], constraints, author=author,
                                                  channel=channel, needs_confirmation_by=confirmation)
    return {"change_set_id": cs_id, "proposals": created}
