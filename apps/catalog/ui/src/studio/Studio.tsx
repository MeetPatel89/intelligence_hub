import { useState } from "react";
import { api, qs } from "../api";
import { selectionFromRef, useApp, useLoad, useStudioFocus } from "../state";
import { Import } from "./Import";
import { SessionPage } from "./Session";
import { date, href, objectPath, Link, Load, ObjectDetail, Pager, pretty, Status, type Overview } from "./shared";
import { CreateObject, ObjectEditor, SourcePicker } from "./ObjectEditor";
import { SqlTools } from "./SqlTools";
import "./studio.css";

function Library({ selected }: { selected: string }) {
  const { domain, csId, model } = useApp();
  const selection = selectionFromRef(selected);
  const selectedObject = selection && model.elements[selection.kind]?.[selection.id];
  useStudioFocus(selectedObject ? { label: selectedObject.label || selectedObject.question, domain: selectedObject.domain,
    ref: selected, query: selection.kind === "reference_query" ? selectedObject : undefined } : undefined);
  const [q,setQ] = useState(""), [kind,setKind] = useState("reference_query");
  const [mode,setMode] = useState(""), [offset,setOffset] = useState(0);
  const [data, reload, , err] = useLoad(() => api.get("/api/studio/library" + qs({ q, kind, domain, mode, offset, cs_id:csId, limit:30 })), [q,kind,domain,mode,offset,csId]);
  const route = (ref: string) => "studio/library/" + encodeURIComponent(ref);
  return <div className="studio"><Link path="studio">Knowledge Studio</Link><header><h1>Query library and catalog</h1><p>{csId ? "Catalog and changes in "+csId : "Published catalog"}</p></header>
    <div className="studio-toolbar"><input placeholder="Search catalog definitions…" aria-label="Search catalog definitions" value={q} onChange={e => {setQ(e.target.value);setOffset(0);}}/>
      <select aria-label="Object type" value={kind} onChange={e => {setKind(e.target.value);setOffset(0);setMode("");}}>
        <option value="">All objects</option>{["reference_query","dataset","rule","concept","vocabulary"].map(v => <option key={v} value={v}>{pretty(v)}</option>)}</select>
      {kind === "reference_query" && <select aria-label="Implementation mode" value={mode} onChange={e => {setMode(e.target.value);setOffset(0);}}>
        <option value="">All implementations</option>{["fully_modeled","verified_sql_backed","evidence_only"].map(v => <option key={v} value={v}>{pretty(v)}</option>)}</select>}</div>
    {err || !data ? <Load error={err} retry={reload}/> : <><div className="studio-panel flush">{data.rows.length ? data.rows.map(row =>
      <div className="studio-list-row" key={row.ref}><div><Link path={route(row.ref)}>{row.label}</Link><small>{pretty(row.type)}</small></div>
        {row.mode && <small>{pretty(row.mode)}</small>}</div>) : <p className="studio-empty">No definitions match this search.</p>}</div>
      <Pager offset={offset} total={data.total} set={setOffset}/></>}
    {selected && <><Link path={objectPath(selected,route(selected),csId)}>Open object editor</Link>
      <ObjectDetail key={selected} cs={csId} objectRef={selected} path={route}/></>}
  </div>;
}
function Inbox() {
  const {domain} = useApp();
  const [offset, setOffset] = useState(0);
  const [data, reload, , error] = useLoad(() => api.get("/api/studio/inbox" + qs({domain,offset,limit:30})), [domain,offset]);
  return <div className="studio"><Link path="studio">Knowledge Studio</Link><h1>Decision inbox</h1>
    {error || !data ? <Load error={error} retry={reload}/> : <>
      <div className="studio-panel flush">{data.rows.length ? data.rows.map(d => <div className="studio-list-row" key={d.session+d.id}>
        <div><Link path={`studio/${d.session}/review/${d.id}`}>{d.title}</Link><small>{d.session_title} · {pretty(d.role)}{d.status === "assigned" && " · "+d.note}</small></div>
        <Status value={d.status}/></div>) : <p className="studio-empty">All decisions have been resolved.</p>}</div>
      <Pager offset={offset} total={data.total} set={setOffset}/></>}</div>;
}
function Landing() {
  const { user, domain, model } = useApp();
  const [data, reload, , error] = useLoad<Overview>(() => api.get("/api/studio"+qs({domain})), [domain]);
  const [offset,setOffset] = useState(0), [filter,setFilter] = useState("active");
  if (error || !data) return <div className="studio"><Load error={error} retry={reload}/></div>;
  const sessions = data.sessions.filter(s => filter === "all" || (filter === "attention" ? s.open || s.state === "failed" || s.state === "repair_required" :
    !["published","cancelled"].includes(s.state)));
  const outstanding = data.sessions.filter(s => !["cancelled","published"].includes(s.state) && (s.open || s.error || s.state === "ready"));
  return <div className="studio"><header className="studio-landing-head"><div>{model.elements.domain[domain]?.label && <span className="studio-context">{model.elements.domain[domain].label}</span>}
    <h1>Knowledge Studio</h1><p>Build and maintain the business knowledge your data agent uses.</p></div>
    {["developer","reviewer"].includes(user.role) && <div className="studio-toolbar"><Link path="studio/import" primary>Add queries</Link><Link path="studio/create">Create object</Link><Link path="studio/compare">Compare variants</Link></div>}</header>
    <section className="studio-panel"><div className="studio-section-title"><h2>Published knowledge</h2><small>Catalog v{data.version}</small></div>
      <div className="studio-metrics">{Object.entries({dataset:"Datasets",concept:"Business concepts",metric:"Metrics",query:"Queries"}).map(([k,l]) =>
        <div key={k}><strong>{data.counts[k]}</strong><span>{l}</span></div>)}</div></section>
    <section><div className="studio-section-title"><h2>Modeling sessions</h2><select aria-label="Filter sessions" value={filter} onChange={e => {setFilter(e.target.value);setOffset(0);}}>
      <option value="active">In progress</option><option value="attention">Needs attention</option><option value="all">All sessions</option></select></div>
      {sessions.length ? <div className="studio-panel flush">{sessions.slice(offset,offset+30).map(s => <div className="studio-list-row" key={s.id}>
        <div><Link path={`studio/${s.id}/${s.open ? "review" : s.state === "ready" || s.state === "approved" ? "publish" : "queries"}`}>{s.title}</Link>
          <small>{s.total} {s.total === 1 ? "query" : "queries"} · Updated {date(s.updated_at)}</small></div><Status value={s.state}/></div>)}</div> :
        <div className="studio-empty">{data.sessions.length ? "No sessions in this view." : "Your first modeling session starts with a business question and its SQL."}</div>}
      <Pager offset={offset} total={sessions.length} set={setOffset}/></section>
    {outstanding.length > 0 && <section><div className="studio-section-title"><h2>Needs attention</h2><Link path="studio/inbox">Open decision inbox</Link></div><div className="studio-panel flush">{outstanding.slice(0,10).map(s =>
      <div className="studio-list-row" key={s.id}><Link path={`studio/${s.id}/${s.open ? "review" : s.error ? "queries" : "publish"}`}>{s.title}</Link>
        <small>{s.error ? "Analysis needs attention" : s.open ? `${s.open} decisions to review` : "Ready for final review"}</small></div>)}</div></section>}
    <section><h2>Explore knowledge</h2><div className="studio-explore">{[["studio/library","Query library and catalog"],["technical","Source metadata"],["model","Dataset relationships"],
      ["verify","Verify and ask"],["changesets","Publication history"]].map(([url,title]) => <a key={url} href={href(url)}>{title}<span aria-hidden="true">↗</span></a>)}</div></section></div>;
}
export function Studio() {
  const { route } = useApp();
  const [,id,stage,item] = route.parts;
  if (!id) return <Landing/>;
  if (id === "compare" || id === "evidence") return <SqlTools compare={id === "compare"}/>;
  if (id === "inbox") return <Inbox/>;
  if (id === "import") return <Import/>;
  if (id === "create") return stage?<ObjectEditor key={route.parts.join("/") + route.query} createType={stage}/>:<CreateObject/>;
  if (id === "source") return <SourcePicker/>;
  if (id === "object") return <ObjectEditor key={route.parts.join("/") + route.query} objectRef={decodeURIComponent(stage || "")}/>;
  if (id === "library") return <Library selected={decodeURIComponent(stage || "")}/>;
  return <SessionPage key={id} id={id} stage={stage || "queries"} selected={decodeURIComponent(item || "")}/>;
}
