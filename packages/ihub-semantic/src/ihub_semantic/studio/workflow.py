"""Explicit durable transitions for a query-first change set. Workers never publish."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import replace
import json
import uuid

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlglot.errors import SqlglotError

from .. import accounting, ai, checks, config, refs, runlog, store, tracing
from ..budgets import BudgetStop, RunBudget
from ..db import catalog_conn, catalog_transaction
from ..models import normalize
from ..storage import tables as T
from ..retrieval import documents, search
from ..sources import active_source
from ..validation import validate_structure
from . import persistence as db
from . import drafts
from .drafts import Stale
from .analysis import fingerprint, inspect_query, parsed, physical_tables
from .provenance import schema_signature, signature
from .inference import infer
from .consumption import normalized, select_recipe
from .modeling import Candidates, lower
from .reconcile import query_mode, reconcile
from .verification import profile_rules, verify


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


GUIDANCE = ("label", "description", "ai_context")


def register(sid, queries):
    changed = False
    item, held_out, expected, note = T.studio_items, T.studio_holdouts, T.studio_expectations, T.studio_annotations

    def of(table):
        return (table.c.session_id == sid) & (table.c.artifact == aid)

    with catalog_conn() as c:
        for q in queries:
            aid = fingerprint([q.connection, q.dialect, q.sql])
            c.insert_new(T.studio_artifacts, {"id": aid, "connection": q.connection, "dialect": q.dialect, "sql": q.sql})
            row = c.one(sa.select(item.c.questions).where(of(item)))
            questions = json.loads(row[0]) if row else []
            if q.holdouts:
                cases = json.dumps([case.model_dump() for case in q.holdouts], sort_keys=True)
                previous = c.one(sa.select(held_out.c.cases).where(of(held_out)))
                if previous and cases != previous[0]:
                    raise ValueError("Registered holdout cases are immutable within this session")
                if not previous:
                    c.execute(held_out.insert().values(session_id=sid, artifact=aid, cases=cases))
                    changed = True
            if q.expected is not None:
                spec = q.expected.model_dump_json()
                previous = c.one(sa.select(expected.c.spec).where(of(expected)))
                if previous and spec != previous[0]:
                    raise ValueError("The registered expected result is immutable. Import a separately reviewed case.")
                if not previous:
                    c.execute(expected.insert().values(session_id=sid, artifact=aid, spec=spec))
                    changed = True
            guidance = {k: getattr(q, k).strip() for k in GUIDANCE}
            if any(guidance.values()):
                # The last filled value wins; an empty one keeps what an earlier import gave.
                c.insert_new(note, {"session_id": sid, "artifact": aid})
                for k, v in guidance.items():
                    if v:
                        rewritten = c.execute(note.update().where(of(note), note.c[k] != v).values({k: v})).rowcount
                        changed = changed or rewritten > 0
            if q.question.strip() in questions:
                continue
            questions.append(q.question.strip())
            if len(questions) > 24:
                raise ValueError("One query supports up to 24 question formulations")
            # A query asked in a new way is analysed again. It keeps its place among the session's queries.
            c.upsert(item, {"session_id": sid, "artifact": aid, "questions": json.dumps(questions),
                            "analysis": None, "metadata": None, "inference": None})
            changed = True
        authored, held = set(), set()
        for asked, cases in c.all(sa.select(item.c.questions, held_out.c.cases).select_from(item.outerjoin(
                held_out, (held_out.c.session_id == item.c.session_id) & (held_out.c.artifact == item.c.artifact)))
                .where(item.c.session_id == sid)):
            authored.update(normalized(v) for v in json.loads(asked))
            held.update(normalized(case["question"]) for case in json.loads(cases or "[]"))
        if authored & held:
            raise ValueError("Holdout questions must be separate from the imported authoring questions")
        if c.scalar(sa.select(sa.func.count()).select_from(item).where(item.c.session_id == sid)) > 64:
            raise ValueError("A session supports up to 64 distinct artifacts")
    return changed


def start(body: db.Start, actor):
    permit(actor, "developer", "reviewer")
    payload = body.model_dump()
    for q in payload["queries"]:
        # Imports without guidance replay against sessions created before it was accepted.
        for k in GUIDANCE:
            if not q[k]:
                del q[k]
    if body.cs_id is None and body.staging == "automatic":
        # Preserve import-key replay for clients and sessions predating selective staging.
        del payload["cs_id"], payload["staging"]
    sig = fingerprint(payload)
    with catalog_transaction(), catalog_conn() as c:
        held = T.studio_sessions
        row = c.one(sa.select(held.c.id, held.c.request_hash).where(held.c.owner == actor["name"],
                                                                    held.c.request_key == body.request_key))
        if row:
            if row["request_hash"] != sig:
                raise Stale("This import key is already associated with different input")
            return summary(db.session(row["id"]))
        if body.cs_id:
            db.guard(body.cs_id)
        target = drafts.target(body.cs_id)
        if not target.get("domain", body.domain) and not body.domain_label.strip():
            raise ValueError("Name the new domain or select a published domain")
        sid, stamp = "S-" + uuid.uuid4().hex, store.now()
        context = body.model_dump(include={"scope", "documentation", "tags", "infer", "domain_label"})
        if body.cs_id or body.staging == "selective":
            context["staging"] = "selective"
        c.execute(held.insert().values(
            id=sid, domain=body.domain, title=body.title, owner=actor["name"], request_key=body.request_key,
            request_hash=sig, context=json.dumps(context), state="draft", revision=0,
            base_version=store.published_version(), created_at=stamp, updated_at=stamp, cs_id=body.cs_id))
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
        item = T.studio_items
        n, done = c.one(sa.select(sa.func.count(), sa.func.sum(sa.case((item.c.analysis.is_not(None), 1), else_=0)))
                        .where(item.c.session_id == s["id"]))
        done = done or 0
    decisions = required_decisions(s)
    return {k: s[k] for k in ("id", "title", "domain", "state", "revision", "owner", "base_version", "cs_id",
                              "created_at", "updated_at", "error")} | {
        "total": n, "analyzed": done, "open": sum(d["status"] != "resolved" for d in decisions)}


def required_decisions(s):
    if drafts.selective(s):
        selection = drafts.Selection.load(s["id"])
        if selection.roots:
            return drafts.visible_decisions(s["decisions"], s["findings"], selection.roots)
    return s["decisions"]


COUNTED = {"dataset": "dataset", "concept": "concept", "metric": "metric", "query": "verified_query"}


def _counted(model, domain):
    """Element names behind each overview headline, limited to `domain` when given."""
    return {key: {i for i, d in model.elements.get(kind, {}).items() if not domain or d.get("domain") == domain}
            for key, kind in COUNTED.items()}


def overview(domain=None, cs_id=None):
    """Sessions plus published counts. With `cs_id`, `pending` counts objects the change set adds before merge."""
    with catalog_conn() as c:
        held = T.studio_sessions
        asked = sa.select(*T.columns(held)).order_by(held.c.updated_at.desc(), held.c.rowid.desc())
        rows = c.all(asked.where(held.c.domain == domain) if domain is not None else asked)
    model = store.published_model()
    published = _counted(model, domain)
    out = {"sessions": [summary(db.record(r)) for r in rows], "connection": config.CONNECTION,
           "version": model.version, "counts": {k: len(ids) for k, ids in published.items()}}
    if cs_id:
        draft = _counted(store.get_model(cs_id), domain)
        out["pending"] = {k: len(draft[k] - published[k]) for k in COUNTED}
    return out


def details(sid):
    s = db.session(sid)
    records = db.items(sid)
    shared = {}
    if drafts.selective(s):
        selection = drafts.Selection.load(sid)
        current = store.get_model(s["cs_id"])
        for finding in s["findings"]:
            if finding["ref"].split("/")[0] in selection.staged and (doc := refs.body_of(current, finding["ref"])):
                finding["label"] = doc.get("label") or doc.get("question") or finding["label"]
        shared = {"staged": list(selection.staged), "selected": selection.roots, "draft_revision": selection.revision,
                  "draft_changed": bool(selection.revision and selection.revision != refs.digest(current.elements))}
    return {**summary(s), **shared, "context": s["context"], "findings": s["findings"], "decisions": required_decisions(s),
            "report": s["report"], "approval": s["approval"], "current_version": store.published_version(),
            "queries": [{k: v for k, v in item.items() if k not in ("analysis", "metadata", "sql", "inference", "expected", "holdouts")} |
                        {"complete": item["analysis"] is not None,
                         "issues": (item["analysis"] or {}).get("errors", []),
                         "inference_status": (item["inference"] or {}).get("status"),
                         "inference_detail": (item["inference"] or {}).get("diagnostic")} for item in records],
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
            changes = {}
            if drafts.selective(s):
                current_revision = refs.digest(drafts.target(s["cs_id"]).elements)
                changes["context"] = {**s["context"], "analysis_revision": current_revision}
                last_revision = drafts.Selection.load(sid).revision
                if last_revision and last_revision != current_revision:
                    changes["decisions"] = []
            with catalog_conn() as c:
                if s["base_version"] != version or s["state"] == "repair_required":
                    c.execute(T.studio_items.update().where(T.studio_items.c.session_id == sid)
                              .values(analysis=None, inference=None, metadata=None))
            state = "analyzing"
        else:
            changes = {}
            check(s, revision, {"awaiting_review", "repair_required", "ready", "approved"})
            changed_base(s)
            if drafts.selective(s):
                selection = drafts.Selection.load(sid)
                if not selection.roots:
                    raise ValueError("Stage a finding before validating the draft.")
                selection.check(drafts.target(s["cs_id"]))
            if any(d["status"] != "resolved" for d in required_decisions(s)):
                raise ValueError("Resolve the open decisions before running validation")
            version, state = s["base_version"], "validating"
        token = uuid.uuid4().hex
        db.update(sid, state, actor["name"], run_token=token, state=state, base_version=version,
                  error=None, approval=None, report=None, attempts=s["attempts"] + 1, **changes)
    return token


def check_token(sid, token):
    if db.session(sid)["run_token"] != token:
        raise Stale("This worker has been paused or superseded")


def analyze_item(s, item, source, metadata, model, token):
    check_token(s["id"], token)
    span = ai.current().telemetry.start_call("studio.analyze_query", "sqlglot", input={
        "session": s["id"], "artifact": item["artifact"]})
    try:
        with tracing.span("Analyze SQL") as step:
            analysis = inspect_query(item["sql"], item["dialect"], source, metadata)
            selected = [t for t in metadata if t["name"].casefold() in {a.casefold() for a in analysis.tables}]
            step.update(tables=len(analysis.tables), problems=len(analysis.errors))
            tracing.attach(tables=analysis.tables, problems=analysis.errors)
        approved, history, targets = [], [], {}
        if s["context"]["infer"] and ai.current().chat:
            with tracing.span("Find approved definitions") as step:
                candidates = Candidates(model.copy(), s["domain"])
                lower(candidates, analysis, item["sql"], item["questions"][0], selected)
                targets = {r: refs.body_of(candidates.model, r) for r in sorted(candidates.used)}
                hits = search(model, item["questions"][0], domain=s["domain"], kinds=["dataset", "concept", "metric"],
                              limit=6, tables=[])["hits"]
                approved = [{"ref": h["ref"], "summary": h["summary"]} for h in hits]
                for h in hits:
                    history.extend({"element": h["ref"], "text": d["text"][:400]} for d in store.list_decisions(h["ref"])[:2])
                step.update(definitions=len(approved), decisions=len(history), contracts=len(targets))
        inferred = infer(item, analysis, selected, s["context"], approved, history, targets)
        named = [obs for obs in inferred["observations"] if obs["candidate"] in ("concept", "property")]
        if named:
            with tracing.span("Find similar concepts") as step:
                for obs in named:
                    hits = search(model, obs["label"] + " " + obs["meaning"], domain=s["domain"], kinds=["concept"],
                                  limit=4, tables=[])["hits"]
                    obs["similar"] = [h["ref"] for h in hits]
                step.update(observations=len(named))
        inferred["attempts"] = (item["inference"] or {}).get("attempts", 0) + 1
        span.finish(output={"coverage": not analysis.errors, "inference": inferred["status"]})
        return item["artifact"], analysis.model_dump(), selected, inferred
    except BudgetStop as exc:
        # Retrieval may reach the artifact budget before inference. Keep the verified SQL analysis.
        runlog.fail(exc)
        inferred = {"status": f"{exc.reason}_limit", "observations": [],
                    "attempts": (item["inference"] or {}).get("attempts", 0) + 1}
        span.finish(output={"coverage": not analysis.errors, "inference": inferred["status"]})
        return item["artifact"], analysis.model_dump(), selected, inferred
    except Exception as exc:
        span.finish(error=type(exc).__name__)
        raise


def stage(s, model, findings, actor, baseline):
    """The shared catalog proposals are the semantic diff. Keep superseded drafts for audit."""
    if drafts.selective(s):
        return drafts.Selection.load(s["id"]).sync(s, model, baseline, findings, actor)
    before = baseline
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
        c.execute(T.studio_changesets.insert().values(cs_id=cs, session_id=s["id"]))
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
        if drafts.selective(s) and refs.digest(drafts.target(s["cs_id"]).elements) != s["context"]["analysis_revision"]:
            raise Stale("The target draft changed during analysis. Analyze again.")
        base = drafts.authoring_base(s)
        model, findings, decisions = reconcile(s, db.items(sid), base)
        cs = stage(s, model, findings, actor, base)
        db.update(sid, "consolidated", actor, {"findings": len(findings), "changeset": cs},
                  state="awaiting_review", cs_id=cs, findings=findings, decisions=decisions,
                  run_token=None, attempts=0)


def interpretation_status(status: str) -> str:
    """How a query's interpretation ended, as the status of its recorded run."""
    if status in ("inferred", "inferred_partial"):
        return "ok"
    if status == "inference_failed":
        return "error"
    if status.endswith("_limit"):
        return "stopped" if status == "stopped_limit" else "limit"
    return "unanswered"  # the SQL could not be bound, or the model cannot return JSON


