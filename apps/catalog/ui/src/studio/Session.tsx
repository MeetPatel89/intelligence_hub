import { useDialogs } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp, useLoad, useStudioFocus } from "../state";
import { Import } from "./Import";
import { Advanced, date, href, Link, Load, objectPath, ObjectDetail, Pager, pretty, SqlBlock, Status,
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
  const { confirm } = useDialogs();
  const { user } = useApp();
  const editable = ["developer","reviewer"].includes(user.role);
  const running = ["analyzing","validating"].includes(s.state);
  const open = !["published","cancelled"].includes(s.state);
  return <><div className="studio-section-title"><h2>Queries</h2><div className="studio-toolbar">
    {s.analyzed > 0 && <Link path={path(s,"findings")}>Review findings</Link>}
    {editable && open && !running && <Link path={path(s,"import")}>Add queries</Link>}
    {editable && open && !running && <button className="btn primary" disabled={busy} onClick={() => act("analyze")}>
      {s.state === "paused" ? "Resume analysis" : s.analyzed ? "Analyze again" : "Analyze queries"}</button>}
    {editable && running && <button className="btn" disabled={busy} onClick={() => act("control/pause")}>Pause</button>}
  </div></div>
  <p role="status">{s.analyzed} of {s.total} queries analyzed{s.state === "analyzing" && s.analyzed === s.total ? " · Consolidating definitions" : ""}</p>
  <div className="studio-panel flush">{s.queries.map(q => <div className="studio-list-row" key={q.artifact}>
    <div><Link path={path(s,"queries",q.artifact)}>{q.questions[0]}</Link><small>{q.connection} · {q.dialect.toUpperCase()}{q.inference_status && ["inference_failed","inferred_partial","context_limit"].includes(q.inference_status) && (" · " + (q.inference_detail || "Semantic inference needs attention"))}</small></div>
    <Status value={q.issues.length ? "needs_attention" : q.complete ? "analyzed" : "registered"}/></div>)}</div>
  {selected && <ArtifactDetail key={selected} sid={s.id} id={selected}/>}
  {editable && open && <Advanced title="Session controls"><button className="btn" disabled={busy} onClick={async () => {
    const message = s.staged ? "Close this session and withdraw its staged findings?" : "Close this modeling session and cancel its unpublished change set?";
    if (await confirm({ title: "Cancel session", message, action: "Cancel session", destructive: true })) act("control/cancel");
  }}>Cancel session</button></Advanced>}</>;
}
function useFindingState<T,>(key: string, initial: T) {
  const [value,setValue] = useState<T>(() => {
    try { return JSON.parse(sessionStorage.getItem(key) || "null") ?? initial; } catch { return initial; }
  });
  useEffect(() => {
    try {sessionStorage.setItem(key, JSON.stringify(value));} catch { /* In-memory fallback. */ }
  }, [key,value]);
  return [value,setValue] as const;
}
function Findings({ s, selected, act, busy }: StageProps) {
  const {user,csId,setStudioSource,openAssistant,setAssistantSeed,toast} = useApp();
  const key = "studio.findings." + s.id + ".";
  const [text,setText] = useFindingState(key+"text",""), [group,setGroup] = useFindingState(key+"group","");
  const [action,setAction] = useFindingState(key+"action",""), [query,setQuery] = useFindingState(key+"query","");
  const [review,setReview] = useFindingState(key+"review",""), [offset,setOffset] = useFindingState(key+"offset",0);
  const [picked,setPicked] = useFindingState<string[]>(key+"picked",[]);
  const writable = ["developer","reviewer"].includes(user.role) && s.cs_id === csId && !s.draft_changed
    && ["awaiting_review","ready","approved","repair_required"].includes(s.state);
  const choices = s.findings.filter(f => !f.ref.startsWith("technical:") && !s.selected?.includes(f.ref));
  const pending = picked.filter(ref => choices.some(f => f.ref === ref));
  const ask = async (f: Workspace["findings"][number], queryId: string) => {
    try {
      const detail = await api.get("/api/studio/object" + "?session_id=" + s.id + "&ref=" + encodeURIComponent("reference_query:" + queryId));
      const { sql, dialect, question } = detail.body;
      setStudioSource({ session: s.id, query: { sql, dialect, question } });
      openAssistant();
      setAssistantSeed("Explain the finding “"+f.label+"” in this query.");
    } catch(e:any) {toast(e.message,"err");}
  };
  useEffect(() => {
    if (selected) document.getElementById("studio-finding-"+selected)?.focus();
  }, [selected]);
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
  {s.staged && <div className="studio-toolbar">
    <button className="btn" disabled={!writable || !choices.length} onClick={() => setPicked(choices.map(f=>f.ref))}>Select all findings</button>
    <button className="btn primary" disabled={!writable || busy || !pending.length} onClick={() =>
      act("stage", {refs:pending, draft_revision:s.draft_revision})}>Stage selected{pending.length ? " ("+pending.length+")" : ""}</button>
    {s.staged.length > 0 && <small>{s.staged.length} objects in draft</small>}
  </div>}
  {rows.length ? <div className="studio-scroll"><table className="studio-table"><thead><tr><th>Definition</th><th>Proposed action</th><th>Evidence</th><th>Actions</th></tr></thead>
    <tbody>{rows.slice(offset,offset+30).map(f => <tr key={f.ref}><td>{s.staged && !f.ref.startsWith("technical:") && <input aria-label={"Select "+f.label} type="checkbox"
        checked={!!s.selected?.includes(f.ref) || pending.includes(f.ref)} disabled={!writable || !!s.selected?.includes(f.ref)}
        onChange={e => setPicked(e.target.checked ? [...pending,f.ref] : pending.filter(ref=>ref!==f.ref))}/>}{" "}
        <a id={"studio-finding-"+f.ref} href={href(route(f.ref))}>{f.label}</a><small>{pretty(f.type)}</small></td>
      <td>{pretty(f.action)}</td><td>{f.queries.length} {f.queries.length === 1 ? "query" : "queries"}{f.evidence.conflicting_evidence && " · Conflict"}</td><td>
        <Link origin={route(f.ref)} path={objectPath(f.ref,route(f.ref),s.cs_id,s.id)}>{f.action === "create" && s.staged && !s.staged.includes(f.ref.split("/")[0]) ? "Review proposed " : "Open "}{f.label}</Link>
        {csId === s.cs_id && f.queries.length > 0 && (f.queries.length === 1
          ? <button className="link small" onClick={()=>ask(f,f.queries[0])}>Ask assistant</button>
          : <select aria-label={"Ask assistant about "+f.label} value="" onChange={e=>ask(f,e.target.value)}><option value="">Ask assistant…</option>
            {f.queries.map(q=><option key={q} value={q}>{s.findings.find(v=>v.ref==="reference_query:"+q)?.label || q}</option>)}</select>)}
        </td></tr>)}</tbody></table></div> :
    <p className="studio-empty">{s.findings.length ? "No findings match these filters." : "Findings appear when analysis finishes."}</p>}
  <Pager offset={offset} total={rows.length} set={setOffset}/>
  {selected && <><Link path={objectPath(selected,route(selected),s.cs_id,s.id)}>Open object editor</Link><ObjectDetail key={selected} objectRef={selected} sid={s.id} path={route}/>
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
    <button className="btn primary" disabled={busy || s.open > 0 || (s.staged && !s.staged.length) || s.draft_changed || !["ready","awaiting_review","repair_required","approved"].includes(s.state)}
      onClick={() => act("validate")}>Run validation</button>}</div>
    {s.staged && !s.staged.length && <p><Link path={path(s,"findings")}>Choose findings to stage</Link> before validation.</p>}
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
  const { refreshAll, csId, setCsId, reloadModel, studioSource, setStudioSource, rightTab } = useApp();
  const [s, reload, loading, error] = useLoad<Workspace>(() => api.get("/api/studio/sessions/"+id), [id]);
  const [busy,setBusy] = useState(false), [issue,setIssue] = useState("");
  const running = s && ["analyzing","validating"].includes(s.state);
  const finding = stage === "findings" ? s?.findings.find(f => f.ref === selected) : undefined;
  const artifact = stage === "queries" && selected ? s?.queries.find(q => q.artifact === selected)?.artifact : undefined;
  const selectedSource = artifact && studioSource?.session === id && studioSource.artifact === artifact ? studioSource.query : null;
  const defaultArtifact = studioSource?.session !== id && s?.queries.length === 1 ? s.queries[0].artifact : undefined;
  useStudioFocus(s && stage !== "import" ? {
    label: finding?.label || s.title, ref: finding?.ref, domain: s.domain,
    csId: ["published", "cancelled"].includes(s.state) ? undefined : s.cs_id,
    query: artifact ? selectedSource : undefined,
  } : undefined);
  useEffect(() => {
    const source = artifact || (rightTab === "assistant" ? defaultArtifact : undefined);
    if (!source || stage === "import" || selectedSource) return;
    let active = true;
    api.get(`/api/studio/sessions/${id}/queries/${source}`).then(item => {
      if (active) setStudioSource({ session: id, artifact: source,
        query: { sql: item.sql, dialect: item.dialect, question: item.questions[0] } });
    }, () => { /* Query details show the error when opened. */ });
    return () => { active = false; };
  }, [id, stage, artifact, defaultArtifact, rightTab, selectedSource, setStudioSource]);
  useEffect(() => {
    if (!running || loading || error) return;
    const timer = window.setTimeout(reload, 900);
    return () => window.clearTimeout(timer);
  }, [running,loading,error,s?.revision]);
  if (error || !s || s.id !== id) return <div className="studio"><Load error={error} retry={reload}/></div>;
  if (stage === "import") return <Import session={s} onSaved={reload}/>;
  const act: Act = async (action, extra = {}) => {
    setBusy(true);setIssue("");
    try { const updated = await api.post(`/api/studio/sessions/${id}/${action}`, { revision:s.revision,...extra });
      if (action === "stage" && updated.cs_id !== s.cs_id) setCsId(updated.cs_id, s.cs_id);
      if (action === "stage" || action === "publish" || action.startsWith("decisions/")) {
        await reloadModel(updated.cs_id);
        refreshAll();
      }
    } catch(e:any) {setIssue(e.message);} finally {setBusy(false); reload();}
  };
  let current = stages.includes(stage) ? stage : "queries";
  const Component = {queries:Queries,findings:Findings,review:Review,validate:Validate,publish:Publish}[current] || Queries;
  return <div className="studio"><Link path="studio">Knowledge Studio</Link>
    <header><div className="studio-section-title"><h1>{s.title}</h1><Status value={s.state}/></div>
      <p>{s.domain} · {s.owner} · {s.cs_id || "New draft on first save"} · Saved {date(s.updated_at)}</p>
      {(!s.staged || csId !== s.cs_id) && <div className="studio-toolbar">
        {s.cs_id && csId !== s.cs_id && !["published","cancelled"].includes(s.state) && <button className="btn" onClick={()=>setCsId(s.cs_id)}>Use draft {s.cs_id}</button>}
        <Link path={"studio/import?copy="+s.id}>Reopen inputs in selected change set</Link></div>}
      {s.staged && s.draft_changed && !["published","cancelled","analyzing","validating"].includes(s.state) &&
        <p className="studio-alert">The draft changed since analysis. <button className="link" disabled={busy} onClick={()=>act("analyze")}>Refresh findings</button></p>}</header>
    <nav className="studio-stages" aria-label="Modeling stages">{stages.map(v => <a key={v} aria-current={v === current ? "page" : undefined}
      href={href(path(s,v))}>{pretty(v)}{v === "review" && s.open > 0 && <small>{s.open}</small>}</a>)}</nav>
    {(issue || s.error) && <p role="alert" className="studio-alert">{issue || s.error}</p>}
    {s.current_version !== s.base_version && s.state !== "published" && <p className="studio-alert">The catalog advanced to v{s.current_version}. Reconcile it from the Queries stage.</p>}
    <Component s={s} act={act} busy={busy} selected={selected}/>
  </div>;
}
