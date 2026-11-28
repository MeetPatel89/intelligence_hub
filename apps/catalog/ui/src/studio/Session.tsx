import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp, useLoad } from "../state";
import { Import } from "./Import";
import { Advanced, date, href, Link, Load, ObjectDetail, Pager, pretty, SqlBlock, Status,
  type Decision, type Workspace } from "./shared";

const stages = ["queries", "findings", "review", "validate", "publish"];
type Act = (path: string, body?: object) => Promise<void>;
type StageProps = { s: Workspace; act: Act; busy: boolean; selected: string };
const path = (s: Workspace, stage: string, id?: string) => `studio/${s.id}/${stage}${id ? "/" + encodeURIComponent(id) : ""}`;

function ArtifactDetail({ sid, id }: { sid: string; id: string }) {
  const [item, reload, , err] = useLoad(() => api.get(`/api/studio/sessions/${sid}/queries/${id}`), [sid,id]);
  if (err || !item || item.artifact !== id) return <Load error={err} retry={reload}/>;
  return <section className="studio-panel"><h2>{item.questions[0]}</h2><p>{item.connection} · {pretty(item.dialect)}</p>
    <Advanced title="Original SQL"><SqlBlock sql={item.sql}/></Advanced>
    {item.expected && <Advanced title="Supplied expected result"><pre>{JSON.stringify(item.expected,null,2)}</pre></Advanced>}
    {item.analysis && <><p>Source assets: {item.analysis.tables.join(", ") || "None bound"}</p>
      {[...item.analysis.errors, ...item.analysis.restrictions].map(v => <p key={v} className="studio-alert">{v}</p>)}
      <Advanced title="SQL structure and source bindings"><pre>{JSON.stringify({scopes:item.analysis.scopes, metadata:item.metadata, ast:item.analysis.ast}, null, 2)}</pre></Advanced>
      <Advanced title="Semantic observations"><p>{pretty(item.inference.status)}</p>{item.inference.observations.map((o, i) => <section key={i}><h3>{o.label}</h3><p>{o.meaning}</p><p>{o.uncertainty}</p><small>SQL evidence nodes {o.ast_nodes.join(", ")}</small></section>)}</Advanced></>}
  </section>;
}
function Queries({ s, act, busy, selected }: StageProps) {
  const { user } = useApp();
  const editable = ["developer","reviewer"].includes(user.role);
  const running = ["analyzing","validating"].includes(s.state);
  const open = !["published","cancelled"].includes(s.state);
  return <><div className="studio-section-title"><h2>Queries</h2><div className="studio-toolbar">
    {editable && open && !running && <Link path={path(s,"import")}>Add queries</Link>}
    {editable && open && !running && <button className="btn primary" disabled={busy} onClick={() => act("analyze")}>
      {s.state === "paused" ? "Resume analysis" : s.analyzed ? "Analyze again" : "Analyze queries"}</button>}
    {editable && running && <button className="btn" disabled={busy} onClick={() => act("control/pause")}>Pause</button>}
  </div></div>
  <p role="status">{s.analyzed} of {s.total} queries analyzed{s.state === "analyzing" && s.analyzed === s.total ? " · Consolidating definitions" : ""}</p>
  <div className="studio-panel flush">{s.queries.map(q => <div className="studio-list-row" key={q.artifact}>
    <div><Link path={path(s,"queries",q.artifact)}>{q.questions[0]}</Link><small>{q.connection} · {q.dialect.toUpperCase()}{q.inference_status && ["inference_failed","context_limit"].includes(q.inference_status) && " · Semantic inference needs attention"}</small></div>
    <Status value={q.issues.length ? "needs_attention" : q.complete ? "analyzed" : "registered"}/></div>)}</div>
  {selected && <ArtifactDetail key={selected} sid={s.id} id={selected}/>}
  {editable && open && <Advanced title="Session controls"><button className="btn" disabled={busy} onClick={() => {
    if (window.confirm("Close this modeling session and cancel its unpublished change set?")) act("control/cancel");
  }}>Cancel session</button></Advanced>}</>;
}
function Findings({ s, selected }: StageProps) {
  const [text, setText] = useState(""), [group, setGroup] = useState(""), [action,setAction] = useState("");
  const [query,setQuery] = useState(""), [review,setReview] = useState(""), [offset,setOffset] = useState(0);
  const rows = s.findings.filter(f => (f.label+" "+f.ref).toLowerCase().includes(text.toLowerCase()) &&
    (!group || f.type === group || f.layer === group) && (!action || f.action === action) && (!query || f.queries.includes(query)) &&
    (!review || (review === "conflict" ? f.evidence.conflicting_evidence : s.decisions.some(d => d.status !== "resolved" && d.affected.includes(f.ref)))));
  const target = s.findings.find(f => f.ref === selected);
  const route = (r: string) => path(s,"findings",r);
  return <><h2>Findings</h2><div className="studio-toolbar">
    <input aria-label="Search findings" placeholder="Search definitions…" value={text} onChange={e => {setText(e.target.value);setOffset(0);}}/>
    <select aria-label="Knowledge type" value={group} onChange={e => {setGroup(e.target.value);setOffset(0);}}><option value="">All definitions</option>
      {[...new Set(["business","logical","technical",...s.findings.map(f => f.type)])].map(k => <option key={k} value={k}>{pretty(k)}</option>)}</select>
    <select aria-label="Proposed action" value={action} onChange={e => {setAction(e.target.value);setOffset(0);}}><option value="">All actions</option>
      {["create","update","reuse"].map(k => <option key={k} value={k}>{pretty(k)}</option>)}</select>
    <select aria-label="Review status" value={review} onChange={e => {setReview(e.target.value);setOffset(0);}}><option value="">All review states</option><option value="open">Needs review</option><option value="conflict">Conflicting evidence</option></select>
    <select aria-label="Source query" value={query} onChange={e => {setQuery(e.target.value);setOffset(0);}}><option value="">All source queries</option>
      {s.findings.filter(f => f.type === "reference_query").map(q => <option key={q.ref} value={q.ref.slice(16)}>{q.label}</option>)}</select>
  </div>
  {rows.length ? <div className="studio-scroll"><table className="studio-table"><thead><tr><th>Definition</th><th>Proposed action</th><th>Evidence</th></tr></thead>
    <tbody>{rows.slice(offset,offset+30).map(f => <tr key={f.ref}><td><Link path={route(f.ref)}>{f.label}</Link><small>{pretty(f.type)}</small></td>
      <td>{pretty(f.action)}</td><td>{f.queries.length} {f.queries.length === 1 ? "query" : "queries"}{f.evidence.conflicting_evidence && " · Conflict"}</td></tr>)}</tbody></table></div> :
    <p className="studio-empty">{s.findings.length ? "No findings match these filters." : "Findings appear when analysis finishes."}</p>}
  <Pager offset={offset} total={rows.length} set={setOffset}/>
  {selected && <><ObjectDetail key={selected} objectRef={selected} sid={s.id} path={route}/>
    {target && <Advanced title="Supporting evidence"><p>{Object.entries(target.evidence).filter(([,v]) => v).map(([k]) => pretty(k)).join(" · ")}</p>
      {target.queries.map(id => <p key={id}><Link path={route("reference_query:"+id)}>{s.findings.find(f => f.ref === "reference_query:"+id)?.label || id}</Link></p>)}
      {target.limitations?.map(v => <p key={v}>{v}</p>)}</Advanced>}</>}
  </>;
}
function DecisionCard({ s, d, act, busy }: {s: Workspace; d: Decision; act: Act; busy: boolean}) {
  const { user } = useApp();
  const [choice,setChoice] = useState(d.choice || Object.keys(d.options)[0]), [note,setNote] = useState(d.note);
  const [dimensions,setDimensions] = useState<string[]>(d.dimensions || []);
  const qualified = [d.role,"reviewer"].includes(user.role);
  const allowed = qualified || ["assign","defer","unknown"].includes(choice);
  const closed = !["awaiting_review","ready","approved","repair_required"].includes(s.state);
  return <section className="studio-panel decision-card"><Status value={d.status}/><h2>{d.title}</h2><p>{d.detail}</p>
    <small>Decision owner · {pretty(d.role)}{d.actor ? " · Last response by " + d.actor : ""}</small>
    <form onSubmit={e => {e.preventDefault();act("decisions/"+d.id,{choice,note,dimensions:["metric","reusable"].includes(choice) ? dimensions : []});}}><fieldset disabled={busy || closed}><legend>Interpretation</legend>
      {Object.entries(d.options).map(([id,label]) => <label className="studio-option" key={id}><input type="radio" name="choice" checked={choice === id}
        disabled={!qualified} onChange={() => setChoice(id)}/>{label}</label>)}
      {Object.entries({assign:"Assign to a business owner",defer:"Defer the decision",unknown:"Record as unknown"}).map(([id,label]) =>
        <label className="studio-option" key={id}><input type="radio" name="choice" checked={choice === id} onChange={() => setChoice(id)}/>{label}</label>)}
      {d.dimension_options && ["metric","reusable"].includes(choice) && <Advanced title="Allow grouping by a counting field">
        {Object.entries(d.dimension_options).map(([fid,label]) => <label key={fid} className="studio-option"><input type="checkbox"
          disabled={!qualified} checked={dimensions.includes(fid)} onChange={e => setDimensions(e.target.checked ? [...dimensions,fid] : dimensions.filter(x => x !== fid))}/>{label}</label>)}
      </Advanced>}
      <label>{choice === "assign" ? "Assignee" : choice === "correct" ? "Corrected interpretation" : "Review note"}<textarea rows={2} maxLength={2000}
        value={note} onChange={e => setNote(e.target.value)} required={["assign","correct"].includes(choice)}/></label>
      <button className="btn primary" disabled={!allowed}>{busy ? "Saving…" : "Save decision"}</button></fieldset></form>
    <Advanced title={`Evidence and affected definitions (${d.queries.length} source queries)`}>
      {[...new Set([...d.queries.map(q => "reference_query:"+q),...d.affected])].map(r => <p key={r}><Link path={path(s,"findings",r)}>{s.findings.find(f => f.ref === r)?.label || r}</Link></p>)}
    </Advanced></section>;
}
function Review({ s, selected, act, busy }: StageProps) {
  const current = s.decisions.find(d => d.id === selected) || s.decisions.find(d => d.status !== "resolved") || s.decisions[0];
  return <><div className="studio-section-title"><h2>Review decisions</h2><small>{s.decisions.length-s.open} of {s.decisions.length} resolved</small></div>
    {current ? <div className="studio-review"><nav aria-label="Decision queue">{s.decisions.map(d => <a aria-current={d.id === current.id ? "true" : undefined}
      key={d.id} href={href(path(s,"review",d.id))}>{d.title}<small>{pretty(d.status)}</small></a>)}</nav>
      <DecisionCard key={current.id+current.status+(current.choice || "")} d={current} s={s} act={act} busy={busy}/></div> :
      <p className="studio-empty">{s.analyzed === s.total ? "There are no business decisions to resolve." : "Decisions appear after analysis."}</p>}</>;
}
function Validate({ s, act, busy, selected }: StageProps) {
  const {user} = useApp();
  const report = s.report, query = report?.queries.find(r => r.query === selected);
  return <><div className="studio-section-title"><h2>Validation</h2>{["developer","reviewer"].includes(user.role) &&
    <button className="btn primary" disabled={busy || s.open > 0 || !["ready","awaiting_review","repair_required","approved"].includes(s.state)}
      onClick={() => act("validate")}>Run validation</button>}</div>
    {s.open > 0 && <p><Link path={path(s,"review")}>Resolve {s.open} open decisions</Link> before validating.</p>}
    {!report ? <p role="status" className="studio-empty">{s.state === "validating" ? "Checking bindings, compiling queries and comparing source results…" : "Validation has not run for this revision."}</p> :
      <><p><Status value={report.passed ? "passed" : "failed"}/> · {date(report.at)}</p>
        <div className="studio-scroll"><table className="studio-table"><thead><tr><th>Query</th><th>Structure</th><th>Reference</th><th>Equivalence</th><th>Business test</th></tr></thead>
          <tbody>{report.queries.map(r => <tr key={r.query}><td><Link path={path(s,"validate",r.query)}>{s.findings.find(f => f.ref === "reference_query:"+r.query)?.label || r.query}</Link>
            <small>{pretty(r.mode)}</small></td><td>{pretty(r.structural)}</td><td>{pretty(r.reference)}</td><td>{pretty(r.equivalence)}</td><td>{pretty(r.business_test || "not_run")}</td></tr>)}</tbody></table></div>
        {query && <section className="studio-panel"><h3>Reference comparison</h3><p>{query.snapshot || "No comparison snapshot"} · {query.rows ?? "—"} result rows</p>
          {query.snapshot && query.execution_dialect && query.reference_dialect !== query.execution_dialect &&
            <p>Compared on {query.execution_dialect.toUpperCase()} using the source adapter’s translation of {query.reference_dialect?.toUpperCase()}.</p>}
          {query.reference_count !== undefined && <p>Reference count <b>{query.reference_count}</b> · Compiled count <b>{query.compiled_count ?? "—"}</b></p>}
          {Object.entries(query.group_tests || {}).map(([fid,outcome]) => <p key={fid}>Group by {fid} · {pretty(outcome)}</p>)}
          {query.holdouts?.map(h => <p key={h.question}>{h.question} · Expected {h.expect}, observed {h.outcome} · {h.passed ? "Passed" : "Failed"}</p>)}
          {query.limitation && <p className="studio-alert">{query.limitation}</p>}
          {query.compiled_sql && <Advanced title="Executable SQL"><SqlBlock sql={query.compiled_sql}/></Advanced>}</section>}
        <Advanced title="Source checks and regression results">{[...report.structural,...report.profiling].map((i,n) => <p key={n}><b>{pretty(i.level)}</b> · {i.message}</p>)}
          {report.profiles?.map(p => <p key={p.ref}><Link path={path(s,"findings",p.ref)}>{pretty(p.kind)}</Link> · {p.kind === "lookup_multiplicity" ?
            `Up to ${p.max_matches} rows per key across ${p.keys_seen} keys.` : `${p.unmapped_non_null} unmapped non-null values across ${p.rows} rows.`} {p.limitation}</p>)}
          <p>{report.regression_failures.length} catalog regression failures</p></Advanced></>}
  </>;
}
function Publish({ s, act, busy }: StageProps) {
  const {user} = useApp();
  const done = s.state === "published", reviewer = user.role === "reviewer";
  return <><h2>{done ? `Published in catalog v${s.change_set?.published_version}` : "Publish knowledge model"}</h2>
    {done && <p>Reviewed definitions are available in the catalog. Validated executable queries are available to the answering agent.</p>}
    <div className="studio-metrics">{["create","update","reuse"].map(a => <div key={a}><strong>{s.findings.filter(f => f.action === a).length}</strong><span>{pretty(a)}</span></div>)}</div>
    <section className="studio-panel"><h3>Readiness</h3>{[
      ["Business decisions",s.open ? `${s.open} open` : s.cs_id ? "Complete" : "Not run"],
      ["Source validation and regressions",s.report ? s.report.passed ? "Passed" : "Failed" : "Not run"],
      ["Catalog baseline", done ? `Published v${s.change_set?.published_version}` : s.current_version === s.base_version ? `Current at v${s.base_version}` : "Changed · analyze again"],
      ["Exact revision approval",s.approval ? `Approved by ${s.approval.by}` : "Awaiting reviewer"],
    ].map(([label,value]) => <div className="studio-list-row" key={label}><span>{label}</span><b>{value}</b></div>)}</section>
    {s.cs_id && <Advanced title="Review proposed changes"><Link path={`changesets/${s.cs_id}`}>Open catalog change set</Link>
      {s.findings.map(f => <p key={f.ref}>{pretty(f.action)} · <Link path={path(s,"findings",f.ref)}>{f.label}</Link></p>)}</Advanced>}
    {!done && <div className="studio-toolbar"><button className="btn" disabled={busy || !reviewer || s.state !== "ready" || s.base_version !== s.current_version}
      onClick={() => act("approve")}>Approve this revision</button><button className="btn primary"
      disabled={busy || !reviewer || s.state !== "approved" || s.base_version !== s.current_version} onClick={() => act("publish")}>Publish model</button>
      {!reviewer && <small>A reviewer approves and publishes this revision.</small>}</div>}
    {done && <Link path="studio/library">Open query library</Link>}
  </>;
}