def analyze(sid, token, actor, role=None):
    s = db.session(sid)
    pending = [i for i in db.items(sid) if i["analysis"] is None or
               (i["inference"]["status"] == "inference_failed" and i["inference"].get("attempts", 1) < 3)]
    names = set()
    for i in pending:
        try:
            names.update(t.name for t in physical_tables(parsed(i["sql"], i["dialect"])))
        except (ValueError, SqlglotError, RecursionError):
            pass  # inspect_query retains the original input and explicit error.
    source = active_source()
    metadata = source.metadata(names)
    model = drafts.authoring_base(s)
    interpreting = bool(s["context"]["infer"] and ai.current().chat)

    def analyze_artifact(item):
        # Each independent query is one reasoning task, including its retrieval calls. With interpretation on
        # it is also one recorded run: each runs in its own thread and context, so each has its own trace.
        with accounting.run("studio", author=actor, domain=s["domain"]) as meter, ExitStack() as stack:
            run = stack.enter_context(runlog.record(
                "studio", meter, user={"name": actor, "role": role}, domain=s["domain"], cs_id=s["cs_id"], session=sid,
                transport="background", input={"task": "interpret", "text": item["questions"][0],
                                               "also_asked": item["questions"][1:], "sql": item["sql"],
                                               "dialect": item["dialect"], "artifact": item["artifact"]})) if interpreting else None
            aid, analysis, selected, inference = analyze_item(s, item, source, metadata, model, token)
            if meter.calls:
                inference["usage_run_id"] = meter.run_id
            if run is not None:
                discarded = sum(step["name"] == "Observation discarded" for step in run.trace.spans)
                run.finish(interpretation_status(inference["status"]),
                           {"status": inference["status"], "diagnostic": inference.get("diagnostic"),
                            "observations": inference["observations"]},
                           outcome=inference["status"], kept=len(inference["observations"]), discarded=discarded,
                           attempt=inference["attempts"])
            return aid, analysis, selected, inference

    with ThreadPoolExecutor(max_workers=4) as pool:
        workers = [pool.submit(copy_context().run, analyze_artifact, item) for item in pending]
        for future in as_completed(workers):
            aid, analysis, selected, inference = future.result()
            with catalog_transaction(), catalog_conn() as c:
                check_token(sid, token)
                c.execute(T.studio_items.update().where(T.studio_items.c.session_id == sid, T.studio_items.c.artifact == aid)
                          .values(analysis=json.dumps(analysis), metadata=json.dumps(selected),
                                  inference=json.dumps(inference)))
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
        if body.dimensions and (body.choice not in ("metric", "reusable") or
                                not set(body.dimensions) <= d.get("dimension_options", {}).keys()):
            raise ValueError("Choose dimensions from the reviewed counting grain")
        d.update(status=status, choice=body.choice, note=body.note.strip(), actor=actor["name"], dimensions=body.dimensions)
        if drafts.selective(s):
            drafts.Selection.load(sid).check(drafts.target(s["cs_id"]))
        base = drafts.authoring_base(s)
        model, findings, reviewed = reconcile(s, db.items(sid), base)
        cs = stage(s, model, findings, actor["name"], base)
        db.update(sid, "decision", actor["name"], {"decision": did, "choice": body.choice, "note": body.note.strip()},
                  state="awaiting_review", decisions=reviewed, cs_id=cs, findings=findings, approval=None, report=None)
        store.add_decision(d["affected"][0] if d["affected"] else "verified_query:" + d["queries"][0],
                           "studio_review", d["title"] + " — " + (d["options"].get(body.choice) or body.choice)
                           + (" — " + body.note if body.note else ""), ref=sid, author=actor["name"])
    return details(sid)


