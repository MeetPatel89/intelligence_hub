import { Alert, Button, Card, Disclosure, Field, Link, LoadState, Page, PageHeader } from "../ui";
import { useRef, useState, type FormEvent } from "react";
import { api, qs } from "../api";
import { EditorScope, useApp, useLoad, useStudioFocus } from "../state";
import { DatasetEditor } from "../pages/DatasetEditor";
import { Technical } from "../pages/Technical";
import { VocabEditor } from "../VocabEditor";
import { findingKey } from "../workbench";
import { DefinitionForm } from "./DefinitionForm";
import { BaseQueryForm } from "./BaseQueryForm";
import { peekBaseQuery } from "./handoff";
import { datasetsOf, refOf } from "../model";
import { ObjectDetail, objectPath, pretty, SqlBlock, type Workspace } from "./shared";

const labels = {metric:"Metric", concept:"Business concept", value_mapping:"Value mapping",
  verified_query:"Verified query (reviewed SQL)", dataset:"Dataset from a source table",
  base_query:"Base query (a SELECT agents can filter)", field:"Dataset field",
  relationship:"Relationship", domain:"Domain"} as const;
type ObjectType = keyof typeof labels;
const slug = (label:string) => label.trim().toLowerCase().replace(/[^a-z0-9]+/g,"_").replace(/^_+|_+$/g,"");
const objectKind = (type:string) => type;

