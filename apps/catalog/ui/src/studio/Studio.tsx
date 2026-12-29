import { BookOpen, Database, FileCode, GitBranch, HardDrive, Layers, MessageSquare, Network, Sigma } from "../ui/icons";
import { Alert, Card, EmptyState, Link, LinkCard, ListRow, LoadState, Page, PageHeader, Pager, StatTile, Tabs, Toolbar } from "../ui";
import { useState } from "react";
import { api, qs } from "../api";
import { selectionFromRef, useApp, useLoad, useStudioFocus } from "../state";
import { Import } from "./Import";
import { SessionPage } from "./Session";
import { date, objectPath, ObjectDetail, pretty, Status, type Overview } from "./shared";
import { CreateObject, ObjectEditor, SourcePicker } from "./ObjectEditor";
import { SqlTools } from "./SqlTools";
import { FILTERS, landingPath, landingView, sessionFilters } from "./Navigation";

function Library({ selected }: { selected: string }) {
  const { domain, csId, model } = useApp();
  const selection = selectionFromRef(selected);
  const selectedObject = selection && model.elements[selection.kind]?.[selection.id];
  useStudioFocus(selectedObject ? { label: selectedObject.label || selectedObject.question, domain: selectedObject.domain,
    ref: selected, query: selection.kind === "verified_query" ? selectedObject : undefined } : undefined);
  const [q,setQ] = useState(""), [kind,setKind] = useState("verified_query");
  const [mode,setMode] = useState(""), [offset,setOffset] = useState(0);
  const [data, reload, , err] = useLoad(() => api.get("/api/studio/library" + qs({ q, kind, domain, mode, offset, cs_id:csId, limit:30 })), [q,kind,domain,mode,offset,csId]);
  const route = (ref: string) => "studio/library/" + encodeURIComponent(ref);
  return <Page className="studio"><PageHeader title="Query library and catalog" back={<Link path="studio">Knowledge Studio</Link>} meta={csId ? "Catalog and changes in " + csId : "Published catalog"} />
    <Toolbar><input placeholder="Search catalog definitions…" aria-label="Search catalog definitions" value={q} onChange={e => {setQ(e.target.value);setOffset(0);}}/>
      <select aria-label="Object type" value={kind} onChange={e => {setKind(e.target.value);setOffset(0);setMode("");}}>
        <option value="">All objects</option>{["verified_query","metric","dataset","relationship","concept","value_mapping"].map(v => <option key={v} value={v}>{pretty(v)}</option>)}</select>
      {kind === "verified_query" && <select aria-label="Implementation mode" value={mode} onChange={e => {setMode(e.target.value);setOffset(0);}}>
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
const HEADLINES: [string, string, string, typeof Database][] = [
  ["dataset", "Datasets", "datasets", Database], ["concept", "Business concepts", "domain", Layers],
  ["metric", "Metrics", "metrics", Sigma], ["query", "Queries", "queries", FileCode]];
const EXPLORE: [string, string, string, typeof Database][] = [
  ["studio/library", "Query library and catalog", "Search every definition and reviewed query.", FileCode],
  ["technical", "Source metadata", "Tables, columns and keys of the source.", HardDrive],
  ["model", "Dataset relationships", "The model as a diagram.", Network],
  ["ask", "Ask", "Put a question to the catalog and inspect its answer.", MessageSquare],
  ["changesets", "Publication history", "Change sets and published versions.", GitBranch]];

function Landing() {
  const { user, domain, model, csId, route, go } = useApp();
  const [data, reload, , error] = useLoad<Overview>(() => api.get("/api/studio"+qs({domain, cs_id: csId})), [domain, csId]);
  const { filter, offset: requested } = landingView(route.query);
  if (error || !data) return <Page className="studio"><LoadState error={error} retry={reload}/></Page>;
  const view = FILTERS[filter];
  const sessions = data.sessions.filter(s => view === "all" || (view === "attention" ? s.open || s.state === "failed" || s.state === "repair_required" :
    !["published","cancelled"].includes(s.state)));
  const offset = requested < sessions.length ? requested : 0;
  const pending = Object.values(data.pending || {}).some(n => n > 0);
  const outstanding = data.sessions.filter(s => !["cancelled","published"].includes(s.state) && (s.open || s.error || s.state === "ready"));
  const author = ["developer","reviewer"].includes(user.role);
  return <Page className="studio"><PageHeader title="Knowledge Studio"
    meta={[model.elements.domain[domain]?.label, `Catalog v${data.version}`].filter(Boolean).join(" · ")}
    actions={author && <>
      <Link path="studio/import" variant="primary">Add queries</Link>
      <Link path="studio/create" variant="default">Create object</Link>
      <Link path="studio/compare" variant="default">Compare variants</Link>
    </>} />
    <section aria-labelledby="studio-published"><div className="section-heading"><h2 id="studio-published">Published knowledge</h2>
      {pending && <Link className="small" path={`changesets/${csId}`}>Review change set {csId}</Link>}</div>
      <div className="stat-tiles">{HEADLINES.map(([key, label, path, Icon]) =>
        <StatTile key={key} icon={Icon} value={(data.counts[key] ?? 0).toLocaleString()} label={label} path={path}
          hint={(data.pending?.[key] ?? 0) > 0 ? `+${data.pending![key]} in ${csId}, counted once it is merged` : undefined} />)}</div></section>
    {outstanding.length > 0 && <Alert className="cluster between">
      <span>{outstanding.length} {outstanding.length === 1 ? "session needs" : "sessions need"} attention: decisions to review, an analysis to repair or a final review.</span>
      <Link path="studio/inbox">Open decision inbox</Link></Alert>}
    <section aria-labelledby="studio-sessions"><div className="section-heading"><h2 id="studio-sessions">Modeling sessions</h2>
      <Tabs segmented label="Filter sessions" tabs={sessionFilters} active={filter} onChange={tab => go(landingPath(tab as keyof typeof FILTERS, 0))}/></div>
      <Card as="div" className="flush">{sessions.length ? sessions.slice(offset,offset+30).map(s => <ListRow key={s.id}>
        <span className="row-title"><Link path={`studio/${s.id}/${s.open ? "review" : s.state === "ready" || s.state === "approved" ? "publish" : "queries"}`}>{s.title}</Link>
          <small>{s.total} {s.total === 1 ? "query" : "queries"} · Updated {date(s.updated_at)}{s.error ? " · Analysis needs attention" : s.open ? ` · ${s.open} ${s.open === 1 ? "decision" : "decisions"} to review` : ""}</small></span>
        <Status value={s.state}/></ListRow>) :
        <EmptyState icon={BookOpen} title={data.sessions.length ? "No sessions in this view" : "No modeling sessions yet"}
          action={author && !data.sessions.length && <Link path="studio/import" variant="default" size="small">Start a session</Link>}>
          {data.sessions.length ? "Choose another filter to see the rest." : "A session starts with a business question and its SQL."}</EmptyState>}</Card>
      <Pager offset={offset} total={sessions.length} set={next => go(landingPath(filter, next))}/></section>
    <section aria-labelledby="studio-explore"><div className="section-heading"><h2 id="studio-explore">Explore knowledge</h2></div>
      <div className="link-cards">{EXPLORE.map(([path, title, text, Icon]) => <LinkCard key={path} path={path} icon={Icon} title={title}>{text}</LinkCard>)}</div></section></Page>;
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
