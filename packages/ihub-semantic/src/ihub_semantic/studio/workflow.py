"""Explicit durable transitions for a query-first change set. Workers never publish."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
import json
import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlglot.errors import SqlglotError

from .. import ai, config, refs, store
from ..db import catalog_conn, catalog_transaction
from ..retrieval import documents, search
from ..runtime import impact
from ..sources import active_source
from ..validation import validate_data, validate_structure
from . import persistence as db
from .analysis import fingerprint, inspect_query, parsed, physical_tables
from .provenance import schema_signature, signature
from .inference import infer
from .reconcile import reconcile
from .verification import profile_rules, verify


class Stale(ValueError):
    pass


def permit(actor, *roles):
    if actor["role"] not in roles:
        raise store.PermissionDenied("This action requires " + " or ".join(r.replace("_", " ") for r in roles))


def check(s, revision, states):
    if revision != s["revision"]:
        raise Stale("This session changed. Refresh to review its current revision.")
    if s["state"] not in states:
        raise Stale(f"This action is unavailable while the session is {s['state'].replace('_', ' ')}.")


def changed_base(s):
    if s["base_version"] != store.published_version():
        raise Stale("The published catalog changed. Analyze again to reconcile this revision.")


def register(sid, queries):
    changed = False
    with catalog_conn() as c:
        for q in queries:
            aid = fingerprint([q.connection, q.dialect, q.sql])
            c.execute("INSERT OR IGNORE INTO studio_artifacts VALUES(?,?,?,?)", (aid, q.connection, q.dialect, q.sql))
            row = c.execute("SELECT questions FROM studio_items WHERE session_id=? AND artifact=?", (sid, aid)).fetchone()
            questions = json.loads(row[0]) if row else []
            if q.expected is not None:
                spec = q.expected.model_dump_json()
                previous = c.execute("SELECT spec FROM studio_expectations WHERE session_id=? AND artifact=?", (sid, aid)).fetchone()
                if previous and spec != previous[0]:
                    raise ValueError("The registered expected result is immutable. Import a separately reviewed case.")
                if not previous:
                    c.execute("INSERT INTO studio_expectations VALUES(?,?,?)", (sid, aid, spec))
                    changed = True
            if q.question.strip() in questions:
                continue
            questions.append(q.question.strip())
            if len(questions) > 24:
                raise ValueError("One query supports up to 24 question formulations")
            c.execute("""INSERT INTO studio_items(session_id,artifact,questions) VALUES(?,?,?)
                         ON CONFLICT(session_id,artifact) DO UPDATE SET questions=excluded.questions,
                         analysis=NULL, metadata=NULL, inference=NULL""", (sid, aid, json.dumps(questions)))
            changed = True
        if c.execute("SELECT COUNT(*) FROM studio_items WHERE session_id=?", (sid,)).fetchone()[0] > 64:
            raise ValueError("A session supports up to 64 distinct artifacts")
    return changed


def start(body: db.Start, actor):
    permit(actor, "developer", "reviewer")
    sig = fingerprint(body.model_dump())
    with catalog_transaction(), catalog_conn() as c:
        row = c.execute("SELECT id,request_hash FROM studio_sessions WHERE owner=? AND request_key=?",
                        (actor["name"], body.request_key)).fetchone()
        if row:
            if row["request_hash"] != sig:
                raise Stale("This import key is already associated with different input")
            return summary(db.session(row["id"]))
        if not store.published_model().get("domain", body.domain) and not body.domain_label.strip():
            raise ValueError("Name the new domain or select a published domain")
        sid, stamp = "S-" + uuid.uuid4().hex, store.now()
        context = body.model_dump(include={"scope", "documentation", "tags", "infer", "domain_label"})
        c.execute("""INSERT INTO studio_sessions(id,domain,title,owner,request_key,request_hash,context,state,
                     revision,base_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'draft',0,?,?,?)""",
                  (sid, body.domain, body.title, actor["name"], body.request_key, sig, json.dumps(context),
                   store.published_version(), stamp, stamp))
        register(sid, body.queries)
        db.update(sid, "imported", actor["name"], {"questions": len(body.queries)})
        return summary(db.session(sid))


def append(sid, body, actor):
    permit(actor, "developer", "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        if s["state"] in ("published", "cancelled", "analyzing", "validating"):
            raise Stale("This session is closed or running")
        if register(sid, body.queries):
            check(s, body.revision, {"draft", "awaiting_review", "ready", "approved", "repair_required", "paused", "failed"})
            db.update(sid, "imported", actor["name"], state="draft", approval=None, report=None, attempts=0)
    return summary(db.session(sid))


def summary(s):
    with catalog_conn() as c:
        n, done = c.execute("SELECT count(*),count(analysis) FROM studio_items WHERE session_id=?", (s["id"],)).fetchone()
    return {k: s[k] for k in ("id", "title", "domain", "state", "revision", "owner", "base_version", "cs_id",
                              "created_at", "updated_at", "error")} | {
        "total": n, "analyzed": done, "open": sum(d["status"] != "resolved" for d in s["decisions"])}


def overview(domain=None):
    with catalog_conn() as c:
        rows = c.execute("SELECT * FROM studio_sessions WHERE (? IS NULL OR domain=?) ORDER BY updated_at DESC,rowid DESC",
                         (domain, domain)).fetchall()
    model = store.published_model()
    return {"sessions": [summary(db.record(r)) for r in rows], "connection": config.CONNECTION,
            "version": model.version, "counts": {k: sum((not domain or d.get("domain") == domain) and
            (k != "metric" or d["contract"]["kind"] == "count_distinct_tuples") for d in model.all(kind))
            for k, kind in [("dataset", "dataset"), ("concept", "concept"), ("metric", "rule"), ("query", "reference_query")]}}


def details(sid):
    s = db.session(sid)
    records = db.items(sid)
    return {**summary(s), "context": s["context"], "findings": s["findings"], "decisions": s["decisions"],
            "report": s["report"], "approval": s["approval"], "current_version": store.published_version(),
            "queries": [{k: v for k, v in item.items() if k not in ("analysis", "metadata", "sql", "inference", "expected")} |
                        {"complete": item["analysis"] is not None,
                         "issues": (item["analysis"] or {}).get("errors", []),
                         "inference_status": (item["inference"] or {}).get("status")} for item in records],
            "change_set": store.get_change_set(s["cs_id"]) if s["cs_id"] else None}


def reserve(sid, revision, task, actor):
    permit(actor, "developer", "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        if task == "analyze":
            check(s, revision, {"draft", "awaiting_review", "repair_required", "ready", "approved", "paused", "failed"})
            if s["attempts"] >= 3 and s["state"] == "failed":
                raise ValueError("Analysis failed three times. Update the inputs or start a new session.")
            version = store.published_version()
            with catalog_conn() as c:
                if s["base_version"] != version or s["state"] == "repair_required":
                    c.execute("UPDATE studio_items SET analysis=NULL, inference=NULL, metadata=NULL WHERE session_id=?", (sid,))
            state = "analyzing"
        else:
            check(s, revision, {"awaiting_review", "repair_required", "ready", "approved"})
            changed_base(s)
            if any(d["status"] != "resolved" for d in s["decisions"]):
                raise ValueError("Resolve the open decisions before running validation")
            version, state = s["base_version"], "validating"
        token = uuid.uuid4().hex
        db.update(sid, state, actor["name"], run_token=token, state=state, base_version=version,
                  error=None, approval=None, report=None, attempts=s["attempts"] + 1)
    return token


def check_token(sid, token):
    if db.session(sid)["run_token"] != token:
        raise Stale("This worker has been paused or superseded")


def analyze_item(s, item, source, metadata, model):
    span = ai.current().telemetry.start_call("studio.analyze_query", "sqlglot", input={
        "session": s["id"], "artifact": item["artifact"]})
    try:
        analysis = inspect_query(item["sql"], item["dialect"], source, metadata)
        selected = [t for t in metadata if t["name"].casefold() in {a.casefold() for a in analysis.tables}]
        approved, history = [], []
        if s["context"]["infer"] and ai.current().chat:
            hits = search(model, item["questions"][0], domain=s["domain"], kinds=["dataset", "concept", "rule", "convention"],
                          limit=6, tables=[])["hits"]
            approved = [{"ref": h["ref"], "summary": h["summary"]} for h in hits]
            for h in hits:
                history.extend({"element": h["ref"], "text": d["text"][:400]} for d in store.list_decisions(h["ref"])[:2])
        inferred = infer(item, analysis, selected, s["context"], approved, history)
        span.finish(output={"coverage": not analysis.errors, "inference": inferred["status"]})
        return item["artifact"], analysis.model_dump(), selected, inferred
    except Exception as exc:
        span.finish(error=type(exc).__name__)
        raise


def stage(s, model, findings, actor):
    """The shared catalog proposals are the semantic diff. Keep superseded drafts for audit."""
    before = store.published_model()
    changes = [(kind, eid, doc) for kind, elements in model.elements.items() for eid, doc in elements.items()
               if before.get(kind, eid) != doc]
    old = s["cs_id"]
    if old and store.get_model(old).elements == model.elements and store.get_change_set(old)["base_version"] == before.version:
        return old
    if old:
        with db.managed(old):
            store.update_change_set(old, status="superseded")
    cs = store.create_change_set(s["title"], actor, "Knowledge Studio session " + s["id"])["id"]
    with catalog_conn() as c:
        c.execute("INSERT INTO studio_changesets VALUES(?,?)", (cs, s["id"]))
    evidence = {f["ref"]: f["queries"] for f in findings}
    with db.managed(cs):
        for kind, eid, doc in changes:
            ref = f"{kind}:{eid}"
            store.add_proposal(cs, kind, eid, after=doc, author=actor, channel="studio",
                               evidence=[{"session": s["id"], "queries": evidence.get(ref, [])}])
    return cs


def consolidate(sid, token, actor):
    with catalog_transaction():
        check_token(sid, token)
        s = db.session(sid)
        changed_base(s)
        model, findings, decisions = reconcile(s, db.items(sid), store.published_model())
        cs = stage(s, model, findings, actor)
        db.update(sid, "consolidated", actor, {"findings": len(findings), "changeset": cs},
                  state="awaiting_review", cs_id=cs, findings=findings, decisions=decisions,
                  run_token=None, attempts=0)


def analyze(sid, token, actor):
    s = db.session(sid)
    pending = [i for i in db.items(sid) if i["analysis"] is None]
    names = set()
    for i in pending:
        try:
            names.update(t.name for t in physical_tables(parsed(i["sql"], i["dialect"])))
        except (ValueError, SqlglotError, RecursionError):
            pass  # inspect_query retains the original input and explicit error.
    source = active_source()
    metadata = source.metadata(names)
    model = store.published_model()
    with ThreadPoolExecutor(max_workers=4) as pool:
        workers = [pool.submit(copy_context().run, analyze_item, s, item, source, metadata, model) for item in pending]
        for future in as_completed(workers):
            aid, analysis, selected, inference = future.result()
            with catalog_transaction(), catalog_conn() as c:
                check_token(sid, token)
                c.execute("UPDATE studio_items SET analysis=?,metadata=?,inference=? WHERE session_id=? AND artifact=?",
                          (json.dumps(analysis), json.dumps(selected), json.dumps(inference), sid, aid))
                db.update(sid, "query_analyzed", actor, {"artifact": aid, "bound": not analysis["errors"]})
    consolidate(sid, token, actor)


def decide(sid, did, body: db.DecisionInput, actor):
    with catalog_transaction():
        s = db.session(sid)
        check(s, body.revision, {"awaiting_review", "ready", "approved", "repair_required"})
        changed_base(s)
        d = next((d for d in s["decisions"] if d["id"] == did), None)
        if not d:
            raise db.MissingSession("The decision is no longer current")
        permit(actor, "developer", "business_owner", "reviewer")
        if body.choice in ("assign", "defer", "unknown"):
            status = {"assign": "assigned", "defer": "deferred", "unknown": "unknown"}[body.choice]
        else:
            permit(actor, d["role"], "reviewer")
            if body.choice not in d["options"]:
                raise ValueError("Choose one of this decision's interpretations")
            status = "resolved"
        if body.choice in ("correct", "assign") and not body.note.strip():
            raise ValueError("Provide the corrected interpretation or assignee")
        d.update(status=status, choice=body.choice, note=body.note.strip(), actor=actor["name"])
        model, findings, reviewed = reconcile(s, db.items(sid), store.published_model())
        cs = stage(s, model, findings, actor["name"])
        db.update(sid, "decision", actor["name"], {"decision": did, "choice": body.choice, "note": body.note.strip()},
                  state="awaiting_review", decisions=reviewed, cs_id=cs, findings=findings, approval=None, report=None)
        store.add_decision(d["affected"][0] if d["affected"] else "reference_query:" + d["queries"][0],
                           "studio_review", d["title"] + " — " + (d["options"].get(body.choice) or body.choice)
                           + (" — " + body.note if body.note else ""), ref=sid, author=actor["name"])
    return details(sid)


def draft_digest(cs, decisions, report):
    props = [(p["id"], p["changes"], p["status"]) for p in store.list_proposals(cs)]
    return fingerprint([store.published_version(), cs, props, decisions, report])


def validate_session(sid, token, actor):
    with catalog_transaction():
        check_token(sid, token)
        s = db.session(sid)
        changed_base(s)
        records = db.items(sid)
        model, findings, decisions = reconcile(s, records, store.published_model())
        if any(d["status"] != "resolved" for d in decisions):
            raise ValueError("An affected definition needs a new review decision")
        cs = stage(s, model, findings, actor)
        db.update(sid, "validation_started", actor, cs_id=cs, findings=findings, decisions=decisions)
    source = active_source()
    scoped = {f["ref"][8:] for f in findings if f["type"] == "dataset"}
    structural = validate_structure(model)
    profiling = validate_data(model, scoped)
    try:
        profiles = profile_rules(model, findings, source)
    except (ValueError, SQLAlchemyError):
        profiles = []
        profiling.append({"element": s["id"], "level": "error", "message": "Source profiling could not complete within the configured permissions and limits."})
    regression = [r for r in impact(store.published_model(), model) if r["after"] and not r["after"]["passed"]]
    reports = []
    queries = [refs.body_of(model, f["ref"]) for f in findings if f["type"] == "reference_query"]
    for q in queries:
        check_token(sid, token)
        item = next(i for i in records if i["artifact"] == q["definition"]["artifact"])
        names = set(item["analysis"]["tables"])
        meta = source.metadata(names)
        try:
            if q["definition"]["mode"] != "evidence_only":
                current = inspect_query(q["sql"], q["dialect"], source, meta)
                if current.errors or current.restrictions or schema_signature(meta) != schema_signature(item["metadata"]):
                    raise ValueError("Source bindings changed. Analyze the query again.")
            report = verify(q, model, source, expected=item["expected"])
        except (ValueError, SQLAlchemyError, SqlglotError) as exc:
            message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, SQLAlchemyError) else "Source comparison could not complete on a consistent read"
            report = {"query": q["id"], "mode": q["definition"]["mode"], "structural": "failed",
                      "reference": "inconclusive", "equivalence": "inconclusive", "limitation": message[:300]}
        report["schema_hash"] = schema_signature(meta)
        reports.append(report)
    passed = not regression and not any(i["level"] == "error" for i in structural + profiling) and all(
        r["structural"] == "passed" and (r["mode"] == "evidence_only" or r["reference"] == "passed")
        and r["equivalence"] in ("passed", "not_applicable") and r.get("business_test") != "failed" for r in reports)
    retrieval_mode = "not_run"
    if passed and queries:
        search_result = search(model, queries[0]["question"], domain=s["domain"], kinds=["reference_query"],
                               tables=[], published_recipes=True)
        retrieval_mode = search_result["mode"]
    compared = {r["query"] for r in reports if r["equivalence"] == "passed"}
    for finding in findings:
        finding["evidence"]["behaviorally_verified"] = bool(set(finding["queries"]) & compared)
        finding["evidence"]["data_profiled"] = any(p["ref"] == finding["ref"] for p in profiles)
        finding["evidence"]["human_approved"] = any(d["status"] == "resolved" and finding["ref"] in d["affected"]
                                                     for d in decisions)
    results = {"profiles": profiles, "retrieval_mode": retrieval_mode, "at": store.now(), "passed": passed, "queries": reports, "structural": structural,
               "profiling": profiling, "profile_scope": sorted(scoped), "regression_failures": [r["id"] for r in regression]}
    with catalog_transaction():
        check_token(sid, token)
        changed_base(db.session(sid))
        db.update(sid, "validated", actor, {"passed": passed}, state="ready" if passed else "repair_required",
                  findings=findings, report=results, run_token=None)


def work(sid, token, task, actor):
    try:
        if task == "analyze":
            analyze(sid, token, actor)
        else:
            validate_session(sid, token, actor)
    except Exception as exc:
        with catalog_transaction():
            if db.session(sid)["run_token"] == token:
                reason = str(exc)[:360] if isinstance(exc, (ValueError, Stale)) else f"{type(exc).__name__} during {task}. Check source availability and retry."
                db.update(sid, "failed", actor, {"task": task, "error_type": type(exc).__name__},
                          state="failed", error=reason, run_token=None)


def control(sid, action, revision, actor):
    permit(actor, "developer", "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        check(s, revision, {"draft", "analyzing", "validating", "awaiting_review", "paused", "failed",
                            "repair_required", "ready", "approved"})
        if action not in {"pause", "cancel"}:
            raise ValueError("Unknown session action")
        db.update(sid, action, actor["name"], state="paused" if action == "pause" else "cancelled",
                  approval=None, report=None, run_token=None)
        if action == "cancel" and s["cs_id"]:
            with db.managed(s["cs_id"]):
                store.update_change_set(s["cs_id"], status="cancelled")
    return details(sid)


def approve(sid, revision, actor):
    permit(actor, "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        check(s, revision, {"ready"})
        changed_base(s)
        if not s["report"]["passed"] or any(d["status"] != "resolved" for d in s["decisions"]):
            raise ValueError("Validation and business review must be complete")
        with db.managed(s["cs_id"]):
            for p in store.list_proposals(s["cs_id"]):
                store.decide_proposal(p["id"], "accept", actor["name"], "reviewer")
            store.review_change_set(s["cs_id"], actor["name"], "reviewer", "approve")
        approval = {"by": actor["name"], "at": store.now(), "revision": revision,
                    "digest": draft_digest(s["cs_id"], s["decisions"], s["report"])}
        db.update(sid, "approved", actor["name"], approval=approval, state="approved")
    return details(sid)


def publish(sid, revision, actor):
    permit(actor, "reviewer")
    with catalog_transaction(), catalog_conn() as c:
        s = db.session(sid)
        if s["state"] == "published":
            return details(sid)
        check(s, revision, {"approved"})
        changed_base(s)
        cs = s["cs_id"]
        if not s["approval"] or s["approval"]["digest"] != draft_digest(cs, s["decisions"], s["report"]):
            raise Stale("This change set needs a new revision approval")
        with db.managed(cs):
            if store.list_proposals(cs):
                version = store.publish_change_set(cs, actor["name"])
                store.sync_corrections_on_publish(cs)
            else:
                version = store.published_version()
                store.update_change_set(cs, status="published", published_version=version)
        model = store.published_model()
        docs = {d["ref"] for d in documents(model, [])}
        for r in s["report"]["queries"]:
            q = model.get("reference_query", r["query"])
            if "reference_query:" + q["id"] not in docs:
                raise ValueError("Published query is missing from retrieval projection")
            c.execute("INSERT OR REPLACE INTO studio_releases VALUES(?,?,?,?,?)",
                      (version, q["id"], signature(model, q), r["schema_hash"], sid))
        db.update(sid, "published", actor["name"], {"version": version, "changeset": cs}, state="published")
    return details(sid)