export function CreateObject() {
  const { model, domain, csId, go, user, route } = useApp();
  const requested = route.query.get("type") as ObjectType | null;
  const [type,setType] = useState<ObjectType>(requested && requested in labels ? requested : "concept");
  const [name,setName] = useState(""), [dataset,setDataset] = useState("");
  const seed = type==="base_query" ? peekBaseQuery() : null;
  const [issue,setIssue] = useState("");
  const datasets = datasetsOf(model, domain);
  const nested = type==="field" || type==="relationship";
  const create = (event:FormEvent) => {
    event.preventDefault(); setIssue("");
    if (type==="dataset") return go("studio/source");
    if (nested) return go(objectPath(refOf(model, dataset),"studio/create",csId)+"&tab="+(type==="field"?"Fields":"Relationships"));
    const id=slug(name);
    // Datasets and base queries share one namespace: relationships and metrics name either.
    if (!id || model.elements[objectKind(type)]?.[id] || (type==="base_query" && model.elements.dataset?.[id])) {setIssue("Choose a name with an unused identifier.");return;}
    go("studio/create/"+type+qs({name,cs:csId}));
  };
  return <Page className="studio"><PageHeader title="Create object" back={<Link path="studio">Knowledge Studio</Link>} />
    <p>{domain ? model.elements.domain[domain]?.label : "Choose a domain in the header, or create one here."} · {csId || "New change set on save"}</p>
    <form className="stack" onSubmit={create}><fieldset className="stack" disabled={!["developer","reviewer"].includes(user.role)}>
      <Field>Object type<select value={type} onChange={e=>{setType(e.target.value as ObjectType);setIssue("");}}>
        {Object.entries(labels).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></Field>
      {nested ? <Field>Dataset<select required value={dataset} onChange={e=>setDataset(e.target.value)}><option value="">Choose a dataset…</option>
        {datasets.map(ds=><option key={ds.name} value={ds.name}>{ds.label}</option>)}</select></Field> :
        type!=="dataset" && <Field>{type==="verified_query"?"Business question":"Name"}<input required value={name} onChange={e=>setName(e.target.value)}/></Field>}
      {seed && <p>The editor will start with the SQL {seed.from ? <>from {seed.from}</> : "you chose"}.</p>}
      {issue && <p role="alert">{issue}</p>}
      <Button type="submit" variant="primary" disabled={!domain && type!=="domain"}>{type==="dataset" ? "Choose source table" : "Open editor"}</Button>
    </fieldset></form></Page>;
}

export function SourcePicker() {
  const {go} = useApp();
  return <Page className="studio"><div className="page-back"><Link path="studio/create">Return to Create object</Link></div>
    <Technical onCreated={(id,cs)=>go(objectPath("dataset:"+id,"studio",cs))}/></Page>;
}

function initialObject(type:string,name:string,domain:string,dialect:string) {
  const id=slug(name);
  if(type==="domain") return {name:id,label:name,description:"",owners:{business:[],developer:[],reviewer:[]},identifier_default:null};
  if(type==="value_mapping") return {name:id,domain,label:name,description:"",values:[]};
  if(type==="verified_query") return {name:id,domain,question:name,questions:[],sql:"",dialect,parameters:[],status:"draft"};
  if(type==="concept") return {name:id,domain,label:name,description:"",category:"concept",bindings:[]};
  if(type==="base_query") return {name:id,domain,label:name,description:"",row_meaning:"",source:"",dialect,
    primary_key:[],unique_keys:[],fields:[],settings:{default_columns:[]}};
  return {name:id,domain,label:name,description:"",dataset:null,expression:{sql:"COUNT(*)"},datatype:"Integer"};
}

export function ObjectEditor({objectRef,createType}: {objectRef?:string;createType?:string}) {
  const app = useApp();
  const {route,csId,model,go,user,status,domain} = app;
  const sid=route.query.get("session") || undefined;
  const origin=route.query.get("from") || (createType?"studio/create":"studio");
  const name=route.query.get("name") || "";
  const targetRef=objectRef || objectKind(createType!)+":"+slug(name);
  const [parent,...parts]=targetRef.split("/");
  const colon=parent.indexOf(":"), kind=parent.slice(0,colon), id=parent.slice(colon+1);
  const requestedCs=route.query.get("cs");
  const evidence=route.query.get("evidence"), optionIndex=Number(route.query.get("option"));
  const expectedRevision=route.query.get("revision");
  const requestKey=useRef(crypto.randomUUID());
  const [issue,setIssue]=useState(""), [busy,setBusy]=useState(false);
  const [data,reload,,error]=useLoad(async()=>{
    const session: Workspace | null=sid?await api.get("/api/studio/sessions/"+sid):null;
    const targetCs=session?.cs_id ?? requestedCs;
    if(evidence) {
      const snapshot=await api.get("/api/model"+qs({cs:targetCs}));
      if(snapshot.draft_revision!==expectedRevision) throw Error("The draft changed. Return to SQL evidence to refresh this suggestion.");
      const {workbench}=app;
      const result=workbench.result && workbench.scope===JSON.stringify([targetCs,domain]) && workbench.revision===expectedRevision
        ? workbench.result : await api.post("/api/extract",{...workbench.query,cs_id:targetCs,domain});
      const finding=result.findings.find(f=>f.id===evidence), option=finding?.options[optionIndex];
      if(!option) throw Error("The query or suggestion changed. Return to SQL evidence to choose the current object.");
      const preview=await api.post("/api/extract/preview",{cs_id:targetCs,ref:targetRef,option,draft_revision:expectedRevision});
      for(const entry of preview.bodies) snapshot.elements[entry.kind][entry.id]=entry.body;
      const detail={...preview.detail,source_queries:[{id:finding.id,...workbench.query}]};
      return {session,snapshot,detail,targetCs,option,finding};
    }
    const [snapshot,detail]=await Promise.all([
      sid ? api.get(`/api/studio/sessions/${sid}/model`) : api.get("/api/model"+qs({cs:targetCs})),
      createType ? Promise.resolve(null) : api.get("/api/studio/object"+qs({ref:targetRef,session_id:sid,cs_id:targetCs}))
    ]);
    return {session,snapshot,detail,targetCs,option:null,finding:null};
  },[sid,targetRef,requestedCs,createType,evidence,optionIndex,expectedRevision]);
  const body = data?.detail?.body;
  const sourceQueries = data?.detail?.source_queries;
  const activeSource = sid && app.studioSource?.session === sid ? app.studioSource.query : undefined;
  useStudioFocus(data && !error ? {
    label: body?.label || body?.question || name || id,
    ref: createType ? undefined : targetRef,
    domain: body?.domain || data.session?.domain || domain,
    csId: data.session && ["published", "cancelled"].includes(data.session.state) ? undefined : data.targetCs,
    query: kind === "verified_query" && body?.sql ? body : activeSource || (sourceQueries?.length === 1 ? sourceQueries[0] : undefined),
  } : undefined);
  const returnLabel=origin.includes("/findings")?"Return to findings":origin==="studio/create"?"Return to Create object":
    origin.startsWith("studio/evidence")?"Return to SQL evidence":"Return to Knowledge Studio";
  if(error || !data) return <Page className="studio"><Link path={origin}>{returnLabel}</Link><LoadState retry={reload} error={error}/></Page>;
  const {session:s,snapshot,detail,targetCs,option,finding}=data;
  const doc=createType?initialObject(createType,name,domain,status.dialect):snapshot.elements[kind]?.[id];
  const stageLabel = createType || detail?.in_draft===false ? "Create in change set" :
    option || s?.findings.some(f=>f.ref===targetRef && f.action==="update" && !s.staged?.includes(parent)) ? "Stage proposed changes" : undefined;
  const mismatch=csId!==targetCs;
  const closed=s && (!s.staged || !["awaiting_review","ready","approved","repair_required"].includes(s.state));
  const editable=!mismatch && !closed && ["developer","reviewer"].includes(user.role);
  const destination=(ref:string,cs=targetCs,proposed=true)=>{
    const path=objectPath(ref,origin,cs,sid);
    return proposed && option?.proposals.some(p=>p.kind+":"+p.element_id===ref.split("/")[0])
      ? path+"&evidence="+encodeURIComponent(evidence!)+"&option="+optionIndex+"&revision="+expectedRevision : path;
  };
  const reopen="studio/import?copy="+sid;
  const scopeModel={...model,...snapshot,elements:{...snapshot.elements,
    ...(createType && {[kind]:{...snapshot.elements[kind],[id]:doc}})}};
  const save=async(k:string,eid:string,after:any,_summary?:string,extra?:object) => {
    if (!editable || busy) return;
    setIssue(""); setBusy(true);
    try {
      let cs=targetCs;
      const editedRef=k+":"+eid;
      if(option?.proposals.some(p=>p.kind===k && p.element_id===eid)) {
        const proposals=option.proposals.map(p=>p.kind===k && p.element_id===eid ? {...p,after} : p);
        const res=await api.post("/api/extract/apply",{cs_id:cs,option:{...option,proposals},draft_revision:expectedRevision,
          evidence:[app.workbench.query.question,...finding.evidence.filter(e=>typeof e==="string")]});
        cs=res.change_set_id;
        app.setWorkbench(w=>w.query!==app.workbench.query ? w : {...w,scope:JSON.stringify([cs,domain]),revision:null,
          decisions:{...w.decisions,[findingKey(finding)]:option.label}});
      } else if(s?.findings.some(f=>f.ref===editedRef)) {
        const res=await api.post(`/api/studio/sessions/${sid}/stage`,{revision:s.revision,draft_revision:s.draft_revision,
          refs:[editedRef],after});
        cs=res.cs_id;
      } else {
        const existing=createType ? null : snapshot.elements[k]?.[eid] ?? null;
        const res=await api.post("/api/edit",{cs_id:cs,kind:k,element_id:eid,after,base:existing,...extra});
        cs=res.change_set_id;
      }
      app.setCsId(cs,targetCs); await app.reloadModel(cs); app.refreshAll(); reload();
      if(k==="domain") app.setDomain(eid);
      app.toast("Saved to "+cs);
      if(createType || option || requestedCs!==cs) go(destination(targetRef,cs,false));
    } catch(e:any){setIssue(e.message);}
    finally{setBusy(false);}
  };
  const analyze=async(body:any)=>{
    const query={connection:body.connection || status.connection,
      dialect:body.dialect,sql:body.sql,question:body.question};
    const session=await api.post("/api/studio/sessions",{staging:"selective",cs_id:targetCs,title:body.question.slice(0,180),
      domain:body.domain,domain_label:scopeModel.elements.domain[body.domain]?.label || body.domain,scope:body.scope || "",
      request_key:requestKey.current,queries:[query]});
    go("studio/"+session.id+"/queries");
    if(session.state==="draft") {
      try {await api.post(`/api/studio/sessions/${session.id}/analyze`,{revision:session.revision});app.refreshAll();}
      catch(e:any){app.toast("Query saved. "+e.message,"err");}
    }
  };
  const tab=route.query.get("tab") || (parts[0]==="fields"?"Fields":parts[0]==="relationships"?"Relationships":"Overview");
  const routePath=(path:string)=>{
    if(path.startsWith("datasets/")) {
      const [ds,params]=path.slice(9).split("?");
      return destination("dataset:"+ds)+"&tab="+encodeURIComponent(new URLSearchParams(params).get("tab") || "Overview");
    }
    return path;
  };
  const title=detail?.body?.label || doc?.label || doc?.question || id;
  return <Page className="studio">
    <PageHeader title={title} back={<Link path={origin}>{returnLabel}</Link>}
      meta={`${pretty(kind)} · ${targetCs || "New draft on first save"}`} />
    {mismatch && (!s || !["published","cancelled"].includes(s.state)) && <Alert>The header shows a different draft.{" "}
      <Button onClick={()=>app.setCsId(targetCs)}>Use {targetCs || "published catalog"}</Button></Alert>}
    {s && !s.staged && <p><Link path={reopen}>Reopen inputs in selected change set</Link> to edit these findings.</p>}
    {issue && <Alert tone="danger" role="alert">{issue}</Alert>}
    {s?.draft_changed && editable && <Alert>The draft has changed. <Link path={origin}>Return to refresh findings</Link>.</Alert>}
    {option && <p>Saving applies “{option.label}” to this draft.</p>}
    {doc && editable && <EditorScope overrides={{model:scopeModel,edit:save,go:path=>go(routePath(path)),routePath,proposed:stageLabel,domain:doc.domain || domain}}>
      <fieldset className="studio-object-form" disabled={busy || s?.draft_changed}>
        {kind==="dataset" ? <DatasetEditor id={id} tab={tab} focus={parts.join("/")} scoped/> :
         kind==="base_query" && createType ? <BaseQueryForm initial={doc} stageLabel={stageLabel} save={body=>save(kind,id,body)}/> :
         kind==="base_query" ? <DatasetEditor id={id} tab={tab} focus={parts.join("/")} scoped/> :
         kind==="value_mapping" ? <VocabEditor vocabId={id} standalone/> :
         <DefinitionForm key={targetRef+JSON.stringify(doc)} kind={kind} initial={doc} create={!!createType} stageLabel={stageLabel}
           save={body=>save(kind,id,body)} analyze={analyze}/>}
      </fieldset></EditorScope>}
    {detail && <><Card className="stack"><h2>Related objects</h2>
      <div className="cluster">{detail.upstream.length ? detail.upstream.map(v=><Link key={v.ref} path={destination(v.ref)}>{v.label}</Link>) : <small>No upstream definitions.</small>}</div>
    </Card>{!!detail.source_queries?.length && <Disclosure title="Source query evidence">{detail.source_queries.map(q=><section key={q.id}>
      <h3>{q.question}</h3><SqlBlock sql={q.sql}/></section>)}</Disclosure>}
      {!editable || kind==="technical" ? <ObjectDetail objectRef={targetRef} sid={sid} cs={targetCs} path={destination} detail={detail}/> :
        <Disclosure title="Definition details and history"><ObjectDetail objectRef={targetRef} sid={sid} cs={targetCs} path={destination} detail={detail}/></Disclosure>}</>}
  </Page>;
}
