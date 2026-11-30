"""Consolidate observations by binding and structure, then apply accountable human choices."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from .. import config, refs
from ..model import Model
from ..models import element_id, normalize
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
    mappings = defaultdict(set)
    inferred = []
    context = session["context"]

    def finding(ref, qid, inferred=False):
        doc = refs.body_of(c.model, ref)
        if not doc:
            return
        kind, _, section, _ = refs.parse(ref)
        f = findings.setdefault(ref, {
            "ref": ref, "label": doc.get("label") or doc.get("question") or element_id(doc),
            "type": doc.get("contract", {}).get("kind") or refs.SUB_KINDS.get(section, kind),
            "layer": "business" if kind in ("concept", "domain") else "logical", "queries": [],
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
            d.update({k: prior[did].get(k) for k in ("choice", "note", "status", "actor", "dimensions")})
        decisions[did] = d
        return d

    def evidence_only(qids):
        for qid in qids:
            queries[qid]["definition"].update(mode="evidence_only", implementation=None, inputs={})

    if not published.get("domain", domain):
        c.put("domain", {"name": domain, "label": context["domain_label"] or domain})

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
        retired = old is not None and old.get("status") == "retired"
        if retired:
            mode, impl = "evidence_only", None
            issues = [*analysis.errors, *analysis.restrictions, "This query is retired in the published catalog."]
            prior_refs = (old.get("definition") or {}).get("dependencies", [])
            c.used = {r for r in prior_refs if r.startswith(("dataset:", "concept:")) and refs.body_of(c.model, r)}
        else:
            mode, impl, issues = lower(c, analysis, sql, questions[0], item["metadata"])
        sites = recipe_inputs(c, sql, item["dialect"], analysis) if mode == "verified_sql_backed" else {}
        definition = {"artifact": artifact, "parameter_sites": sites, "source_assets": sorted(t["name"] for t in item["metadata"]), "scope": context["scope"] or "Original reporting question",
                      "owner": session["owner"], "tags": context["tags"], "connection": item["connection"],
                      "questions": list(dict.fromkeys(([old["question"]] if old and old["question"] else []) + questions)),
                      "dependencies": sorted(c.used), "mode": mode,
                      "implementation": impl.model_dump() if impl else None}
        release = receipt(published, old) if old and old.get("definition") else None
        approved = bool(release and release["schema_hash"] == schema_signature(item["metadata"])
                        and (not retired or old["definition"]["mode"] == "evidence_only"))
        if approved:
            # Preserve approved scope, bindings, parameters and labels on subsequent imports.
            definition = deepcopy(old["definition"])
            definition["questions"] = list(dict.fromkeys(definition["questions"] + questions))
            c.used = set(definition["dependencies"])
        elif retired and old.get("definition"):
            definition = {**deepcopy(old["definition"]), "mode": mode, "implementation": None, "inputs": {},
                          "parameter_sites": {}, "dependencies": sorted(c.used),
                          "questions": list(dict.fromkeys(old["definition"]["questions"] + questions))}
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
                            mappings[side["dataset"], side["field"]].add(side["vocabulary"])
        if isinstance(impl, Detail):
            for proj in impl.projection:
                if proj.column and proj.column.vocabulary:
                    mappings[proj.column.dataset, proj.column.field].add(proj.column.vocabulary)
        already = approved and old.get("definition") == queries[qid]["definition"]
        if not already and not retired:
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
    for field, vocab_ids in mappings.items():
        linked = c.model.field(*field).get("value_mapping")
        if linked and c.model.value_mapping(linked):
            vocab_ids.add(linked)
        labels = defaultdict(set)
        for vid in vocab_ids:
            for value in c.model.value_mapping(vid)["values"]:
                labels[str(value["value"])].add(value["label"])
        disagreements = {code: names for code, names in labels.items() if len(names) > 1}
        if disagreements:
            affected = ["value_mapping:" + vid for vid in sorted(vocab_ids)]
            qids = {q for ref in affected if ref in findings for q in findings[ref]["queries"]}
            if qids:
                detail = "Observed meanings differ for " + ", ".join(f"{code} ({', '.join(sorted(names))})" for code, names in sorted(disagreements.items()))
                d = decision(("mapping_conflict", field), "Resolve conflicting code meanings", detail,
                             {"scoped": "Keep the observed mappings scoped to their queries",
                              "evidence": "Hold the affected recipes as evidence"}, affected, qids)
                if d["choice"] == "evidence":
                    evidence_only(qids)
                for ref in affected:
                    if ref in findings:
                        findings[ref]["evidence"]["conflicting_evidence"] = True
            continue
        for rule in scopes.get(field, []):
            members = {v["text"] for v in refs.body_of(c.model, rule)["contract"]["members"]}
            for vid in vocab_ids:
                codes = {str(v["value"]) for v in c.model.value_mapping(vid)["values"]}
                if members <= codes:
                    ref = "value_mapping:" + vid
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
            d["dimension_options"] = {v["field"]: name for v, name in zip(spec["fields"], names, strict=True)}
            if d["choice"] in ("metric", "reusable"):
                spec["compatible_dimensions"] = sorted(set(d.get("dimensions") or []))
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
                      **({} if conflict else {"shared": "Approve this value set across the domain"}),
                      "evidence": "Hold affected queries as evidence"}, all_rules, qids)
        for r in rules:
            findings[r]["evidence"]["conflicting_evidence"] = conflict
        if d["choice"] == "evidence":
            evidence_only(qids)
        elif d["choice"] in ("shared", "correct"):
            for r in rules - existing:
                refs.body_of(c.model, r)["reporting_scope"] = domain if d["choice"] == "shared" else d["note"]

    question_uses = defaultdict(set)
    for q in [*published.all("reference_query"), *queries.values()]:
        definition = q.get("definition") or {}
        if q["domain"] == domain and definition and definition["mode"] != "evidence_only":
            for wording in definition["questions"]:
                question_uses[" ".join(wording.casefold().rstrip("?").split())].add(q["id"])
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
            ref = c.put("concept", {"id": "concept_" + fingerprint([domain, sorted(keys)])[:20],
                        "domain": domain, "label": first["label"], "description": d["note"],
                        "category": first["candidate"], "bindings": bindings})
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
                    variants = queries[qid]["definition"]["questions"]
                    if obs["label"] not in variants:
                        variants.append(obs["label"])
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
                    adopted = c.put("concept", {"id": "concept_" + fingerprint([domain, key, meaning])[:20],
                                    "domain": domain, "label": obs["label"], "description": meaning, "bindings": [ref]})
                    for qid in qids:
                        query_refs[qid].add(adopted)
                        finding(adopted, qid, inferred=True)
                else:
                    doc.update(label=obs["label"], description=meaning)
                    findings[ref].update(label=doc["label"])
                    findings[ref]["evidence"]["semantically_inferred"] = True
            continue
        similar = [doc for doc in published.all("concept") if doc["domain"] == domain and
                   ("concept:" + doc["id"] in obs.get("similar", []) or doc["label"].casefold() == obs["label"].casefold() or set(doc["bindings"]) & set(bindings))][:5]
        options = {"confirm": "Accept the proposed meaning", "correct": "Supply the business definition",
                   "reject": "Discard this interpretation",
                   **{"reuse:" + doc["id"]: "Reuse " + doc["label"] for doc in similar}}
        d = decision(("meaning", key), obs["label"], obs["meaning"] + " " + obs["uncertainty"], options, bindings, qids)
        if d["choice"] in ("confirm", "correct"):
            ref = c.put("concept", {"id": "concept_" + fingerprint([domain, key])[:20], "domain": domain,
                        "label": obs["label"], "description": d["note"] if d["choice"] == "correct" else obs["meaning"],
                        "bindings": bindings, "category": obs["candidate"]})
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
    for item in items:
        qid = next(q for q, body in queries.items() if body["definition"]["artifact"] == item["artifact"])
        for asset in item["metadata"]:
            ref = "technical:" + asset["name"]
            f = findings.setdefault(ref, {"ref": ref, "label": asset["name"], "type": asset.get("asset_type", "table"),
                "layer": "technical", "queries": [], "action": "reuse", "evidence": {"directly_observed": True,
                "schema_verified": True, "data_profiled": False, "semantically_inferred": False,
                "human_approved": False, "behaviorally_verified": False, "conflicting_evidence": False}})
            f["queries"].append(qid)
    return c.model, sorted(findings.values(), key=lambda f: (f["type"], f["label"])), list(decisions.values())
