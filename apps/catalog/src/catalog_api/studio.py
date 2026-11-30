"""Knowledge Studio HTTP boundary. All mutations carry a session revision."""
import csv
import io
import json
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile

from ihub_semantic import ai, config, refs, store
from ihub_semantic.describe import describe_change
from ihub_semantic.diff import diff
from ihub_semantic.studio import drafts, persistence as db, workflow
from ihub_semantic.deps import dependencies
from .auth import editor

router = APIRouter(prefix="/api/studio", tags=["Knowledge Studio"], dependencies=[Depends(editor)])


@router.get("")
def overview(domain: str | None = None, cs_id: str | None = None):
    return workflow.overview(domain, cs_id)


@router.post("/preview")
def preview(file: UploadFile = File(...), dialect: Literal["tsql", "sqlite"] = Form("tsql")):
    content = file.file.read(2_000_001)
    if len(content) > 2_000_000:
        raise ValueError("Upload files of at most 2 MB")
    text = content.decode("utf-8-sig")
    ext = (file.filename or "").rpartition(".")[-1].lower()
    if ext == "sql":
        rows = [{"sql": text}]
    elif ext == "csv":
        rows = list(csv.DictReader(io.StringIO(text)))
    elif ext == "json":
        rows = json.loads(text)
        if isinstance(rows, dict):
            rows = rows.get("queries", [rows])
    else:
        raise ValueError("Choose a SQL, CSV or JSON file")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64 or any(not isinstance(r, dict) for r in rows):
        raise ValueError("Use a list of 1 to 64 question and SQL records")
    if any(not isinstance(r.get(k, ""), (str, type(None))) for r in rows for k in ("question", "sql", "connection", "dialect")):
        raise ValueError("Questions, SQL, source and dialect must be text")
    return [{"question": r.get("question") or "", "sql": r.get("sql") or "",
             "connection": r.get("connection") or config.CONNECTION, "dialect": r.get("dialect") or dialect,
             **{k: r[k] for k in ("expected","holdouts") if r.get(k) is not None}} for r in rows]


@router.post("/sessions", status_code=201)
def create(body: db.Start, actor=Depends(editor)):
    return workflow.start(body, actor)


@router.get("/sessions/{sid}")
def session(sid: str):
    return workflow.details(sid)


@router.get("/sessions/{sid}/model")
def preview_model(sid: str):
    session = db.session(sid)
    cs = store.get_change_set(session["cs_id"]) if session["cs_id"] else None
    if cs and cs["status"] == "published":
        return store.model_at_version(cs["published_version"]).to_json()
    current = store.get_model(session["cs_id"])
    return drafts.Selection.load(sid).preview(current).to_json()


@router.post("/sessions/{sid}/queries")
def append(sid: str, body: db.Append, actor=Depends(editor)):
    return workflow.append(sid, body, actor)


@router.get("/sessions/{sid}/queries/{aid}")
def artifact(sid: str, aid: str):
    item = next((i for i in db.items(sid) if i["artifact"] == aid), None)
    if not item:
        raise HTTPException(404, "Query artifact not found in this session")
    return item


@router.get("/sessions/{sid}/events")
def events(sid: str, after: int = Query(0, ge=0)):
    db.session(sid)
    return db.events(sid, after)


@router.post("/sessions/{sid}/decisions/{did}")
def decide(sid: str, did: str, body: db.DecisionInput, actor=Depends(editor)):
    return workflow.decide(sid, did, body, actor)


@router.post("/sessions/{sid}/stage")
def stage(sid: str, body: db.StageInput, actor=Depends(editor)):
    return workflow.stage_findings(sid, body, actor)


def launch(sid, revision, task, actor, tasks):
    token = workflow.reserve(sid, revision, task, actor)
    services = ai.current()
    def worker():
        with ai.use(services):
            workflow.work(sid, token, task, actor["name"])
    tasks.add_task(worker)
    return workflow.summary(db.session(sid))


@router.post("/sessions/{sid}/analyze", status_code=202)
def analyze(sid: str, body: db.Revision, tasks: BackgroundTasks, actor=Depends(editor)):
    return launch(sid, body.revision, "analyze", actor, tasks)


@router.post("/sessions/{sid}/validate", status_code=202)
def validate(sid: str, body: db.Revision, tasks: BackgroundTasks, actor=Depends(editor)):
    return launch(sid, body.revision, "validate", actor, tasks)


@router.post("/sessions/{sid}/approve")
def approve(sid: str, body: db.Revision, actor=Depends(editor)):
    return workflow.approve(sid, body.revision, actor)


@router.post("/sessions/{sid}/publish")
def publish(sid: str, body: db.Revision, actor=Depends(editor)):
    return workflow.publish(sid, body.revision, actor)


@router.post("/sessions/{sid}/control/{action}")
def control(sid: str, action: Literal["pause", "cancel"], body: db.Revision, actor=Depends(editor)):
    return workflow.control(sid, action, body.revision, actor)


def neighborhood(model, ref):
    kind, eid, section, _ = refs.parse(ref)
    body = refs.body_of(model, ref)
    if not body:
        return []
    if section == "fields":
        return [f"{kind}:{eid}"] + ([f"value_mapping:{body['value_mapping']}"] if body.get("value_mapping") else [])
    if kind == "relationship":
        return [model.ref(body["from"]), model.ref(body["to"])]
    if kind == "dataset":
        return ["technical:" + body["source"].split(".")[-1]]
    return [d for d in dependencies(model, kind, body) if not d.startswith("domain:")]