def draft_digest(cs, decisions, report):
    props = [(p["id"], p["changes"], p["status"]) for p in store.list_proposals(cs)]
    return fingerprint([store.published_version(), cs, props, decisions, report])


def stage_findings(sid, body: db.StageInput, actor):
    permit(actor, "developer", "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        if not drafts.selective(s):
            raise ValueError("Reopen the inputs in a shared draft to select individual findings.")
        check(s, body.revision, {"awaiting_review", "ready", "approved", "repair_required"})
        changed_base(s)
        selection = drafts.Selection.load(sid)
        current = drafts.target(s["cs_id"])
        selection.check(current, body.draft_revision)
        base = selection.baseline(current)
        edited = {}
        if body.after is not None:
            ref = body.refs[0]
            kind, eid, section, _ = refs.parse(ref)
            if len(body.refs) != 1 or section or ref not in selection.candidates or body.after.get("name") != eid:
                raise ValueError("Edit one finding at a time, retaining its name.")
            prior = selection.preview(current).get(kind, eid)
            after = normalize(kind, body.after)
            if kind == "verified_query":
                immutable = ("sql", "dialect", "domain", "connection", "artifact", "parameters")
                if any(after.get(k) != prior.get(k) for k in immutable):
                    raise ValueError("Reanalyze edited SQL or source bindings as a new input artifact.")
            if after != prior:
                edited[ref] = after
                qids = {q for f in s["findings"] if f["ref"] == ref for q in f["queries"]}
                s["decisions"] = [d for d in s["decisions"] if ref not in d["affected"] and not qids.intersection(d["queries"])]
        model, findings, decisions = reconcile(s, db.items(sid), base)
        available = {f["ref"] for f in findings if not f["ref"].startswith("technical:")}
        if not set(body.refs) <= available:
            raise Stale("A selected finding has changed. Refresh findings before staging.")
        cs = selection.sync(s, model, base, findings, actor["name"], roots=[*selection.roots, *body.refs], edited=edited)
        if edited:
            drafts.propose(sid, cs, kind, eid, actor["name"], after=after)
            selection.revision = refs.digest(store.get_model(cs).elements)
            selection.save(sid)
        db.update(sid, "staged", actor["name"], {"refs": body.refs}, cs_id=cs, state="awaiting_review",
                  findings=findings, decisions=decisions, report=None, approval=None)
    return details(sid)


def report_passed(r: dict) -> bool:
    """Whether one verified query came through validation."""
    return ((r["mode"] == "evidence_only" or (r["structural"] == "passed" and r["reference"] == "passed"))
            and r["equivalence"] in ("passed", "not_applicable") and r.get("business_test") not in ("failed", "inconclusive")
            and all(v == "passed" for v in r.get("group_tests", {}).values())
            and all(case["passed"] for case in r["holdouts"]))


def validate_session(sid, token, actor):
    """Validate the staged draft and return the report."""
    with catalog_transaction():
        check_token(sid, token)
        s = db.session(sid)
        changed_base(s)
        records = db.items(sid)
        shared = drafts.selective(s)
        if shared:
            selection = drafts.Selection.load(sid)
            cs = s["cs_id"]
            model = drafts.target(cs)
            selection.check(model)
            findings = s["findings"]
            decisions = required_decisions(s)
        else:
            base = store.published_model()
            model, findings, decisions = reconcile(s, records, base)
            cs = stage(s, model, findings, actor, base)
        if any(d["status"] != "resolved" for d in decisions):
            raise ValueError("An affected definition needs a new review decision")
        db.update(sid, "validation_started", actor, cs_id=cs, findings=findings)
    source = active_source()
    scoped = {f["ref"][8:] for f in findings if f["type"] == "dataset"}
    physical_names = {ds["source"].split(".")[-1] for ds in model.datasets()}
    with tracing.span("Check the draft against the source") as step:
        structural = validate_structure(model, source.metadata(physical_names))
        # Only the checks this draft affects, reusing kept results, within CATALOG_CHECK_BUDGET_S. What does not
        # finish keeps the draft from passing; validating again continues from the kept results.
        affected = checks.affected(store.published_model(), checks.plan(model))
        kept, missing = checks.cached(affected)
        done = checks.run(missing)
        results = kept | done["results"]
        profiling = checks.issues_of({r: b for r, b in results.items() if not r.startswith("test:")})
        if done["pending"]:
            profiling.append(checks.issue("error", s["id"], (
                f"{len(done['pending'])} checks did not finish within {config.CHECK_BUDGET_S:g}s "
                "(CATALOG_CHECK_BUDGET_S). Validate again to continue."), "data"))
        try:
            profiles = profile_rules(model, findings, source)
        except (ValueError, SQLAlchemyError):
            profiles = []
            profiling.append({"element": s["id"], "level": "error", "message": "Source profiling could not complete within the configured permissions and limits."})
        step.update(problems=sum(i["level"] == "error" for i in structural + profiling), profiles=len(profiles))
    with tracing.span("Run regression tests") as step:
        regression = [{"id": ref.removeprefix("test:")} for ref, body in sorted(results.items())
                      if ref.startswith("test:") and not body["result"]["passed"]]
        step.update(failed=len(regression), pending=len(done["pending"]))
    reports = []
    queries = [refs.body_of(model, f["ref"]) for f in findings if f["type"] == "verified_query"
               and (not shared or f["ref"] in selection.staged)]
    for q in queries:
        check_token(sid, token)
        if not q:
            raise Stale("A staged query was removed. Refresh and review the selected findings.")
        item = next((i for i in records if i["artifact"] == q["artifact"]), None)
        if not item or (q["dialect"], q["connection"]) != (item["dialect"], item["connection"]) or (
                not q["parameters"] and q["sql"] != item["sql"]):
            raise Stale("The query input changed. Import and analyze the new SQL before validation.")
        with tracing.span("Check a verified query", shown=q["name"]) as step:
            names = set(item["analysis"]["tables"])
            meta = source.metadata(names)
            mode = query_mode(q)
            try:
                if mode != "evidence_only":
                    current = inspect_query(item["sql"], q["dialect"], source, meta)
                    if current.errors or current.restrictions or schema_signature(meta) != schema_signature(item["metadata"]):
                        raise ValueError("Source bindings changed. Analyze the query again.")
                report = verify(q, model, source, expected=item["expected"], reference=item["sql"])
                if mode == "evidence_only" and (item["analysis"]["errors"] or item["analysis"]["restrictions"]):
                    report.update(structural="unsupported", limitation=" ".join(item["analysis"]["errors"] + item["analysis"]["restrictions"]))
            except (ValueError, SQLAlchemyError, SqlglotError) as exc:
                message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, SQLAlchemyError) else "Source comparison could not complete on a consistent read"
                report = {"query": q["name"], "mode": mode, "structural": "failed",
                          "reference": "inconclusive", "equivalence": "inconclusive", "limitation": message[:300]}
            if mode != "evidence_only" and report["reference"] == "passed" and report["equivalence"] in ("passed", "not_applicable"):
                # No timestamp: an approval covers the exact draft, so validating again must not change it.
                q.update(status="verified", result_columns=report["columns"], verified_by=actor)
            report["holdouts"] = []
            for case in item["holdouts"] or []:
                with tracing.span("Route a held-out question") as routed:
                    route = select_recipe(case["question"], model, s["domain"])
                    outcome = "clarify" if route.clarification or route.suggestions else "select" if route.query and route.query["name"] == q["name"] else "other"
                    report["holdouts"].append({**case, "outcome": outcome, "passed": case["expect"] == outcome})
                    routed.update(outcome=outcome, passed=case["expect"] == outcome)
                    tracing.attach(question=case["question"], expected=case["expect"])
            report["schema_hash"] = schema_signature(meta)
            reports.append(report)
            step.update(mode=mode, outcome="passed" if report_passed(report) else "failed")
    passed = not regression and not any(i["level"] == "error" for i in structural + profiling) and all(
        report_passed(r) for r in reports)
    retrieval_mode = "not_run"
    if passed and queries:
        search_result = search(model, queries[0]["question"], domain=s["domain"], kinds=["verified_query"],
                               tables=[])
        retrieval_mode = search_result["mode"]
    compared = {r["query"] for r in reports if r["equivalence"] == "passed"}
    for finding in findings:
        finding["evidence"]["behaviorally_verified"] = bool(set(finding["queries"]) & compared)
        finding["evidence"]["data_profiled"] = any(p["ref"] == finding["ref"] for p in profiles)
        finding["evidence"]["human_approved"] = any(d["status"] == "resolved" and d["choice"] not in ("evidence", "incorrect", "reject") and finding["ref"] in d["affected"]
                                                     for d in decisions)
    results = {"profiles": profiles, "retrieval_mode": retrieval_mode, "at": store.now(), "passed": passed, "queries": reports, "structural": structural,
               "profiling": profiling, "profile_scope": sorted(scoped), "regression_failures": [r["id"] for r in regression]}
    with catalog_transaction():
        check_token(sid, token)
        changed_base(db.session(sid))
        if shared:
            current = drafts.target(cs)
            selection.check(current)
            for q in queries:
                drafts.propose(sid, cs, "verified_query", q["name"], actor, after=q)
                generated = selection.staged["verified_query:" + q["name"]]["generated"]
                generated.update({k: q[k] for k in ("status", "result_columns", "verified_by")})
            selection.revision = refs.digest(store.get_model(cs).elements)
            selection.save(sid)
            results["draft_revision"] = selection.revision
        else:
            cs = stage(db.session(sid), model, findings, actor, base)
        db.update(sid, "validated", actor, {"passed": passed, "changeset": cs}, cs_id=cs, state="ready" if passed else "repair_required",
                  findings=findings, report=results, run_token=None)
    return results


