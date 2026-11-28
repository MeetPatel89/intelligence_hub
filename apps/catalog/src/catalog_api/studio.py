"""Knowledge Studio HTTP boundary. All mutations carry a session revision."""
import csv
import io
import json
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile

from ihub_semantic import ai, config, refs, store
from ihub_semantic.diff import diff
from ihub_semantic.studio import persistence as db, workflow
from ihub_semantic.studio.contracts import dependencies
from .auth import editor

router = APIRouter(prefix="/api/studio", tags=["Knowledge Studio"], dependencies=[Depends(editor)])


@router.get("")
def overview(domain: str | None = None):
    return workflow.overview(domain)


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
    return [{"question": r.get("question") or "", "sql": r.get("sql") or "",
             "connection": r.get("connection") or config.CONNECTION, "dialect": r.get("dialect") or dialect,
             **({"expected": r["expected"]} if r.get("expected") is not None else {})} for r in rows]


@router.post("/sessions", status_code=201)
def create(body: db.Start, actor=Depends(editor)):
    return workflow.start(body, actor)


@router.get("/sessions/{sid}")
def session(sid: str):
    return workflow.details(sid)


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
        return ["dataset:" + eid] + (["vocabulary:" + body["values"]] if body.get("values") else [])
    if section == "relationships":
        return ["dataset:" + eid, "dataset:" + body["to"]]
    return dependencies(kind, body)


@router.get("/object")
def object_detail(ref: str, session_id: str | None = None):
    published = store.published_model()
    cs = db.session(session_id)["cs_id"] if session_id else None
    model = store.get_model(cs) if cs else published
    doc = refs.body_of(model, ref)
    if doc is None:
        raise HTTPException(404, "Definition not found")
    kind, eid, _, _ = refs.parse(ref)
    def label(r):
        value = refs.body_of(model, r) or {}
        return {"ref": r, "label": value.get("label") or value.get("question") or r}
    before = refs.body_of(published, ref)
    return {"ref": ref, "body": doc, "changes": diff(before, doc), "before": before,
            "upstream": [label(r) for r in neighborhood(model, ref)],
            "downstream": [label(r) for r in refs.all_refs(model) if ref in neighborhood(model, r)],
            "history": store.element_history(kind, eid), "decisions": store.list_decisions(ref)}


@router.get("/library")
def library(q: str = "", domain: str | None = None, kind: str | None = None, mode: str | None = None,
            offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
    model = store.published_model()
    rows = []
    for k in ("reference_query", "concept", "rule", "dataset", "vocabulary"):
        if kind and k != kind:
            continue
        for body in model.all(k):
            if domain and body.get("domain") and body["domain"] != domain:
                continue
            d = body.get("definition") or {}
            if mode and d.get("mode", "evidence_only") != mode:
                continue
            label = body.get("label") or body.get("question") or body["id"]
            text = [label, body.get("description", ""), *d.get("questions", []), *d.get("dependencies", []),
                    d.get("scope", ""), d.get("connection", ""), *body.get("aliases", [])]
            if q and q.casefold() not in " ".join(text).casefold():
                continue
            rows.append({"ref": f"{k}:{body['id']}", "type": (body.get("contract") or {}).get("kind", k), "label": label,
                         "mode": d.get("mode", "evidence_only") if k == "reference_query" else None})
    rows.sort(key=lambda r: (r["label"].casefold(), r["ref"]))
    return {"total": len(rows), "rows": rows[offset:offset+limit]}
