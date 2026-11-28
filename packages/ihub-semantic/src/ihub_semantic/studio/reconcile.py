"""Consolidate observations by binding and structure, then apply accountable human choices."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from .. import config, refs
from ..model import Model
from ..models import normalize
from .analysis import Analysis, fingerprint
from .contracts import Detail
from .modeling import Candidates, lower, recipe_inputs
from .provenance import receipt, schema_signature


def query_key(domain: str, artifact: str) -> str:
    return "query_" + fingerprint([domain, artifact])[:24]


def reconcile(session, items, published: Model):
    domain = session["domain"]
    c = Candidates(published.copy(), domain)
    prior = {d["id"]: d for d in session["decisions"]}
    decisions, findings = {}, {}
    queries, query_refs, diagnostics = {}, {}, {}
    scopes = defaultdict(set)
    mappings = {}
    inferred = []
    context = session["context"]

    def finding(ref, qid, inferred=False):
        doc = refs.body_of(c.model, ref)
        if not doc:
            return
        kind, _, section, _ = refs.parse(ref)
        f = findings.setdefault(ref, {
            "ref": ref, "label": doc.get("label") or doc.get("question") or doc["id"],
            "type": doc.get("contract", {}).get("kind") or ("relationship" if section else kind),
            "layer": "business" if kind == "concept" else "logical", "queries": [],
            "evidence": {"directly_observed": not inferred, "schema_verified": kind != "concept",
                         "data_profiled": False, "semantically_inferred": inferred, "human_approved": False,
                         "behaviorally_verified": False, "conflicting_evidence": False}})
        if qid not in f["queries"]:
            f["queries"].append(qid)

    def decision(key, title, detail, options, affected, qids, *, role="business_owner"):
        affected, qids = sorted(set(affected)), sorted(set(qids))
        # A choice applies to its exact evidence, including question variants and contract bodies.
        did = fingerprint([key, detail, options, [(r, refs.body_of(c.model, r)) for r in affected],
                           [(q, queries[q]["definition"]["questions"]) for q in qids]])[:24]
        d = {"id": did, "title": title, "detail": detail, "options": options, "affected": affected,
             "queries": qids, "role": role, "status": "open", "choice": None, "note": "", "actor": None}
        if did in prior:
            d.update({k: prior[did].get(k) for k in ("choice", "note", "status", "actor")})
        decisions[did] = d
        return d

    def evidence_only(qids):
        for qid in qids:
            queries[qid]["definition"].update(mode="evidence_only", implementation=None, inputs={})

    if not published.get("domain", domain):
        c.put("domain", {"id": domain, "label": context["domain_label"] or domain})

    for item in items:
        artifact, sql, questions = item["artifact"], item["sql"], item["questions"]
        candidates = [q for q in published.all("reference_query") if q["domain"] == domain and
                      q["dialect"] == item["dialect"] and q["sql"] == sql and
                      (q.get("definition") or {}).get("connection", config.CONNECTION) == item["connection"]]
        old = next((q for q in candidates if (q.get("definition") or {}).get("artifact") == artifact), None)
        if old is None and len(candidates) == 1:
            old = candidates[0]
        qid = old["id"] if old else query_key(domain, artifact)
        c.used = set()
        analysis = Analysis.model_validate(item["analysis"])
        mode, impl, issues = lower(c, analysis, sql, questions[0], item["metadata"])
        sites = recipe_inputs(c, sql, item["dialect"], analysis) if mode == "verified_sql_backed" else {}
        definition = {"artifact": artifact, "parameter_sites": sites, "scope": context["scope"] or "Original reporting question",
                      "owner": session["owner"], "tags": context["tags"], "connection": item["connection"],
                      "questions": list(dict.fromkeys(([old["question"]] if old and old["question"] else []) + questions)),
                      "dependencies": sorted(c.used), "mode": mode,
                      "implementation": impl.model_dump() if impl else None}
        release = receipt(published, old) if old and old.get("definition") else None
        approved = bool(release and release["schema_hash"] == schema_signature(item["metadata"]))
        if approved:
            # Preserve approved scope, bindings, parameters and labels on subsequent imports.
            definition = deepcopy(old["definition"])
            definition["questions"] = list(dict.fromkeys(definition["questions"] + questions))
            c.used = set(definition["dependencies"])
        q = {**(old or {}), "id": qid, "domain": domain, "question": old["question"] if old else questions[0],
             "sql": sql, "dialect": item["dialect"], "definition": definition}
        queries[qid] = normalize("reference_query", q)
        diagnostics[qid] = issues
        query_refs[qid] = set(c.used)
        for ref in c.used:
            finding(ref, qid)
            doc = refs.body_of(c.model, ref)
            spec = (doc or {}).get("contract", {})
            if spec.get("kind") == "value_set":
                field = spec["field"]
                scopes[field["dataset"], field["field"]].add(ref)
            elif spec.get("kind") == "relationship":
                for eq in spec["conditions"]:
                    for side in eq.values():
                        if side.get("vocabulary"):
                            mappings[side["dataset"], side["field"]] = side["vocabulary"]
        already = approved and old.get("definition") == queries[qid]["definition"]
        if not already:
            if (isinstance(impl, Detail) or sites) and not approved:
                for ref in (impl.where if isinstance(impl, Detail) else sites):
                    spec = refs.body_of(c.model, ref)["contract"]
                    val = spec["members"][0]
                    if spec["operator"] != "equals" or not (val["string"] or val["text"].isdigit()):
                        continue
                    field = spec["field"]
                    label = c.model.field(field["dataset"], field["field"])["label"]
                    d = decision(("input", qid, ref), f"How should {label} be supplied?",
                                 f"The original question uses {val['text']!r} for {label}. A runtime input lets "
                                 "the caller supply a value while preserving every other condition. Keep security and tenant restrictions fixed.",
                                 {"fixed": "Keep the observed reporting restriction", "input": "Require a caller input",
                                  "evidence": "Retain this query as evidence"}, [ref], [qid])
                    if d["choice"] == "input":
                        queries[qid]["definition"]["inputs"][ref] = field["dataset"] + "." + field["field"]
                    elif d["choice"] == "evidence":
                        evidence_only([qid])
            if mode != "evidence_only":
                d = decision(("applicability", qid), "Confirm the scope of “" + questions[0] + "”",
                             "A published recipe may answer the approved questions using its reviewed inputs. "
                             "Confirm that the imported SQL implements this reporting scope.",
                             {"confirm": "Confirm this reporting scope", "correct": "Describe a narrower scope",
                              "evidence": "Keep for evidence only"}, [], [qid])
                if d["choice"] == "evidence":
                    evidence_only([qid])
                elif d["choice"] == "correct":
                    queries[qid]["definition"]["scope"] = d["note"]
            inferred.extend((qid, o) for o in item["inference"]["observations"])

        if item.get("expected") and queries[qid]["definition"]["mode"] != "evidence_only":
            test = item["expected"]
            d = decision(("expected", qid, fingerprint(test)), "Confirm the business expectation",
                         f"The supplied reference contains {len(test['rows'])} rows and columns {', '.join(test['columns'])}. "
                         "Confirm these expected values for the submitted query and reporting scope.",
                         {"confirm": "Test against these expected results", "evidence": "Retain as evidence until corrected"},
                         [], [qid])
            if d["choice"] == "evidence":
                evidence_only([qid])

    # Reuse the explicit CASE mapping as supporting evidence for related literal comparisons.
    # Eligibility still compares the original source literal.
    for field, rules in scopes.items():
        if field not in mappings:
            continue
        vid = mappings[field]
        codes = {x for v in c.model.vocab(vid)["values"] for x in v["literals"]}
        ref = "vocabulary:" + vid
        for rule in rules:
            if all(v["text"] in codes for v in refs.body_of(c.model, rule)["contract"]["members"]):
                for qid in findings[rule]["queries"]:
                    query_refs[qid].add(ref)
                    finding(ref, qid)

    for ref, f in list(findings.items()):
        spec = (refs.body_of(c.model, ref) or {}).get("contract", {})
        if spec.get("kind") == "count_distinct_tuples" and not refs.body_of(published, ref):
            names = [c.model.field(v["dataset"], v["field"])["label"] for v in spec["fields"]]
            d = decision(("grain", ref), "What constitutes one counted record?",
                         "The count uses distinct combinations of " + ", ".join(names) +
                         ". Source codes and null components participate in deduplication. "
                         "Changing this grain can change the answer.",
                         {"metric": "Keep this grain specific to the metric", "reusable": "Approve as a reusable reporting grain",
                          "incorrect": "The legacy query needs correction"}, [ref], f["queries"])
            if d["choice"] == "reusable":
                spec["grain_scope"] = "reusable"
            if d["choice"] == "incorrect":
                evidence_only(f["queries"])
        if spec.get("kind") == "relationship" and len(spec["conditions"]) > 1 and not refs.body_of(published, ref):
            d = decision(("multiplicity", ref), "How should multiple lookup matches be handled?",
                         "The lookup requires every matching condition. Each qualifying reference record can add "
                         "a result row. Its key uniqueness has not been established.",
                         {"preserve": "Preserve the observed row multiplicity", "evidence": "Hold these queries as evidence"},
                         [ref], f["queries"])
            if d["choice"] == "evidence":
                evidence_only(f["queries"])

    for (ds, fid), rules in scopes.items():
        existing = {f"rule:{r['id']}" for r in published.all("rule") if r["domain"] == domain and
                    r["contract"].get("kind") == "value_set" and r["contract"]["field"] == {"dataset": ds, "field": fid}}
        all_rules = rules | existing
        if rules <= existing:
            continue
        choices = {tuple((v["text"], v["string"]) for v in refs.body_of(c.model, r)["contract"]["members"]) for r in all_rules}
        conflict = len(choices) > 1
        if not conflict and not any(refs.body_of(c.model, r)["contract"]["operator"] == "in" for r in rules):
            continue
        qids = {q for r in rules for q in findings[r]["queries"]}
        label = c.model.field(ds, fid)["label"]
        detail = "Observed source values: " + " / ".join(", ".join(v for v, _ in s) for s in sorted(choices))
        d = decision(("scope", ds, fid), f"Resolve differing {label} definitions" if conflict else f"Review the scope of {label}",
                     detail + ". Decide which reporting context this evidence supports.",
                     {"scoped": "Preserve each observed reporting definition", "correct": "Record a specific reporting scope",
                      "evidence": "Hold affected queries as evidence"}, all_rules, qids)
        for r in rules:
            findings[r]["evidence"]["conflicting_evidence"] = conflict
        if d["choice"] == "evidence":
            evidence_only(qids)
        elif d["choice"] == "correct":
            for qid in qids:
                queries[qid]["definition"]["scope"] = d["note"]

    grouped = defaultdict(list)
    for qid, obs in inferred:
        bindings = sorted(ref for ref in query_refs[qid] if ref.startswith("dataset:") and "/" not in ref and
                          c.model.dataset(ref[8:])["source"]["table"].casefold() in {a.casefold() for a in obs["assets"]})
        if bindings:
            grouped[fingerprint([obs["label"].casefold(), obs["meaning"], bindings])].append((qid, obs, bindings))
    for key, group in grouped.items():
        qids = [q for q, _, _ in group]
        _, obs, bindings = group[0]
        similar = [doc for doc in published.all("concept") if doc["domain"] == domain and
                   (doc["label"].casefold() == obs["label"].casefold() or set(doc["bindings"]) & set(bindings))][:5]
        options = {"confirm": "Accept the proposed meaning", "correct": "Supply the business definition",
                   "reject": "Discard this interpretation",
                   **{"reuse:" + doc["id"]: "Reuse " + doc["label"] for doc in similar}}
        d = decision(("meaning", key), obs["label"], obs["meaning"] + " " + obs["uncertainty"], options, bindings, qids)
        if d["choice"] in ("confirm", "correct"):
            ref = c.put("concept", {"id": "concept_" + fingerprint([domain, key])[:20], "domain": domain,
                        "label": obs["label"], "description": d["note"] if d["choice"] == "correct" else obs["meaning"],
                        "bindings": bindings})
        elif (d["choice"] or "").startswith("reuse:"):
            ref = "concept:" + d["choice"][6:]
        else:
            continue
        for qid in qids:
            query_refs[qid].add(ref)
            finding(ref, qid, inferred=True)

    # A rejected interpretation cannot introduce an authoritative rule through an evidence-only query.
    for qid, q in queries.items():
        if q["definition"]["mode"] == "evidence_only":
            query_refs[qid] = {ref for ref in query_refs[qid] if ref.startswith(("dataset:", "concept:"))}
    reachable = set().union(*query_refs.values())
    for ref in list(findings):
        if ref not in reachable:
            if not refs.body_of(published, ref):
                kind, eid, section, _ = refs.parse(ref)
                if not section:
                    c.model.put(kind, eid, None)
            del findings[ref]
    for qid, q in queries.items():
        q["definition"]["dependencies"] = sorted(query_refs[qid])
        c.model.put("reference_query", qid, q)
        ref = "reference_query:" + qid
        finding(ref, qid)
        findings[ref]["limitations"] = diagnostics[qid]
        findings[ref]["evidence"]["schema_verified"] = not next(i for i in items if i["artifact"] == q["definition"]["artifact"])["analysis"]["errors"]
    if not published.get("domain", domain):
        for qid in queries:
            finding("domain:" + domain, qid)
    for ref, f in findings.items():
        before, after = refs.body_of(published, ref), refs.body_of(c.model, ref)
        f["action"] = "create" if before is None else "reuse" if before == after else "update"
    return c.model, sorted(findings.values(), key=lambda f: (f["type"], f["label"])), list(decisions.values())