def validate_recorded(sid, token, actor, role=None):
    """Validate the session as one recorded run: the checks against the source, each verified query and each
    held-out question are its steps."""
    s = db.session(sid)
    # One accountant gathers the searches of the whole validation. It keeps the call limits and drops the
    # limits on a run's time, tokens and cost, which were never applied across a validation.
    limits = replace(ai.current().budget or RunBudget.from_env(), max_seconds=None, max_run_tokens=None,
                     max_cost_micro_usd=None)
    with accounting.run("studio", author=actor, domain=s["domain"], limits=limits) as meter, \
            runlog.record("studio", meter, user={"name": actor, "role": role}, domain=s["domain"], cs_id=s["cs_id"],
                          session=sid, transport="background",
                          input={"task": "validate", "text": f"Validate {s['title']}"}) as run:
        results = validate_session(sid, token, actor)
        run.finish("ok", {"passed": results["passed"], "mode": results["retrieval_mode"],
                          "queries": [{"name": r["query"], "mode": r["mode"],
                                       "outcome": "passed" if report_passed(r) else "failed",
                                       "limitation": r.get("limitation")} for r in results["queries"]],
                          "regression_failures": len(results["regression_failures"])},
                   outcome="passed" if results["passed"] else "repair_required", checked=len(results["queries"]))


