import { ArrowRight } from "../ui/icons";
import { Card, EmptyState, Link, ListRow, LoadState, Metric, Page, PageHeader, Toolbar } from "../ui";
import { useState } from "react";
import { api, qs } from "../api";
import { selectionFromRef, useApp, useLoad, useStudioFocus } from "../state";
import { Import } from "./Import";
import { SessionPage } from "./Session";
import { date, objectPath, ObjectDetail, Pager, pretty, Status, type Overview } from "./shared";
import { CreateObject, ObjectEditor, SourcePicker } from "./ObjectEditor";
import { SqlTools } from "./SqlTools";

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
  return <Page className="studio"><PageHeader title="Query library and catalog" back={<Link path="studio">Knowledge Studio</Link>} meta={csId ? "Catalog and changes in " + csId : "Published catalog"} />
    <Toolbar><input placeholder="Search catalog definitions…" aria-label="Search catalog definitions" value={q} onChange={e => {setQ(e.target.value);setOffset(0);}}/>
      <select aria-label="Object type" value={kind} onChange={e => {setKind(e.target.value);setOffset(0);setMode("");}}>
        <option value="">All objects</option>{["reference_query","dataset","base_query","relationship","rule","concept","value_mapping"].map(v => <option key={v} value={v}>{pretty(v)}</option>)}</select>
      {kind === "reference_query" && <select aria-label="Implementation mode" value={mode} onChange={e => {setMode(e.target.value);setOffset(0);}}>
        <option value="">All implementations</option>{["fully_modeled","verified_sql_backed","evidence_only"].map(v => <option key={v} value={v}>{pretty(v)}</option>)}</select>}</Toolbar>
    {err || !data ? <LoadState error={err} retry={reload}/> : <><Card as="div" className="flush">{data.rows.length ? data.rows.map(row =>
      <ListRow key={row.ref}><div><Link path={route(row.ref)}>{row.label}</Link><small>{pretty(row.type)}</small></div>
        {row.mode && <small>{pretty(row.mode)}</small>}</ListRow>) : <EmptyState>No definitions match this search.</EmptyState>}</Card>
      <Pager offset={offset} total={data.total} set={setOffset}/></>}
    {selected && <><Link path={objectPath(selected,route(selected),csId)}>Open object editor</Link>
      <ObjectDetail key={selected} cs={csId} objectRef={selected} path={route}/></>}
  </Page>;
}
function Inbox() {
  const {domain} = useApp();
  const [offset, setOffset] = useState(0);
  const [data, reload, , error] = useLoad(() => api.get("/api/studio/inbox" + qs({domain,offset,limit:30})), [domain,offset]);
  return <Page className="studio"><PageHeader title="Decision inbox" back={<Link path="studio">Knowledge Studio</Link>} />
    {error || !data ? <LoadState error={error} retry={reload}/> : <>
      <Card as="div" className="flush">{data.rows.length ? data.rows.map(d => <ListRow key={d.session+d.id}>
        <div><Link path={`studio/${d.session}/review/${d.id}`}>{d.title}</Link><small>{d.session_title} · {pretty(d.role)}{d.status === "assigned" && " · "+d.note}</small></div>
        <Status value={d.status}/></ListRow>) : <EmptyState>All decisions have been resolved.</EmptyState>}</Card>
      <Pager offset={offset} total={data.total} set={setOffset}/></>}</Page>;
}
function Landing() {
  const { user, domain, model, csId } = useApp();
  const [data, reload, , error] = useLoad<Overview>(() => api.get("/api/studio"+qs({domain, cs_id: csId})), [domain, csId]);
  const [offset,setOffset] = useState(0), [filter,setFilter] = useState("active");
  if (error || !data) return <Page className="studio"><LoadState error={error} retry={reload}/></Page>;
  const sessions = data.sessions.filter(s => filter === "all" || (filter === "attention" ? s.open || s.state === "failed" || s.state === "repair_required" :
    !["published","cancelled"].includes(s.state)));
  const LABELS = {dataset:["dataset","datasets"],concept:["business concept","business concepts"],metric:["metric","metrics"],query:["query","queries"]};
  const pending = Object.entries(data.pending || {}).filter(([,n]) => n > 0)
    .map(([k,n]) => `${n} ${LABELS[k as keyof typeof LABELS][n === 1 ? 0 : 1]}`);
  const outstanding = data.sessions.filter(s => !["cancelled","published"].includes(s.state) && (s.open || s.error || s.state === "ready"));
  return <Page className="studio"><PageHeader title="Knowledge Studio"
    meta={model.elements.domain[domain]?.label}
    actions={["developer","reviewer"].includes(user.role) && <>
      <Link path="studio/import" variant="primary">Add queries</Link>
      <Link path="studio/create" variant="default">Create object</Link>
      <Link path="studio/compare" variant="default">Compare variants</Link>
    </>} />
    <Card><div className="section-heading"><h2>Published knowledge</h2><small>Catalog v{data.version}</small></div>
      <div className="metrics">{Object.entries({dataset:"Datasets",concept:"Business concepts",metric:"Metrics",query:"Queries"}).map(([k,l]) =>
        <Metric key={k} label={l}>{data.counts[k]}</Metric>)}</div>
      {pending.length > 0 && <p className="muted small">{csId} adds {pending.join(", ")} that will count once it is merged.{" "}
        <Link path={`changesets/${csId}`}>Review change set</Link></p>}</Card>
    <section><div className="section-heading"><h2>Modeling sessions</h2><select aria-label="Filter sessions" value={filter} onChange={e => {setFilter(e.target.value);setOffset(0);}}>
      <option value="active">In progress</option><option value="attention">Needs attention</option><option value="all">All sessions</option></select></div>
      {sessions.length ? <Card as="div" className="flush">{sessions.slice(offset,offset+30).map(s => <ListRow key={s.id}>
        <div><Link path={`studio/${s.id}/${s.open ? "review" : s.state === "ready" || s.state === "approved" ? "publish" : "queries"}`}>{s.title}</Link>
          <small>{s.total} {s.total === 1 ? "query" : "queries"} · Updated {date(s.updated_at)}</small></div><Status value={s.state}/></ListRow>)}</Card> :
        <EmptyState>{data.sessions.length ? "No sessions in this view." : "Your first modeling session starts with a business question and its SQL."}</EmptyState>}
      <Pager offset={offset} total={sessions.length} set={setOffset}/></section>
    {outstanding.length > 0 && <section><div className="section-heading"><h2>Needs attention</h2><Link path="studio/inbox">Open decision inbox</Link></div><Card as="div" className="flush">{outstanding.slice(0,10).map(s =>
      <ListRow key={s.id}><Link path={`studio/${s.id}/${s.open ? "review" : s.error ? "queries" : "publish"}`}>{s.title}</Link>
        <small>{s.error ? "Analysis needs attention" : s.open ? `${s.open} decisions to review` : "Ready for final review"}</small></ListRow>)}</Card></section>}
    <section><h2>Explore knowledge</h2><div className="cluster">{[["studio/library","Query library and catalog"],["technical","Source metadata"],["model","Dataset relationships"],
      ["verify","Verify and ask"],["changesets","Publication history"]].map(([url,title]) => <Link key={url} path={url} className="cluster">{title}<ArrowRight className="inline-icon" aria-hidden="true" /></Link>)}</div></section></Page>;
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