@router.get("/object")
def object_detail(ref: str, session_id: str | None = None, cs_id: str | None = None):
    published = store.published_model()
    session = db.session(session_id) if session_id else None
    cs = session["cs_id"] if session else cs_id
    change_set = store.get_change_set(cs) if cs else None
    model = (store.model_at_version(change_set["published_version"]) if change_set and change_set["status"] == "published"
             else store.get_model(cs) if cs else published)
    current = refs.body_of(model, ref)
    if session and drafts.selective(session) and session["state"] not in ("published", "cancelled"):
        model = drafts.Selection.load(session_id).preview(model)
    base = store.model_at_version(change_set["base_version"]) if change_set else published
    return describe_object(model, ref, base, current, session)


def describe_object(model, ref, base, current, session=None):
    session_id = session["id"] if session else None
    doc = refs.body_of(model, ref)
    if ref.startswith("technical:"):
        from ihub_semantic.sources import active_source
        name = ref.removeprefix("technical:")
        assets = ([t for i in db.items(session_id) for t in (i["metadata"] or [])] if session_id else active_source().metadata({name}))
        doc = next(({**t, "id": t["name"], "label": t["name"]} for t in assets if t["name"] == name), None)
    if doc is None:
        raise HTTPException(404, "Definition not found")
    kind, eid, _, _ = refs.parse(ref)
    def label(r):
        value = refs.body_of(model, r) or {}
        return {"ref": r, "label": value.get("label") or value.get("question") or r}
    before = doc if kind == "technical" else refs.body_of(base, ref)
    changes = diff(before, doc)
    validation = None
    if kind == "reference_query" and doc.get("definition"):
        if session_id:
            verification = db.session(session_id)["report"]
        else:
            from ihub_semantic.studio.provenance import receipt
            attestation = receipt(model, doc)
            verification = db.session(attestation["session_id"])["report"] if attestation else None
        validation = next((r for r in (verification or {}).get("queries", []) if r["query"] == eid), None)
    evidence = next((f["queries"] for f in session["findings"] if f["ref"] == ref), []) if session else []
    return {"ref": ref, "body": doc, "in_draft": current is not None, "validation": validation, "changes": changes, "before": before,
            "source_queries": [{k: q[k] for k in ("id", "question", "sql", "dialect")} for qid in evidence
                               if (q := model.get("reference_query", qid))],
            "descriptions": [describe_change(kind, before, doc, change) for change in changes],
            "upstream": [label(r) for r in neighborhood(model, ref)],
            "downstream": [label(r) for r in refs.all_refs(model) if ref in neighborhood(model, r)],
            "history": store.element_history(kind, eid), "decisions": store.list_decisions(ref)}


@router.get("/library")
def library(q: str = "", domain: str | None = None, kind: str | None = None, mode: str | None = None, cs_id: str | None = None,
            offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
    model = store.get_model(cs_id)
    rows = []
    for k in ("reference_query", "concept", "rule", "dataset", "base_query", "relationship", "value_mapping"):
        if kind and k != kind:
            continue
        for body in model.all(k):
            if domain and body.get("domain") and body["domain"] != domain:
                continue
            d = body.get("definition") or {}
            if mode and d.get("mode", "evidence_only") != mode:
                continue
            eid = body.get("name") or body["id"]
            label = body.get("label") or body.get("question") or eid
            text = [label, eid, body.get("description", ""), *d.get("questions", []), *d.get("dependencies", []),
                    d.get("scope", ""), d.get("connection", ""), *body.get("aliases", []),
                    *((body.get("ai_context") or {}).get("synonyms", [])),
                    *((refs.body_of(model, r) or {}).get("label", "") for r in d.get("dependencies", []))]
            if q and q.casefold() not in " ".join(text).casefold():
                continue
            rows.append({"ref": f"{k}:{eid}", "type": (body.get("contract") or {}).get("kind", k), "label": label,
                         "mode": d.get("mode", "evidence_only") if k == "reference_query" else None})
    rows.sort(key=lambda r: (r["label"].casefold(), r["ref"]))
    return {"total": len(rows), "rows": rows[offset:offset+limit]}


@router.get("/inbox")
def inbox(domain: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
    from ihub_semantic.db import catalog_conn
    with catalog_conn() as c:
        scope = """FROM studio_sessions s, json_each(s.decisions) d
                   WHERE s.state NOT IN ('cancelled','published') AND (? IS NULL OR s.domain=?)
                   AND json_extract(d.value,'$.status') != 'resolved'"""
        count = c.execute("SELECT count(*) " + scope, (domain, domain)).fetchone()[0]
        rows = c.execute("SELECT s.id,s.title,d.value " + scope +
                         " ORDER BY s.updated_at DESC, s.id, d.key LIMIT ? OFFSET ?", (domain, domain, limit, offset))
        return {"total": count, "rows": [{"session": r["id"], "session_title": r["title"], **json.loads(r["value"])} for r in rows]}


@router.get("/sessions/{sid}/events/stream")
async def event_stream(sid: str, request: Request, after: int = Query(0, ge=0)):
    import asyncio
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import StreamingResponse
    await run_in_threadpool(db.session, sid)
    last_id = request.headers.get("Last-Event-ID", "")
    cursor = max(after, int(last_id)) if last_id.isdecimal() else after
    async def generate():
        nonlocal cursor
        while not await request.is_disconnected():
            batch = await run_in_threadpool(db.events, sid, cursor)
            for event in batch:
                cursor = event["seq"]
                yield f"id: {cursor}\nevent: progress\ndata: {json.dumps(event)}\n\n"
            if len(batch) == 100:
                continue
            current = await run_in_threadpool(db.session, sid)
            if current["state"] not in ("analyzing", "validating") and not batch:
                break
            if not batch:
                yield ": waiting\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