def work(sid, token, task, actor, role=None):
    span = ai.current().telemetry.start_call(f"studio.workflow.{task}", "workflow", input={"session": sid})
    try:
        if task == "analyze":
            analyze(sid, token, actor, role)
        else:
            validate_recorded(sid, token, actor, role)
        span.finish(output={"session": sid})
    except Exception as exc:
        span.finish(error=type(exc).__name__)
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
        if action == "cancel" and s["cs_id"] and drafts.selective(s):
            selection = drafts.Selection.load(sid)
            selection.withdraw(s, actor["name"])
        elif action == "cancel" and s["cs_id"]:
            with db.managed(s["cs_id"]):
                store.update_change_set(s["cs_id"], status="cancelled")
    return details(sid)


def approve(sid, revision, actor):
    permit(actor, "reviewer")
    with catalog_transaction():
        s = db.session(sid)
        check(s, revision, {"ready"})
        changed_base(s)
        shared = drafts.selective(s)
        if shared and s["report"]["draft_revision"] != refs.digest(drafts.target(s["cs_id"]).elements):
            raise Stale("The draft changed since validation. Refresh findings and validate again.")
        if not s["report"]["passed"] or any(d["status"] != "resolved" for d in required_decisions(s)):
            raise ValueError("Validation and business review must be complete")
        with db.managed(s["cs_id"]):
            with catalog_conn() as c:
                chosen = T.studio_selected_proposals
                owned = set(c.column(sa.select(chosen.c.proposal_id).where(chosen.c.session_id == sid)))
            for p in store.list_proposals(s["cs_id"]):
                if shared and (p["status"] != "pending" or p["id"] not in owned):
                    continue
                store.decide_proposal(p["id"], "accept", actor["name"], "reviewer")
            if not shared:
                store.review_change_set(s["cs_id"], actor["name"], "reviewer", "approve")
        approval = {"by": actor["name"], "at": store.now(), "revision": revision,
                    "digest": approval_digest(s)}
        db.update(sid, "approved", actor["name"], approval=approval, state="approved")
    return details(sid)