export function SessionPage({ id, stage, selected }: { id:string; stage:string; selected:string }) {
  const { refreshAll } = useApp();
  const [s, reload, loading, error] = useLoad<Workspace>(() => api.get("/api/studio/sessions/"+id), [id]);
  const [busy,setBusy] = useState(false), [issue,setIssue] = useState("");
  const running = s && ["analyzing","validating"].includes(s.state);
  useEffect(() => {
    if (!running || loading || error) return;
    const timer = window.setTimeout(reload, 900);
    return () => window.clearTimeout(timer);
  }, [running,loading,error,s?.revision]);
  if (error || !s || s.id !== id) return <div className="studio"><Load error={error} retry={reload}/></div>;
  if (stage === "import") return <Import session={s} onSaved={reload}/>;
  const act: Act = async (action, extra = {}) => {
    setBusy(true);setIssue("");
    try { await api.post(`/api/studio/sessions/${id}/${action}`, { revision:s.revision,...extra });
      if (action === "publish") refreshAll();
    } catch(e:any) {setIssue(e.message);} finally {setBusy(false); reload();}
  };
  let current = stages.includes(stage) ? stage : "queries";
  const Component = {queries:Queries,findings:Findings,review:Review,validate:Validate,publish:Publish}[current] || Queries;
  return <div className="studio"><Link path="studio">Knowledge Studio</Link>
    <header><div className="studio-section-title"><h1>{s.title}</h1><Status value={s.state}/></div>
      <p>{s.domain} · {s.owner} · Saved {date(s.updated_at)}</p></header>
    <nav className="studio-stages" aria-label="Modeling stages">{stages.map(v => <a key={v} aria-current={v === current ? "page" : undefined}
      href={href(path(s,v))}>{pretty(v)}{v === "review" && s.open > 0 && <small>{s.open}</small>}</a>)}</nav>
    {(issue || s.error) && <p role="alert" className="studio-alert">{issue || s.error}</p>}
    {s.current_version !== s.base_version && s.state !== "published" && <p className="studio-alert">The catalog advanced to v{s.current_version}. Reconcile it from the Queries stage.</p>}
    <Component s={s} act={act} busy={busy} selected={selected}/>
  </div>;
}
