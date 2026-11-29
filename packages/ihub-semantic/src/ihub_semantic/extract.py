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

from . import refs, store
from .compiler import q
from .config import CONNECTION
from .sources import active_source, read_tree
from .db import QueryRejected, catalog_transaction, run_source_query, source_schema
from .describe import USE_SHORT
from .diff import diff
from .model import Model
from .studio.analysis import fingerprint
from .technical import dataset_match_stats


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


def discovered_dataset(t: dict, domain: str, model: Model | None = None) -> dict:
    ds_id = slug(t["name"])
    if model and model.dataset(ds_id):
        ds_id += "_" + fingerprint([domain, CONNECTION, t["name"]])[:12]
    return {
        "id": ds_id, "label": humanize(t["name"]).title(), "domain": domain,
        "source": {"connection": CONNECTION, "table": t["name"]}, "row_meaning": "",
        "identity": [slug(c["name"]) for c in t["columns"] if c["pk"]],
        "fields": [{"id": slug(c["name"]), "label": humanize(c["name"]), "source": c["name"]} for c in t["columns"]],
        "settings": {"default_columns": [slug(c["name"]) for c in t["columns"][:5]]},
    }


class Extractor:
    def __init__(self, sql: str, dialect: str, model: Model, question: str = "", domain: str | None = None):
        self.sql, self.dialect, self.model, self.question = sql, dialect, model, question
        self.domain = domain if domain and model.get("domain", domain) else model.default_domain()
        self.query_key = refs.digest([sql, dialect, question, self.domain])
        self.param_filters: list[dict] = []
        self.cte_names: set[str] = set()
        self.findings: list[dict] = []
        self.ids = count(1)
        self.schema = {t["name"].lower(): t for t in source_schema()}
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
                    links.append(refs.make("dataset", ds["id"], "fields", field["id"]))
        f["targets"] = [{"ref": ref, "label": refs.body_of(self.model, ref)["label"]} for ref in dict.fromkeys(links)]
        for option in f["options"]:
            proposed = {}
            for prop in option["proposals"]:
                kind, eid, after = prop["kind"], prop["element_id"], prop["after"]
                if not after:
                    continue
                for change in diff(prop.get("base"), after):
                    ref, _, _ = refs.change_targets(kind, eid, change["path"])
                    _, _, section, child = refs.parse(ref)
                    body = next((v for v in after[section] if v["id"] == child), None) if section else after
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
        return self.ds_drafts.setdefault(ds["id"], ds)

    def col(self, c: exp.Column) -> tuple[str | None, str]:
        alias = c.table or (self.base_alias if len(self.aliases) == 1 else None)
        return alias, c.name

    def field_for(self, alias: str | None, column: str) -> dict | None:
        ds = self.ds_for(alias)
        if not ds:
            return None
        return next((f for f in ds["fields"] if (f.get("source") or "").lower() == column.lower()), None)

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
            body = cte.this
            outputs = [e.alias_or_name for e in body.expressions] if isinstance(body, exp.Select) else []
            uses_ctes = {t.name.lower() for t in body.find_all(exp.Table)} & self.cte_names
            options = []
            if outputs and all(o and o != "*" for o in outputs) and len(set(outputs)) == len(outputs) and not uses_ctes:
                ds_id = slug(cte.alias)
                ds = {"id": ds_id, "label": humanize(cte.alias).title(), "domain": self.domain,
                      "source": {"connection": CONNECTION, "sql": self._portable(body).sql(dialect="sqlite", pretty=True)},
                      "row_meaning": "", "identity": [],
                      "fields": [{"id": slug(o), "label": humanize(o), "source": o} for o in outputs],
                      "settings": {"default_columns": [slug(o) for o in outputs[:5]]}}
                options.append({"label": "Publish this CTE as a derived (query-backed) dataset",
                                "needs_confirmation_by": "developer",
                                "proposals": [{"kind": "dataset", "element_id": ds_id, "base": None, "after": ds}]})
            self.add("dataset", f"CTE {cte.alias}: candidate derived dataset", node=cte, severity="warning",
                     detail="Does this intermediate result have a meaning of its own (a row meaning someone would "
                            "name)? If yes, publish it as a derived dataset. If it only exists to make this query "
                            "work, keep it inside the query and promote the query as a whole.", options=options)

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
                        f"promote the query to a query-backed dataset. The findings below describe the first "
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
                                "breaks every tie. Survivor rules stay as reviewed SQL: promote the query to a "
                                "query-backed dataset whose identity is the partition columns.")
            else:
                self.add("measure", f"Window function {w.sql(dialect=self.dialect)[:80]}", node=w,
                         detail="Window calculations are kept as reviewed SQL (a calculated field or a query-backed "
                                "dataset); confirm what the value means at the row's grain.")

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
                         detail="Subqueries in FROM/JOIN are not decomposed. Promote the query if needed.")
                continue
            alias = src.alias_or_name
            ds = next((d for d in self.model.datasets(self.domain) if d["source"]["connection"] == CONNECTION and
                       (d["source"].get("table") or "").casefold() == src.name.casefold()), None)
            if src.name.lower() in self.cte_names:
                ds = self.model.dataset(slug(src.name))  # a CTE published as a derived dataset earlier
            self.aliases[alias] = {"table": src.name, "dataset": ds["id"] if ds else None}
            if n == 0:
                self.base_alias = alias
            if src.name.lower() in self.cte_names and not ds:
                continue
            if ds:
                self.add("dataset", f"{src.name} → dataset “{ds['label']}”", node=src, targets=[refs.make("dataset", ds["id"])],
                         detail=f"One row = {ds['row_meaning'] or '(row meaning not defined)'}")
            else:
                self.new_dataset_finding(src)

    def new_dataset_finding(self, src: exp.Table) -> None:
        t = self.schema.get(src.name.lower())
        if not t:
            self.add("warning", f"Table {src.name} is not in the technical catalog", node=src, severity="warning")
            return
        body = discovered_dataset(t, self.domain, self.model)
        ds_id = body["id"]
        if self.model.dataset(ds_id):
            self.add("warning", f"{t['name']} needs an explicit dataset binding", node=src, severity="warning")
            return
        self.add("dataset", f"{t['name']} is not published yet", node=src, severity="warning",
                 detail=f"{t['row_count']} rows, {len(t['columns'])} columns. Publishing it lets the rest of this "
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
                names = ", ".join(self.label_of(a) for a in sorted(involved))
                self.add("relationship", f"Join of {self.label_of(right)} depends on {len(involved)} tables",
                         node=on, severity="warning",
                         detail=f"The conditions involve {names} together. A pairwise relationship would lose a "
                                "condition, and conditions must match the same row. Recommended: promote this query to "
                                "a query-backed dataset (see “Save or promote”), or model it as an existing "
                                "query-backed relationship.")
                continue
            for left, plist in pairs.items():
                self.relationship_finding(left, right, plist, technical, join_type, effective, on)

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
                match.append([lf["id"], rf["id"]])
        for ds, column in missing:
            self.missing_field_finding(ds, column)
        if missing:
            self.add("relationship", f"Relationship {lds['label']} → {rds['label']} needs fields first", spans=spans,
                     severity="warning", detail="Add the missing fields above, then extract again.")
            return
        conditions = []
        for _, text, n in technical:
            cond = n.copy()
            for c in cond.find_all(exp.Column):
                f = self.field_for(right, c.name)
                c.replace(exp.column(f["id"] if f else c.name, table="r"))
            conditions.append(cond.sql(dialect="sqlite"))
        try:
            stats = dataset_match_stats(self.model, lds["id"], rds["id"], [tuple(m) for m in match])
        except QueryRejected as e:
            stats = None
            self.add("warning", "Could not profile the join", detail=str(e), severity="warning")
        evidence = []
        if stats:
            evidence.append(
                f"{stats['unmatched_left']} of {stats['left_rows']} {lds['label'].lower()} rows have no match "
                f"({stats['unmatched_share']:.0%}); matches per row: min {stats['matches_per_left']['min']}, "
                f"max {stats['matches_per_left']['max']}, avg {stats['matches_per_left']['avg']}")
            evidence.append(f"Observed cardinality: {stats['observed_cardinality'].replace('_', ' ')}")
        if effective != join_type:
            evidence.append("The WHERE clause filters on the LEFT-joined table, so it behaves like an INNER JOIN.")
        hint = "qualify" if effective == "INNER" else (
            "enrich" if stats and stats["right_key_unique"] else "expand")
        match_set = {tuple(m) for m in match}
        existing, reverse = None, None
        for owner, rel, reversed_ in self.model.relationships_between(lds["id"], rds["id"]):
            rel_set = {tuple(m) for m in rel["match"]}
            if reversed_:
                reverse = rel
                continue
            existing = (owner, rel, rel_set)
            if rel_set == match_set:
                break
        title = f"{lds['label']} → {rds['label']} on " + " and ".join(f"{a} = {b}" for a, b in match)
        join_text = f"{join_type} JOIN" + (" (effectively INNER)" if effective != join_type else "")
        if existing:
            owner, rel, rel_set = existing
            owner_ds = self.draft(self.model.dataset(owner))
            if rel_set != match_set:
                missing_pairs = match_set - rel_set
                after = _with_rel(owner_ds, rel["id"], match=sorted([list(p) for p in (rel_set | match_set)]))
                self.add("relationship", title, spans=spans, evidence=evidence, severity="conflict",
                         conflict=f"Published “{rel['label']}” matches on "
                                  f"{' and '.join(f'{a} = {b}' for a, b in sorted(rel_set))}; this query also requires "
                                  f"{' and '.join(f'{a} = {b}' for a, b in sorted(missing_pairs)) or 'different pairs'}.",
                         options=[{"label": "Add the query's match conditions to the published relationship",
                                   "needs_confirmation_by": "reviewer",
                                   "proposals": [{"kind": "dataset", "element_id": owner, "base": owner_ds,
                                                  "after": after}]}])
            elif hint in rel["uses"] or (hint == "enrich" and "expand" in rel["uses"]):
                self.add("relationship", title, spans=spans, evidence=evidence,
                         targets=[refs.make("dataset", owner, "relationships", rel["id"])],
                         detail=f"Matches published “{rel['label']}” "
                                f"({', '.join(USE_SHORT[u] for u in rel['uses'])}). {join_text} is consistent.")
            else:
                after = _with_rel(owner_ds, rel["id"], uses=list(dict.fromkeys(rel["uses"] + [hint])))
                why = (f"{join_text} only keeps {lds['label'].lower()} that have a match — that is "
                       f"{USE_SHORT[hint]}." if hint == "qualify" else
                       f"{join_text} keeps {lds['label'].lower()} without a match — that is {USE_SHORT[hint]}.")
                self.add("relationship", title, spans=spans, evidence=evidence, severity="conflict",
                         conflict=f"Published “{rel['label']}” allows {', '.join(USE_SHORT[u] for u in rel['uses'])} "
                                  f"only. {why}",
                         detail="Is the INNER JOIN there because you only want rows that have a match (Qualify), or "
                                "because every row always has one? Evidence below shows how many rows have none."
                         if hint == "qualify" else "",
                         options=[{"label": f"Add use {USE_SHORT[hint]} to “{rel['label']}”",
                                   "needs_confirmation_by": "reviewer",
                                   "proposals": [{"kind": "dataset", "element_id": owner, "base": owner_ds,
                                                  "after": after}]}])
            return
        rel_id = slug(f"{lds['id']}_to_{rds['id']}")
        card = stats["observed_cardinality"] if stats else "many_to_many"
        base_rel = {"id": rel_id, "label": f"{lds['label']} to {rds['label']}", "to": rds["id"], "match": match,
                    "conditions": conditions, "cardinality": card, "keep_unmatched": True}
        options = []
        uses_opts = [("qualify", "Create as Qualify (keep rows that have a match)")]
        if stats and stats["right_key_unique"]:
            uses_opts.append(("enrich", "Create as Enrich (add one related row's columns, keep all rows)"))
        uses_opts.append(("expand", "Create as Expand (one row per match, keep unmatched rows)"))
        uses_opts.sort(key=lambda u: u[0] != hint)
        draft = self.draft(lds)
        for use, label in uses_opts:
            after = {**draft, "relationships": draft["relationships"] + [{**base_rel, "uses": [use]}]}
            options.append({"label": label + (" — suggested" if use == hint else ""),
                            "needs_confirmation_by": "reviewer",
                            "proposals": [{"kind": "dataset", "element_id": lds["id"], "base": draft, "after": after}]})
        reverse_note = (f" The reverse relationship “{reverse['label']}” exists on {rds['label']}; uses are defined "
                        f"from the owning dataset's side, so this direction is a separate relationship."
                        if reverse else "")
        self.add("relationship", f"New relationship: {title}", spans=spans, evidence=evidence, options=options,
                 detail=f"From {join_text}." + (f" Technical conditions: {'; '.join(conditions)}." if conditions else "")
                 + reverse_note)

    def missing_field_finding(self, ds: dict, column: str) -> None:
        draft = self.draft(ds)
        fid = slug(column)
        if any(f["id"] == fid for f in draft["fields"]):
            fid = f"{fid}_{next(self.ids)}"
        after = {**draft, "fields": draft["fields"] + [{"id": fid, "label": humanize(column), "source": column}]}
        self.add("field", f"Column {column} is not a field of {ds['label']}", severity="warning",
                 options=[{"label": f"Add field “{humanize(column)}”", "needs_confirmation_by": None,
                           "proposals": [{"kind": "dataset", "element_id": ds["id"], "base": draft, "after": after}]}])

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
                self.parameters.append({"literal": lit, "field": f"{ds['id']}.{f['id']}"})
            self.param_filters.append({"sql": c.sql(), "alias": alias, "column": col, "literals": literals,
                                       "field": f"{ds['id']}.{f['id']}"})
            is_ident = ident and all(re.fullmatch(ident, x) for x in literals)
            draft = self.draft(ds)
            pred = (f"t.{q(col)} = {_sql_literal(literals[0])}" if len(literals) == 1 else
                    f"t.{q(col)} IN ({', '.join(_sql_literal(x) for x in literals)})")
            options = [{"label": "Always apply as the dataset's population filter",
                        "needs_confirmation_by": "business_owner",
                        "proposals": [{"kind": "dataset", "element_id": ds["id"], "base": draft,
                                       "after": {**draft, "population": pred}}]}]
            self.add("filter", f"{ds['label']} › {f['label']} = {', '.join(literals)}", node=c,
                     detail="Analyze the query to model this filter within the count." if column_count else (
                             "Looks like an identifier, so it is treated as a question input (parameter). "
                             if is_ident else "Treated as a question input (parameter) by default. ")
                            + "Is it part of what the dataset means, or just this question's input?",
                     options=[] if is_ident or column_count else options)
            vocab = self.model.vocab(f.get("values"))
            if vocab:
                known = {lit for v in vocab["values"] for lit in v["literals"]}
                for lit in literals:
                    if lit in known:
                        label = next(v["label"] for v in vocab["values"] if lit in v["literals"])
                        self.add("values", f"{lit} → {label} in “{vocab['label']}”", node=c,
                                 targets=[refs.make("vocabulary", vocab["id"])])
                    else:
                        after = {**vocab, "values": vocab["values"] + [{"id": slug(lit), "label": lit, "literals": [lit]}]}
                        self.add("values", f"{lit} is not in value set “{vocab['label']}”", node=c, severity="warning",
                                 options=[{"label": f"Add {lit} to “{vocab['label']}” (business name to confirm)",
                                           "needs_confirmation_by": "business_owner",
                                           "proposals": [{"kind": "vocabulary", "element_id": vocab["id"],
                                                          "base": vocab, "after": after}]}])
            elif not is_ident and all(len(x) <= 6 for x in literals):
                self.value_set_option(ds, f, col, c)

    def value_set_option(self, ds: dict, f: dict, col: str, node) -> None:
        try:
            rows = run_source_query(f"SELECT {q(col)}, COUNT(*) FROM {q(ds['source']['table'])} "
                                    f"WHERE {q(col)} IS NOT NULL GROUP BY {q(col)} ORDER BY 2 DESC LIMIT 25")["rows"]
        except (QueryRejected, KeyError, TypeError):
            return
        vid = slug(f"{ds['id']}_{f['id']}")
        vocab = {"id": vid, "label": f"{ds['label']} {f['label'].lower()}",
                 "values": [{"id": slug(str(v)), "label": str(v), "literals": [str(v)]} for v, _ in rows]}
        draft = self.draft(ds)
        fields = [{**x, "values": vid} if x["id"] == f["id"] else x for x in draft["fields"]]
        self.add("values", f"{f['label']} looks like a code field without a value set", node=node,
                 evidence=[f"Distinct values: {', '.join(f'{v} ({n})' for v, n in rows[:10])}"],
                 options=[{"label": "Create a value set from the data (business names to confirm)",
                           "needs_confirmation_by": "business_owner",
                           "proposals": [{"kind": "vocabulary", "element_id": vid, "base": None, "after": vocab},
                                         {"kind": "dataset", "element_id": ds["id"], "base": draft,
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
        vid = slug(f"{ds['id']}_{f['id']}")
        vocab = {"id": vid, "label": f"{f['label']}",
                 "values": [{"id": slug(label), "label": label, "literals": lits} for label, lits in groups.items()]}
        draft = self.draft(ds)
        fields = [{**x, "values": vid} if x["id"] == f["id"] else x for x in draft["fields"]]
        existing = self.model.vocab(f.get("values"))
        self.add("values", f"CASE maps {f['label']} codes to business names", node=case, detail=mapping,
                 severity="conflict" if existing else "info",
                 conflict=f"Field already uses value set “{existing['label']}”; compare before replacing."
                 if existing else None,
                 options=[{"label": "Create value set and attach it to the field",
                           "needs_confirmation_by": "business_owner",
                           "proposals": [{"kind": "vocabulary", "element_id": vid, "base": None, "after": vocab},
                                         {"kind": "dataset", "element_id": ds["id"], "base": draft,
                                          "after": {**draft, "fields": fields}}]}])

    def calculated_case(self, case: exp.Case) -> None:
        owners = self.top_aliases(case)
        if len(owners) != 1:
            self.add("calculated", "Calculated expression spans several tables", node=case, severity="warning",
                     detail="Put this logic in a query-backed dataset or relationship (promote the query).")
            return
        alias = owners.pop()
        ds = self.ds_for(alias)
        if not ds or not ds["source"].get("table"):
            self.add("calculated", "Calculated expression found", node=case, severity="warning",
                     detail="Its table is not a published table-backed dataset.")
            return
        expr = case.copy()
        for c in expr.find_all(exp.Column):
            if c.table == alias:
                c.replace(exp.column(c.name, table="t"))
        new_sql = expr.sql(dialect="sqlite", pretty=True)
        evidence, conflict, severity = [], None, "info"
        tables = {t.name.lower() for t in case.find_all(exp.Table)}
        for f in ds["fields"]:
            calc = f.get("calculated")
            if not calc:
                continue
            try:
                ftables = {t.name.lower() for t in sqlglot.parse_one(f"SELECT {calc['sql']}", read="sqlite")
                           .find_all(exp.Table)}
            except sqlglot.errors.ParseError:
                continue
            if not tables or not (tables & ftables):
                continue
            try:
                rows = run_source_query(
                    f"SELECT published, proposed, COUNT(*) AS n FROM (SELECT ({calc['sql']}) AS published, "
                    f"({new_sql}) AS proposed FROM {q(ds['source']['table'])} AS t) AS compared "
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
        fid = f"calc_{next(self.ids)}"
        after = {**draft, "fields": draft["fields"] + [
            {"id": fid, "label": "Calculated value", "description": "Extracted from a reference query; rename.",
             "calculated": {"sql": new_sql}}]}
        self.add("calculated", f"Calculated expression on {ds['label']}", node=case, detail=new_sql,
                 evidence=evidence, severity=severity, conflict=conflict,
                 options=[{"label": "Add as a new calculated field", "needs_confirmation_by": "developer",
                           "proposals": [{"kind": "dataset", "element_id": ds["id"], "base": draft, "after": after}]}])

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
                    cols.append(f["id"])
        if cols and cols != ds["settings"]["default_columns"]:
            draft = self.draft(ds)
            self.add("columns", f"Selected {ds['label']} columns differ from the defaults",
                     detail=f"Query: {', '.join(cols)}. Defaults: {', '.join(ds['settings']['default_columns'])}.",
                     options=[{"label": "Use the query's columns as defaults", "needs_confirmation_by": "business_owner",
                               "proposals": [{"kind": "dataset", "element_id": ds["id"], "base": draft,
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
        if not ds or not (table := ds["source"].get("table")):
            return "Identify the table-backed dataset being counted to verify this row count.", []
        schema = self.schema.get(table.lower())
        if schema is None:
            return f"The source table for {ds['label']} is unavailable. Its row count could not be checked.", []
        detail = f"The catalog answers counts by counting {ds['label']} dataset rows with the requested filters and grouping."
        if select.args.get("joins"):
            detail += " This SQL counts joined rows. Check repeated and unmatched rows when verifying the result."
        where = f" WHERE {ds['population']}" if ds.get("population") else ""
        source = f"FROM {q(table)} AS t{where}"
        try:
            if column:
                name = next((c["name"] for c in schema["columns"] if c["name"].lower() == column.lower()), None)
                if not name:
                    return detail, [f"Could not find {column} in the discovered columns of {table}."]
                detail += f" COUNT({column}) excludes NULL. Count rows where {column} is present to match it."
                total, empty = run_source_query(f"SELECT COUNT(*), COUNT(*) - COUNT(t.{q(name)}) {source}")["rows"][0]
                return detail, [f"{empty} of {total} dataset rows have {name} empty (NULL) before query filters or joins."]
            total = run_source_query(f"SELECT COUNT(*) {source}")["rows"][0][0] if where else schema["row_count"]
            return detail, [f"COUNT(*) includes all {total} dataset rows before query filters or joins."]
        except QueryRejected:
            return detail, ["The source could not provide row-count evidence for this dataset."]

    # ------------------------------------------------------------ save / promote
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
        """The query as a reusable implementation: question-specific filters (parameters) are removed and
        their columns exposed as outputs, so the question's values become filters on the promoted dataset.
        `strip` limits which parameter fields are removed (None = all)."""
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
            if base and base["identity"]:
                fields = [self.model.field(base["id"], i) for i in base["identity"]]
                if all(f and f.get("source") for f in fields):
                    identity = [(f["id"], self._ensure_output(select, self.base_alias, f["source"])) for f in fields]
        first = select if select is not None else portable.find(exp.Select)
        outputs = [e.alias_or_name for e in first.expressions]
        if not outputs or any(not o or o == "*" for o in outputs) or \
                len({o.lower() for o in outputs}) != len(outputs):
            return None
        return {"sql": portable.sql(dialect="sqlite", pretty=True), "outputs": outputs, "stripped": stripped,
                "identity": identity}

    def _output_field(self, name: str, promoted: dict) -> dict:
        """A promoted dataset's field; outputs that carry a published field inherit its name and value set."""
        field = {"id": slug(name), "label": humanize(name), "source": name}
        for ref, out in promoted["stripped"].items():
            if out == name:
                src = self.model.field(*ref.split(".", 1))
                field = {**field, "id": src["id"], "label": src["label"], "values": src.get("values")}
        return field

    def save_option(self, select: exp.Select) -> None:
        dom = self.domain
        base = slug(self.question)[:40] if self.question else f"query_{refs.digest(self.sql)[:6]}"
        rq_id = f"rq_{base}"
        rq = {"id": rq_id, "domain": dom, "question": self.question, "dialect": self.dialect, "sql": self.sql,
              "parameters": self.parameters, "role": "evidence", "status": "reconciled"}
        options = [{"label": "Save as reference query (evidence)", "needs_confirmation_by": None,
                    "proposals": [{"kind": "reference_query", "element_id": rq_id, "base": None, "after": rq}]}]
        detail = ""
        try:
            promoted = self.build_promoted()
        except (sqlglot.errors.SqlglotError, QueryRejected):
            promoted = None
        if promoted:
            ds_id = slug(f"{base}_dataset")
            fields = [self._output_field(o, promoted) for o in promoted["outputs"]]
            ds = {"id": ds_id, "label": (self.question or "Promoted query")[:60], "domain": dom,
                  "source": {"connection": CONNECTION, "sql": promoted["sql"]}, "row_meaning": "", "identity": [],
                  "fields": fields, "settings": {"default_columns": [f["id"] for f in fields]}}
            removed = ", ".join(self.model.field(*r.split(".", 1))["label"] for r in promoted["stripped"])
            if removed:
                detail = (f" Promotion removes the question's own filters ({removed}) from the SQL and exposes "
                          f"them as columns, so the same logic answers the question for any value.")
            options.append({
                "label": "Promote to a query-backed dataset" + (" (question filters become columns)" if removed else ""),
                "needs_confirmation_by": "developer",
                "proposals": [{"kind": "dataset", "element_id": ds_id, "base": None, "after": ds},
                              {"kind": "reference_query", "element_id": rq_id, "base": None,
                               "after": {**rq, "role": "implementation", "implements": f"dataset:{ds_id}",
                                         "status": "promoted"}}]})
            owner = self.ds_for(self.base_alias)
            if owner and promoted["identity"]:
                rel_id = slug(base)[:40]
                by_out = {f["source"]: f["id"] for f in fields}
                match = [[fid, by_out[out]] for fid, out in promoted["identity"]]
                try:
                    keys = ", ".join(q(out) for _, out in promoted["identity"])
                    most = run_source_query(f"SELECT COALESCE(MAX(n), 0) FROM (SELECT COUNT(*) n FROM "
                                            f"({promoted['sql']}) AS detail GROUP BY {keys}) AS grouped")["rows"][0][0]
                except QueryRejected:
                    most = 2
                draft = self.draft(owner)
                rel = {"id": rel_id, "label": (self.question or f"{owner['label']} matching the promoted query")[:60],
                       "description": f"Implemented by reviewed SQL (reference query {rq_id}); the match conditions "
                                      f"live inside that query.",
                       "to": ds_id, "match": match, "uses": ["qualify", "expand"],
                       "cardinality": "one_to_many" if most > 1 else "one_to_one", "keep_unmatched": True}
                if not any(r["id"] == rel_id for r in draft["relationships"]):
                    options.append({
                        "label": f"Promote to a query-backed relationship on {owner['label']} "
                                 f"(up to {most} matching row(s) per record)",
                        "needs_confirmation_by": "reviewer",
                        "proposals": [
                            {"kind": "dataset", "element_id": ds_id, "base": None, "after": ds},
                            {"kind": "dataset", "element_id": owner["id"], "base": draft,
                             "after": {**draft, "relationships": draft["relationships"] + [rel]}},
                            {"kind": "reference_query", "element_id": rq_id, "base": None,
                             "after": {**rq, "role": "implementation", "status": "promoted",
                                       "implements": f"dataset:{owner['id']}/relationships/{rel_id}"}}]})
        params = ", ".join(f"{p['literal']} → {p['field']}" for p in self.parameters) or "none"
        self.add("save", "Save or promote this query", detail=f"Parameters detected: {params}.{detail}",
                 severity="warning" if self.composite else "info", options=options)


def _with_rel(ds: dict, rel_id: str, **changes) -> dict:
    return {**ds, "relationships": [{**r, **changes} if r["id"] == rel_id else r for r in ds["relationships"]]}


def extract(sql: str, model: Model, dialect: str = "sqlite", question: str = "",
            domain: str | None = None) -> dict:
    return Extractor(sql, dialect, model, question, domain).run()


def apply_option(cs_id: str | None, option: dict, evidence: list, user: str, *, as_assistant: bool = False) -> dict:
    """Stage every part of a finding together, including the first change set if needed."""
    confirmation = option.get("needs_confirmation_by") or ("developer" if as_assistant else None)
    created = []
    with catalog_transaction():
        cs_id = cs_id or store.create_change_set("Reference query extraction", user)["id"]
        for prop in option["proposals"]:
            proposal = store.add_proposal(cs_id, prop["kind"], prop["element_id"], after=prop["after"],
                base=prop.get("base"), use_base=True, channel="assistant" if as_assistant else "reference_query",
                author=f"assistant (for {user})" if as_assistant else user,
                evidence=evidence, needs_confirmation_by=confirmation)
            if proposal:
                created.append(proposal)
    return {"change_set_id": cs_id, "proposals": created}