def approval_digest(s):
    if drafts.selective(s):
        return fingerprint([refs.digest(store.get_model(s["cs_id"]).elements), s["decisions"], s["report"]])
    return draft_digest(s["cs_id"], s["decisions"], s["report"])


def check_release(s, actor):
    check(s, s["revision"], {"approved"})
    changed_base(s)
    if s["approval"]["digest"] != approval_digest(s):
        raise Stale("The draft changed. Validate and approve this revision again.")
    records = {i["artifact"]: i for i in db.items(s["id"])}
    draft = store.get_model(s["cs_id"])
    reports = [r for r in s["report"]["queries"] if r["mode"] != "evidence_only"]
    tables = {r["query"]: records[draft.get("verified_query", r["query"])["artifact"]]["analysis"]["tables"] for r in reports}
    if not reports:
        return
    metadata = active_source().metadata({t for names in tables.values() for t in names})
    for r in reports:
        names = {t.casefold() for t in tables[r["query"]]}
        if schema_signature([t for t in metadata if t["name"].casefold() in names]) != r["schema_hash"]:
            with catalog_transaction():
                check(db.session(s["id"]), s["revision"], {"approved"})
                db.update(s["id"], "schema_changed", actor, {"query": r["query"]}, state="repair_required",
                          approval=None, report=None, error="Source bindings changed. Analyze again before publication.")
            raise Stale("Source bindings changed after validation. Analyze again before publication.")


