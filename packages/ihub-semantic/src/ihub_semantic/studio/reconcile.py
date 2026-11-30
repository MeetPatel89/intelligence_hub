"""Consolidate observations by binding and structure, then apply accountable human choices.

Each imported query becomes a verified query: the reviewed SQL (with :name placeholders for the inputs
reviewers approve) and, when lowering succeeds, the typed semantic query that reproduces it from catalog
objects. Decisions record the choices that make those objects trustworthy.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from .. import refs
from ..model import Model
from ..models import LAYERS, element_id, normalize
from .analysis import Analysis, fingerprint
from .modeling import Candidates, Site, lower, slug
from .provenance import receipt, schema_signature

MODE_STATUS = {"evidence_only": "evidence"}


def guided(body: dict, item: dict, old: dict | None) -> dict:
    """Fill a verified query's blank label, description and agent instructions from the import, then from
    the published query. A value someone already wrote is never replaced."""
    body = dict(body)
    for key in ("label", "description"):
        if not body.get(key):
            body[key] = item.get(key) or (old or {}).get(key) or ""
    ai = dict(body.get("ai_context") or {})
    if not ai.get("instructions"):
        instructions = item.get("ai_context") or ((old or {}).get("ai_context") or {}).get("instructions")
        if instructions:
            body["ai_context"] = {**((old or {}).get("ai_context") or {}), **ai, "instructions": instructions}
    return body


def query_mode(query: dict) -> str:
    """How a verified query is implemented, as Studio reports it."""
    if query["status"] in ("evidence", "retired"):
        return "evidence_only"
    return "fully_modeled" if query.get("semantic_query") else "verified_sql_backed"


def parameterize(sql: str, inputs: list[tuple[Site, str]]) -> str:
    """Replace each approved input literal with its :name placeholder."""
    edits = sorted(((start, end, name) for site, name in inputs for start, end in site.spans), reverse=True)
    for start, end, name in edits:
        sql = sql[:start] + ":" + name + sql[end:]
    return sql


def reconcile(session, items, published: Model):
    domain = session["domain"]
    c = Candidates(published.copy(), domain)
    prior = {d["id"]: d for d in session["decisions"]}
    decisions, findings = {}, {}
    queries, query_refs, diagnostics, query_sites, inputs = {}, {}, {}, {}, defaultdict(list)
    scopes = defaultdict(dict)  # (dataset, field) -> {site key: (site, qids)}
    inferred = []
    context = session["context"]

    def finding(ref, qid, inferred=False):
        doc = refs.body_of(c.model, ref)
        if not doc:
            return
        kind, _, section, _ = refs.parse(ref)
        f = findings.setdefault(ref, {
            "ref": ref, "label": doc.get("label") or doc.get("question") or element_id(doc),
            "type": refs.SUB_KINDS.get(section, kind),
            "layer": LAYERS.get(kind, "logical"), "queries": [],
            "evidence": {"directly_observed": not inferred, "schema_verified": kind != "concept",
                         "data_profiled": False, "semantically_inferred": inferred, "human_approved": False,
                         "behaviorally_verified": False, "conflicting_evidence": False}})
        if qid not in f["queries"]:
            f["queries"].append(qid)

    def decision(key, title, detail, options, affected, qids, *, role="business_owner"):
        affected, qids = sorted(set(affected)), sorted(set(qids))
        # A choice applies to its exact evidence, including question variants and object bodies.
        did = fingerprint([key, detail, options, [(r, refs.body_of(c.model, r)) for r in affected],
                           [(q, [queries[q]["question"], *queries[q]["questions"]]) for q in qids]])[:24]
        d = {"id": did, "title": title, "detail": detail, "options": options, "affected": affected,
             "queries": qids, "role": role, "status": "open", "choice": None, "note": "", "actor": None}
        if did in prior:
            d.update({k: prior[did].get(k) for k in ("choice", "note", "status", "actor", "dimensions")})
        decisions[did] = d
        return d

    def evidence_only(qids):
        for qid in qids:
            queries[qid].update(status="evidence", semantic_query=None, dimensions=[])
            inputs.pop(qid, None)

    if not published.get("domain", domain):
        c.put("domain", {"name": domain, "label": context["domain_label"] or domain})

    taken = set(published.elements["verified_query"])
    approved_queries: set[str] = set()
    for item in items:
        artifact, sql, questions = item["artifact"], item["sql"], item["questions"]
        old = next((q for q in published.all("verified_query") if q["domain"] == domain and
                    q["artifact"] == artifact and q["dialect"] == item["dialect"] and
                    q["connection"] == item["connection"]), None)
        if old:
            qid = old["name"]
        else:
            qid = slug(questions[0])
            if qid in taken:
                qid = f"{qid}_{artifact[:6]}"
        taken.add(qid)
        c.used = set()
        analysis = Analysis.model_validate(item["analysis"])
        retired = old is not None and old["status"] == "retired"
        if retired:
            mode, semantic, sites = "evidence_only", None, []
            issues = [*analysis.errors, *analysis.restrictions, "This query is retired in the published catalog."]
            c.used = {r for r in _dependencies(c.model, old) if r.startswith(("dataset:", "concept:")) and refs.body_of(c.model, r)}
        else:
            mode, semantic, sites, issues = lower(c, analysis, sql, questions[0], item["metadata"])
        query_sites[qid] = sites
        body = {"name": qid, "domain": domain, "label": "", "connection": item["connection"],
                "question": old["question"] if old else questions[0],
                "questions": [], "dialect": item["dialect"], "sql": sql, "status": MODE_STATUS.get(mode, "draft"),
                "semantic_query": semantic, "scope": context["scope"] or "Original reporting question",
                "owner": session["owner"], "tags": context["tags"], "artifact": artifact,
                "source_assets": sorted(t["name"] for t in item["metadata"])}
        variants = ([old["question"], *old["questions"]] if old else []) + questions
        body["questions"] = [q for q in dict.fromkeys(variants) if q != body["question"]]
        release = receipt(published, old) if old else None
        approved = bool(release and release["schema_hash"] == schema_signature(item["metadata"])
                        and (not retired or old["status"] in ("evidence", "retired")))
        if approved:
            # Preserve approved scope, bindings, parameters and labels on subsequent imports.
            approved_queries.add(qid)
            body = {**deepcopy(old), "questions": body["questions"]}
            c.used = {r for r in _dependencies(c.model, old) if refs.body_of(c.model, r)}
        elif retired:
            body.update(status="retired")
        queries[qid] = normalize("verified_query", guided(body, item, old))
        diagnostics[qid] = issues
        query_refs[qid] = set(c.used)
        for ref in c.used:
            finding(ref, qid)
        for site in sites:
            scopes[site.dataset, site.field].setdefault(fingerprint(site.key), (site, set()))[1].add(qid)
        already = approved and old == queries[qid]
        if not already and not retired:
            if not approved:
                for site in sites:
                    if not site.can_be_input:
                        continue
                    label = c.model.field(site.dataset, site.field)["label"]
                    d = decision(("input", qid, site.key), f"How should {label} be supplied?",
                                 f"The original question uses {site.text()!r} for {label}. A runtime input lets "
                                 "the caller supply a value while preserving every other condition. Keep security "
                                 "and tenant restrictions fixed.",
                                 {"fixed": "Keep the observed reporting restriction", "input": "Require a caller input",
                                  "evidence": "Retain this query as evidence"}, [site.ref], [qid])
                    if d["choice"] == "input":
                        inputs[qid].append(site)
                    elif d["choice"] == "evidence":
                        evidence_only([qid])
            if mode != "evidence_only":
                d = decision(("applicability", qid), "Confirm the scope of “" + questions[0] + "”",
                             "A verified query answers its approved questions with its reviewed inputs. "
                             "Confirm that the imported SQL implements this reporting scope.",
                             {"confirm": "Confirm this reporting scope", "correct": "Describe a narrower scope",
                              "evidence": "Keep for evidence only"}, [], [qid])
                if d["choice"] == "evidence":
                    evidence_only([qid])
                elif d["choice"] == "correct":
                    queries[qid]["scope"] = d["note"]
            inferred.extend((qid, o) for o in item["inference"]["observations"])

        if item.get("expected") and queries[qid]["status"] != "evidence":
            test = item["expected"]
            d = decision(("expected", qid, fingerprint(test)), "Confirm the business expectation",
                         f"The supplied reference contains {len(test['rows'])} rows and columns {', '.join(test['columns'])}. "
                         "Confirm these expected values for the submitted query and reporting scope.",
                         {"confirm": "Test against these expected results", "evidence": "Retain as evidence until corrected"},
                         [], [qid])
            if d["choice"] == "evidence":
                evidence_only([qid])

    # Filter values on a field with a value mapping: the mapping explains the codes, unless meanings conflict.
    for (ds, fid), observed in scopes.items():
        linked = (c.model.field(ds, fid) or {}).get("value_mapping")
        mapping = c.model.value_mapping(linked)
        if mapping:
            codes = {str(v["value"]) for v in mapping["values"]}
            for site, qids in observed.values():
                if {t for t, _ in site.members} <= codes:
                    for qid in qids:
                        query_refs[qid].add("value_mapping:" + linked)
                        finding("value_mapping:" + linked, qid)
        all_sites = {fingerprint(s.key): s for s, _ in observed.values()}
        choices = {tuple(s.members) for s in all_sites.values()}
        conflict = len(choices) > 1
        qids = {q for _, qs in observed.values() for q in qs}
        if (not conflict and not any(s.operator == "in" for s in all_sites.values())) or qids <= approved_queries:
            continue
        label = c.model.field(ds, fid)["label"]
        detail = "Observed source values: " + " / ".join(", ".join(t for t, _ in members) for members in sorted(choices))
        d = decision(("scope", ds, fid), f"Resolve differing {label} definitions" if conflict else f"Review the scope of {label}",
                     detail + ". Decide which reporting context this evidence supports.",
                     {"scoped": "Preserve each observed reporting definition", "correct": "Record a specific reporting scope",
                      "evidence": "Hold affected queries as evidence"}, [f"dataset:{ds}/fields/{fid}"], qids)
        if d["choice"] == "evidence":
            evidence_only(qids)
        elif d["choice"] == "correct":
            for qid in qids:
                queries[qid]["scope"] = d["note"]
        if conflict:
            for qid in qids:
                for ref in query_refs[qid]:
                    if ref.startswith("metric:") and ref in findings:
                        findings[ref]["evidence"]["conflicting_evidence"] = True

    for ref, f in list(findings.items()):
        kind, eid, _, _ = refs.parse(ref)
        body = refs.body_of(c.model, ref)
        if kind == "metric" and body.get("dataset") and (c.model.dataset(body["dataset"]) or {}).get("distinct") \
                and not refs.body_of(published, ref):
            rows = c.model.dataset(body["dataset"])
            names = [fld["label"] for fld in rows["fields"]]
            d = decision(("grain", ref), "What constitutes one counted record?",
                         "The count uses distinct combinations of " + ", ".join(names) +
                         ". Source codes and null components participate in deduplication. "
                         "Changing this grain can change the answer.",
                         {"metric": "Keep this grain specific to the metric", "reusable": "Approve as a reusable reporting grain",
                          "incorrect": "The legacy query needs correction"}, [ref], f["queries"])
            d["dimension_options"] = {fld["name"]: fld["label"] for fld in rows["fields"]}
            for qid in f["queries"]:
                if d["choice"] in ("metric", "reusable"):
                    queries[qid]["dimensions"] = sorted(set(d.get("dimensions") or []))
                if d["choice"] == "incorrect":
                    evidence_only([qid])
        if kind == "relationship" and len(body["from_columns"]) > 1 and not refs.body_of(published, ref):
            d = decision(("multiplicity", ref), "How should multiple lookup matches be handled?",
                         "The lookup requires every matching condition. Each qualifying reference record can add "
                         "a result row. Its key uniqueness has not been established.",
                         {"preserve": "Preserve the observed row multiplicity", "evidence": "Hold these queries as evidence"},
                         [ref], f["queries"])
            if d["choice"] == "evidence":
                evidence_only(f["queries"])

    question_uses = defaultdict(set)
    for q in [*published.all("verified_query"), *queries.values()]:
        if q["domain"] == domain and q["status"] not in ("evidence", "retired"):
            for wording in [q["question"], *q["questions"]]:
                question_uses[" ".join(wording.casefold().rstrip("?").split())].add(q["name"])
    for wording, variants in question_uses.items():
        incoming = set(queries) & variants
        if len(variants) > 1 and incoming:
            d = decision(("competing_recipes", wording, sorted(variants)), "Several recipes answer the same question",
                         f"“{wording}” has {len(variants)} implementations. No answer can select between them by popularity.",
                         {"clarify": "Require clarification for the competing recipes",
                          "evidence": "Keep imported variants for evidence only"}, [], incoming)
            if d["choice"] == "evidence":
                evidence_only(incoming)

    grouped = defaultdict(list)
    for qid, obs in inferred:
        bindings = sorted(ref for ref in query_refs[qid] if ref.startswith("dataset:") and "/" not in ref and
                          c.model.dataset(ref[8:])["source"].split(".")[-1].casefold() in {a.casefold() for a in obs["assets"]})
        target = obs.get("target") or ""
        if (obs["candidate"] in ("concept", "property") and "/fields/" in target and target in query_refs[qid]
                and target.split("/")[0] in bindings):
            bindings = [target]
        if bindings:
            grouped[fingerprint([obs["candidate"], obs.get("target"), obs["label"].casefold(), obs["meaning"], bindings])].append((qid, obs, bindings))
    # Equivalent source bindings do not prove that two descriptions mean the same
    # thing. Put competing interpretations beside each other before either is staged.
    names = defaultdict(list)
    for key, group in grouped.items():
        obs = group[0][1]
        if obs["candidate"] in ("concept", "property"):
            names[obs["candidate"], obs["label"].casefold()].append(key)

    def concept(label, description, bindings, category="concept"):
        existing = next((d for d in c.model.all("concept") if d["domain"] == domain and d["label"] == label
                         and d["description"] == description and d["bindings"] == bindings), None)
        if existing:
            return c.use("concept:" + existing["name"])
        return c.put("concept", {"name": c.unique("concept", slug(label)), "domain": domain, "label": label,
                                 "description": description, "category": category, "bindings": bindings})

    adjudicated = set()
    for (_, name), keys in names.items():
        if len(keys) < 2:
            continue
        alternatives = [entry for key in keys for entry in grouped[key]]
        qids = {qid for qid, _, _ in alternatives}
        bindings = sorted({ref for _, _, links in alternatives for ref in links})
        meanings = list(dict.fromkeys(obs["meaning"] for _, obs, _ in alternatives))
        d = decision(("interpretations", sorted(keys)), f"Do these uses of {name} share one meaning?",
                     "The imported questions support these interpretations: " + " / ".join(meanings),
                     {"correct": "Provide one shared business definition", "separate": "Review the interpretations separately",
                      "reject": "Discard these interpretations"}, bindings, qids)
        if d["choice"] == "separate":
            continue
        adjudicated.update(keys)
        if d["choice"] == "correct":
            _, first, _ = alternatives[0]
            ref = concept(first["label"], d["note"], bindings, first["candidate"])
            for qid in qids:
                query_refs[qid].add(ref)
                finding(ref, qid, inferred=True)
    for key, group in grouped.items():
        if key in adjudicated:
            continue
        qids = [q for q, _, _ in group]
        _, obs, bindings = group[0]
        if obs["candidate"] == "synonym":
            d = decision(("synonym", key), "Add an alternate business question?", obs["label"] + " — " + obs["meaning"],
                         {"confirm": "Approve this exact formulation", "reject": "Keep the original questions"}, [], qids)
            if d["choice"] == "confirm":
                for qid in qids:
                    if obs["label"] not in [queries[qid]["question"], *queries[qid]["questions"]]:
                        queries[qid]["questions"].append(obs["label"])
            continue
        if obs["candidate"] not in ("concept", "property"):
            ref = obs.get("target")
            if not ref or ref not in findings:
                continue
            doc = refs.body_of(c.model, ref)
            existing = refs.body_of(published, ref) is not None
            d = decision(("logical_meaning", key), obs["label"], obs["meaning"] + " " + obs["uncertainty"],
                         {"confirm": "Add a scoped business interpretation" if existing else "Use this label and meaning", "correct": "Supply the business meaning",
                          "reject": "Keep the existing wording"}, [ref], qids)
            if d["choice"] in ("confirm", "correct"):
                meaning = d["note"] if d["choice"] == "correct" else obs["meaning"]
                if existing:
                    adopted = concept(obs["label"], meaning, [ref])
                    for qid in qids:
                        query_refs[qid].add(adopted)
                        finding(adopted, qid, inferred=True)
                else:
                    doc.update(label=obs["label"], description=meaning)
                    findings[ref].update(label=doc["label"])
                    findings[ref]["evidence"]["semantically_inferred"] = True
            continue
        similar = [doc for doc in published.all("concept") if doc["domain"] == domain and
                   ("concept:" + doc["name"] in obs.get("similar", []) or doc["label"].casefold() == obs["label"].casefold() or set(doc["bindings"]) & set(bindings))][:5]
        options = {"confirm": "Accept the proposed meaning", "correct": "Supply the business definition",
                   "reject": "Discard this interpretation",
                   **{"reuse:" + doc["name"]: "Reuse " + doc["label"] for doc in similar}}
        d = decision(("meaning", key), obs["label"], obs["meaning"] + " " + obs["uncertainty"], options, bindings, qids)
        if d["choice"] in ("confirm", "correct"):
            ref = concept(obs["label"], d["note"] if d["choice"] == "correct" else obs["meaning"], bindings, obs["candidate"])
        elif (d["choice"] or "").startswith("reuse:"):
            ref = "concept:" + d["choice"][6:]
        else:
            continue
        for qid in qids:
            query_refs[qid].add(ref)
            finding(ref, qid, inferred=True)

    # An evidence-only query cannot introduce an authoritative definition.
    for qid, q in queries.items():
        if q["status"] in ("evidence", "retired"):
            query_refs[qid] = {ref for ref in query_refs[qid] if ref.startswith(("dataset:", "concept:"))}
    reachable = set().union(*query_refs.values()) if query_refs else set()
    for ref in list(findings):
        if ref not in reachable:
            if not refs.body_of(published, ref):
                kind, eid, section, _ = refs.parse(ref)
                if not section:
                    c.model.put(kind, eid, None)
            del findings[ref]
    for qid, q in queries.items():
        approved_inputs = inputs.get(qid, [])
        if approved_inputs and q["status"] not in ("evidence", "retired"):
            named = []
            for site in approved_inputs:
                name = site.field if site.field not in [n for _, n in named] else f"{site.field}_{len(named) + 1}"
                named.append((site, name))
            q["sql"] = parameterize(q["sql"], named)
            datatype = {True: "String", False: "Integer"}
            q["parameters"] = [{"name": name, "datatype": datatype[site.members[0][1]], "default": site.values()[0],
                                "field": f"{site.dataset}.{site.field}"} for site, name in named]
        q = normalize("verified_query", q)
        queries[qid] = q
        c.model.put("verified_query", qid, q)
        ref = "verified_query:" + qid
        finding(ref, qid)
        findings[ref]["limitations"] = diagnostics[qid]
        findings[ref]["evidence"]["schema_verified"] = not next(i for i in items if i["artifact"] == q["artifact"])["analysis"]["errors"]
    if not published.get("domain", domain):
        for qid in queries:
            finding("domain:" + domain, qid)
    for ref, f in findings.items():
        before, after = refs.body_of(published, ref), refs.body_of(c.model, ref)
        f["action"] = "create" if before is None else "reuse" if before == after else "update"
    for item in items:
        qid = next(q for q, body in queries.items() if body["artifact"] == item["artifact"])
        for asset in item["metadata"]:
            ref = "technical:" + asset["name"]
            f = findings.setdefault(ref, {"ref": ref, "label": asset["name"], "type": asset.get("asset_type", "table"),
                "layer": "technical", "queries": [], "action": "reuse", "evidence": {"directly_observed": True,
                "schema_verified": True, "data_profiled": False, "semantically_inferred": False,
                "human_approved": False, "behaviorally_verified": False, "conflicting_evidence": False}})
            f["queries"].append(qid)
    return c.model, sorted(findings.values(), key=lambda f: (f["type"], f["label"])), list(decisions.values())


def _dependencies(model: Model, query: dict) -> list[str]:
    from ..deps import dependencies
    return [d for d in dependencies(model, "verified_query", query) if not d.startswith("domain:")]