def publish(sid, revision, actor):
    permit(actor, "reviewer")
    s = db.session(sid)
    if s["state"] == "published":
        return details(sid)
    check(s, revision, {"approved"})
    cs = s["cs_id"]
    sessions = db.shared_sessions(cs) if drafts.selective(s) else [sid]
    checkpoints = {key: db.session(key) for key in sessions}
    for candidate in checkpoints.values():
        check_release(candidate, actor["name"])
    with catalog_transaction(), catalog_conn() as c:
        if db.session(sid)["state"] == "published":
            return details(sid)
        if drafts.selective(s) and db.shared_sessions(cs) != sessions:
            raise Stale("The set of sessions contributing to this draft changed.")
        for key, prior in checkpoints.items():
            current = db.session(key)
            check(current, prior["revision"], {"approved"})
            changed_base(current)
            if current["approval"]["digest"] != approval_digest(current):
                raise Stale("This change set needs a new revision approval")
        with db.managed(cs):
            if drafts.selective(s) and any(r["decision"] == "request_changes" for r in store.get_change_set(cs)["reviews"]):
                raise ValueError("Resolve the change set's requested changes before publication.")
            if store.list_proposals(cs):
                version = store.publish_change_set(cs, actor["name"])
                store.sync_corrections_on_publish(cs)
            else:
                version = store.published_version()
                store.update_change_set(cs, status="published", published_version=version)
        model = store.published_model()
        docs = {d["ref"] for d in documents(model, [])}
        for key, reviewed in checkpoints.items():
            for r in reviewed["report"]["queries"]:
                q = model.get("verified_query", r["query"])
                if "verified_query:" + q["name"] not in docs:
                    raise ValueError("Published query is missing from retrieval projection")
                c.upsert(T.studio_releases, {"version": version, "query_id": q["name"], "signature": signature(model, q),
                                             "schema_hash": r["schema_hash"], "session_id": key})
            db.update(key, "published", actor["name"], {"version": version, "changeset": cs}, state="published")
    return details(sid)
