import { Alert, Badge, Button, Card, DataTable, Disclosure, EmptyState, Field, Link, ListRow, LoadState, Metric, Page, PageHeader, Pager, TabNav, Toolbar } from "../ui";
import { useDialogs } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp, useLoad, useStudioFocus } from "../state";
import { Import } from "./Import";
import { InspectRun } from "../pages/runs/InspectRun";
import { date, objectPath, ObjectDetail, pretty, SqlBlock, Status,
  type Decision, type Workspace } from "./shared";

const stages = ["queries", "findings", "review", "validate", "publish"];
type Act = (path: string, body?: object) => Promise<void>;
type StageProps = { s: Workspace; act: Act; busy: boolean; selected: string };
const path = (s: Workspace, stage: string, id?: string) => `studio/${s.id}/${stage}${id ? "/" + encodeURIComponent(id) : ""}`;

function ArtifactDetail({ sid, id }: { sid: string; id: string }) {
  const [item, reload, , err] = useLoad(() => api.get(`/api/studio/sessions/${sid}/queries/${id}`), [sid,id]);
  if (err || !item || item.artifact !== id) return <LoadState error={err} retry={reload}/>;
  return <Card><h2>{item.questions[0]}</h2><p>{item.connection} · {pretty(item.dialect)}</p>
    <Disclosure title="Original SQL"><SqlBlock sql={item.sql}/></Disclosure>
    {item.expected && <Disclosure title="Supplied expected result"><pre className="code-block">{JSON.stringify(item.expected,null,2)}</pre></Disclosure>}
    {item.analysis && <><p>Source assets: {item.analysis.tables.join(", ") || "None bound"}</p>
      {[...item.analysis.errors, ...item.analysis.restrictions].map(v => <Alert key={v}>{v}</Alert>)}
      <Disclosure title="SQL structure and source bindings"><pre className="code-block">{JSON.stringify({scopes:item.analysis.scopes, metadata:item.metadata, ast:item.analysis.ast}, null, 2)}</pre></Disclosure>
      <Disclosure title="Semantic observations"><p>{pretty(item.inference.status)} <InspectRun runId={item.inference.usage_run_id} /></p>{item.inference.observations.map((o, i) => <section key={i}><h3>{o.label}</h3><p>{o.meaning}</p><p>{o.uncertainty}</p><small>SQL evidence nodes {o.ast_nodes.join(", ")}</small></section>)}</Disclosure></>}
  </Card>;
}
function Queries({ s, act, busy, selected }: StageProps) {
  const { confirm } = useDialogs();
  const { user } = useApp();
  const editable = ["developer","reviewer"].includes(user.role);
  const running = ["analyzing","validating"].includes(s.state);
  const open = !["published","cancelled"].includes(s.state);
  return <><div className="section-heading"><h2>Queries</h2><Toolbar>
    {s.analyzed > 0 && <Link path={path(s,"findings")}>Review findings</Link>}
    {editable && open && !running && <Link path={path(s,"import")}>Add queries</Link>}
    {editable && open && !running && <Button variant="primary" disabled={busy} onClick={() => act("analyze")}>
      {s.state === "paused" ? "Resume analysis" : s.analyzed ? "Analyze again" : "Analyze queries"}</Button>}
    {editable && running && <Button disabled={busy} onClick={() => act("control/pause")}>Pause</Button>}
  </Toolbar></div>
  <p role="status">{s.analyzed} of {s.total} queries analyzed{s.state === "analyzing" && s.analyzed === s.total ? " · Consolidating definitions" : ""}</p>
  <Card as="div" className="flush">{s.queries.map(q => <ListRow key={q.artifact}>
    <div><Link path={path(s,"queries",q.artifact)}>{q.questions[0]}</Link><small>{q.connection} · {q.dialect.toUpperCase()}{q.inference_status && ["inference_failed","inferred_partial","context_limit"].includes(q.inference_status) && (" · " + (q.inference_detail || "Semantic inference needs attention"))}</small></div>
    <Status value={q.issues.length ? "needs_attention" : q.complete ? "analyzed" : "registered"}/></ListRow>)}</Card>
  {selected && <ArtifactDetail key={selected} sid={s.id} id={selected}/>}
  {editable && open && <Disclosure title="Session controls"><Button disabled={busy} onClick={async () => {
    const message = s.staged ? "Close this session and withdraw its staged findings?" : "Close this modeling session and cancel its unpublished change set?";
    if (await confirm({ title: "Cancel session", message, action: "Cancel session", destructive: true })) act("control/cancel");
  }}>Cancel session</Button></Disclosure>}</>;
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
  const {user,csId,setStudioSource,openAssistant,toast} = useApp();
  const key = "studio.findings." + s.id + ".";
  const [text,setText] = useFindingState(key+"text",""), [group,setGroup] = useFindingState(key+"group","");
  const [action,setAction] = useFindingState(key+"action",""), [query,setQuery] = useFindingState(key+"query","");
  const [review,setReview] = useFindingState(key+"review",""), [offset,setOffset] = useFindingState(key+"offset",0);
  const [picked,setPicked] = useFindingState<string[]>(key+"picked",[]);
  const writable = ["developer","reviewer"].includes(user.role) && s.cs_id === csId && !s.draft_changed
    && ["awaiting_review","ready","approved","repair_required"].includes(s.state);
  const choices = s.findings.filter(f => !f.ref.startsWith("technical:") && !s.selected?.includes(f.ref));
  const pending = picked.filter(ref => choices.some(f => f.ref === ref));
  // Opens the assistant with the finding's query as context; the user chooses what to ask.
  const ask = async (queryId: string) => {
    try {
      const detail = await api.get("/api/studio/object" + "?session_id=" + s.id + "&ref=" + encodeURIComponent("verified_query:" + queryId));
      const { sql, dialect, question } = detail.body;
      setStudioSource({ session: s.id, query: { sql, dialect, question } });
      openAssistant();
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
  return <><h2>Findings</h2><Toolbar>
    <input aria-label="Search findings" placeholder="Search definitions…" value={text} onChange={e => {setText(e.target.value);setOffset(0);}}/>
    <select aria-label="Knowledge type" value={group} onChange={e => {setGroup(e.target.value);setOffset(0);}}><option value="">All definitions</option>
      {[...new Set(["business","logical","technical",...s.findings.map(f => f.type)])].map(k => <option key={k} value={k}>{pretty(k)}</option>)}</select>
    <select aria-label="Proposed action" value={action} onChange={e => {setAction(e.target.value);setOffset(0);}}><option value="">All actions</option>
      {["create","update","reuse"].map(k => <option key={k} value={k}>{pretty(k)}</option>)}</select>
    <select aria-label="Review status" value={review} onChange={e => {setReview(e.target.value);setOffset(0);}}><option value="">All review states</option><option value="open">Needs review</option><option value="conflict">Conflicting evidence</option></select>
    <select aria-label="Source query" value={query} onChange={e => {setQuery(e.target.value);setOffset(0);}}><option value="">All source queries</option>
      {s.findings.filter(f => f.type === "verified_query").map(q => <option key={q.ref} value={q.ref.slice("verified_query:".length)}>{q.label}</option>)}</select>
  </Toolbar>
  {s.staged && <Toolbar>
    <Button disabled={!writable || !choices.length} onClick={() => setPicked(choices.map(f=>f.ref))}>Select all findings</Button>
    <Button variant="primary" disabled={!writable || busy || !pending.length} onClick={() =>
      act("stage", {refs:pending, draft_revision:s.draft_revision})}>Stage selected{pending.length ? " ("+pending.length+")" : ""}</Button>
    {s.staged.length > 0 && <small>{s.staged.length} objects in draft</small>}
  </Toolbar>}
  {rows.length ? <DataTable><thead><tr><th>Definition</th><th>Proposed action</th><th>Evidence</th><th>Actions</th></tr></thead>
    <tbody>{rows.slice(offset,offset+30).map(f => <tr key={f.ref}><td>{s.staged && (f.ref.startsWith("technical:")
        // Source tables are not staged; an invisible box keeps their names aligned with the rows above and below.
        ? <input type="checkbox" className="row-select-placeholder" aria-hidden="true" tabIndex={-1} disabled/>
        : <input aria-label={"Select "+f.label} type="checkbox"
        checked={!!s.selected?.includes(f.ref) || pending.includes(f.ref)} disabled={!writable || !!s.selected?.includes(f.ref)}
        onChange={e => setPicked(e.target.checked ? [...pending,f.ref] : pending.filter(ref=>ref!==f.ref))}/>)}{" "}
        <Link id={"studio-finding-"+f.ref} path={route(f.ref)}>{f.label}</Link><small>{pretty(f.type)}</small></td>
      <td>{pretty(f.action)}</td><td>{f.queries.length} {f.queries.length === 1 ? "query" : "queries"}{f.evidence.conflicting_evidence && " · Conflict"}</td><td><div className="row-actions">
        {(() => { const verb = f.action === "create" && s.staged && !s.staged.includes(f.ref.split("/")[0]) ? "Review" : "Open";
          // The definition column already names the object; keep the full name for assistive tech only.
          return <Link origin={route(f.ref)} path={objectPath(f.ref,route(f.ref),s.cs_id,s.id)}
            aria-label={(verb === "Review" ? "Review proposed " : "Open ")+f.label}>{verb}</Link>; })()}
        {csId === s.cs_id && f.queries.length > 0 && (f.queries.length === 1
          ? <Button variant="text" size="small" onClick={()=>ask(f.queries[0])}>Ask assistant</Button>
          : <select aria-label={"Ask assistant about "+f.label} value="" onChange={e=>ask(e.target.value)}><option value="">Ask assistant…</option>
            {f.queries.map(q=><option key={q} value={q}>{s.findings.find(v=>v.ref==="verified_query:"+q)?.label || q}</option>)}</select>)}
        </div></td></tr>)}</tbody></DataTable> :
    <EmptyState>{s.findings.length ? "No findings match these filters." : "Findings appear when analysis finishes."}</EmptyState>}
  <Pager offset={offset} total={rows.length} set={setOffset}/>
  {selected && <><Link path={objectPath(selected,route(selected),s.cs_id,s.id)}>Open object editor</Link><ObjectDetail key={selected} objectRef={selected} sid={s.id} path={route}/>
    {target && <Disclosure title="Supporting evidence"><p>{Object.entries(target.evidence).filter(([,v]) => v).map(([k]) => pretty(k)).join(" · ")}</p>
      {target.queries.map(id => <p key={id}><Link path={route("verified_query:"+id)}>{s.findings.find(f => f.ref === "verified_query:"+id)?.label || id}</Link></p>)}
      {target.limitations?.map(v => <p key={v}>{v}</p>)}</Disclosure>}</>}
  </>;
}
function DecisionCard({ s, d, act, busy }: {s: Workspace; d: Decision; act: Act; busy: boolean}) {
  const { user } = useApp();
  const [choice,setChoice] = useState(d.choice || Object.keys(d.options)[0]), [note,setNote] = useState(d.note);
  const [dimensions,setDimensions] = useState<string[]>(d.dimensions || []);
  const qualified = [d.role,"reviewer"].includes(user.role);
  const allowed = qualified || ["assign","defer","unknown"].includes(choice);
  const closed = !["awaiting_review","ready","approved","repair_required"].includes(s.state);
  return <Card className="decision-card"><Status value={d.status}/><h2>{d.title}</h2><p>{d.detail}</p>
    <small>Decision owner · {pretty(d.role)}{d.actor ? " · Last response by " + d.actor : ""}</small>
    <form onSubmit={e => {e.preventDefault();act("decisions/"+d.id,{choice,note,dimensions:["metric","reusable"].includes(choice) ? dimensions : []});}}><fieldset className="stack" disabled={busy || closed}><legend>Interpretation</legend>
      {Object.entries(d.options).map(([id,label]) => <label className="check" key={id}><input type="radio" name="choice" checked={choice === id}
        disabled={!qualified} onChange={() => setChoice(id)}/>{label}</label>)}
      {Object.entries({assign:"Assign to a business owner",defer:"Defer the decision",unknown:"Record as unknown"}).map(([id,label]) =>
        <label className="check" key={id}><input type="radio" name="choice" checked={choice === id} onChange={() => setChoice(id)}/>{label}</label>)}
      {d.dimension_options && ["metric","reusable"].includes(choice) && <Disclosure title="Allow grouping by a counting field">
        {Object.entries(d.dimension_options).map(([fid,label]) => <label key={fid} className="check"><input type="checkbox"
          disabled={!qualified} checked={dimensions.includes(fid)} onChange={e => setDimensions(e.target.checked ? [...dimensions,fid] : dimensions.filter(x => x !== fid))}/>{label}</label>)}
      </Disclosure>}
      <Field>{choice === "assign" ? "Assignee" : choice === "correct" ? "Corrected interpretation" : "Review note"}<textarea rows={2} maxLength={2000}
        value={note} onChange={e => setNote(e.target.value)} required={["assign","correct"].includes(choice)}/></Field>
      <Button type="submit" variant="primary" disabled={!allowed}>{busy ? "Saving…" : "Save decision"}</Button></fieldset></form>
    <Disclosure title={`Evidence and affected definitions (${d.queries.length} source queries)`}>
      {[...new Set([...d.queries.map(q => "verified_query:"+q),...d.affected])].map(r => <p key={r}><Link path={path(s,"findings",r)}>{s.findings.find(f => f.ref === r)?.label || r}</Link></p>)}
    </Disclosure></Card>;
}
function Review({ s, selected, act, busy }: StageProps) {
  const current = s.decisions.find(d => d.id === selected) || s.decisions.find(d => d.status !== "resolved") || s.decisions[0];
  return <><div className="section-heading"><h2>Review decisions</h2><small>{s.decisions.length-s.open} of {s.decisions.length} resolved</small></div>
    {current ? <div className="decision-review"><nav aria-label="Decision queue">{s.decisions.map(d => <Link aria-current={d.id === current.id ? "true" : undefined}
      key={d.id} path={path(s,"review",d.id)}>{d.title}<small>{pretty(d.status)}</small></Link>)}</nav>
      <DecisionCard key={current.id+current.status+(current.choice || "")} d={current} s={s} act={act} busy={busy}/></div> :
      <EmptyState>{s.analyzed === s.total ? "There are no business decisions to resolve." : "Decisions appear after analysis."}</EmptyState>}</>;
}
function Validate({ s, act, busy, selected }: StageProps) {
  const {user} = useApp();
  const report = s.report, query = report?.queries.find(r => r.query === selected);
  return <><div className="section-heading"><h2>Validation</h2>{["developer","reviewer"].includes(user.role) &&
    <Button variant="primary" disabled={busy || s.open> 0 || (s.staged && !s.staged.length) || s.draft_changed || !["ready","awaiting_review","repair_required","approved"].includes(s.state)}
      onClick={() => act("validate")}>Run validation</Button>}</div>
    {s.staged && !s.staged.length && <p><Link path={path(s,"findings")}>Choose findings to stage</Link> before validation.</p>}
    {s.open > 0 && <p><Link path={path(s,"review")}>Resolve {s.open} open decisions</Link> before validating.</p>}
    {!report ? <EmptyState role="status">{s.state === "validating" ? "Checking bindings, compiling queries and comparing source results…" : "Validation has not run for this revision."}</EmptyState> :
      <><p><Status value={report.passed ? "passed" : "failed"}/> · {date(report.at)}</p>
        <DataTable><thead><tr><th>Query</th><th>Structure</th><th>Reference</th><th>Equivalence</th><th>Business test</th></tr></thead>
          <tbody>{report.queries.map(r => <tr key={r.query}><td><Link path={path(s,"validate",r.query)}>{s.findings.find(f => f.ref === "verified_query:"+r.query)?.label || r.query}</Link>
            <small>{pretty(r.mode)}</small></td><td>{pretty(r.structural)}</td><td>{pretty(r.reference)}</td><td>{pretty(r.equivalence)}</td><td>{pretty(r.business_test || "not_run")}</td></tr>)}</tbody></DataTable>
        {query && <Card><h3>Reference comparison</h3><p>{query.snapshot || "No comparison snapshot"} · {query.rows ?? "—"} result rows</p>
          {query.snapshot && query.execution_dialect && query.reference_dialect !== query.execution_dialect &&
            <p>Compared on {query.execution_dialect.toUpperCase()} using the source adapter’s translation of {query.reference_dialect?.toUpperCase()}.</p>}
          {query.reference_count !== undefined && <p>Reference count <b>{query.reference_count}</b> · Compiled count <b>{query.compiled_count ?? "—"}</b></p>}
          {Object.entries(query.group_tests || {}).map(([fid,outcome]) => <p key={fid}>Group by {fid} · {pretty(outcome)}</p>)}
          {query.holdouts?.map(h => <p key={h.question}>{h.question} · Expected {h.expect}, observed {h.outcome} · {h.passed ? "Passed" : "Failed"}</p>)}
          {query.limitation && <Alert>{query.limitation}</Alert>}
          {query.compiled_sql && <Disclosure title="Executable SQL"><SqlBlock sql={query.compiled_sql}/></Disclosure>}</Card>}
        <Disclosure title="Source checks and regression results">{[...report.structural,...report.profiling].map((i,n) => <p key={n}><b>{pretty(i.level)}</b> · {i.message}</p>)}
          {report.profiles?.map(p => <p key={p.ref}><Link path={path(s,"findings",p.ref)}>{pretty(p.kind)}</Link> · {p.kind === "lookup_multiplicity" ?
            `Up to ${p.max_matches} rows per key across ${p.keys_seen} keys.` : `${p.unmapped_non_null} unmapped non-null values across ${p.rows} rows.`} {p.limitation}</p>)}
          <p>{report.regression_failures.length} catalog regression failures</p></Disclosure></>}
  </>;
}
function Publish({ s, act, busy }: StageProps) {
  const {user} = useApp();
  const done = s.state === "published", reviewer = user.role === "reviewer";
  return <><h2>{done ? `Published in catalog v${s.change_set?.published_version}` : "Publish knowledge model"}</h2>
    {done && <p>Reviewed definitions are available in the catalog. Validated executable queries are available to the answering agent.</p>}
    <div className="metrics">{["create","update","reuse"].map(a => <Metric key={a} label={pretty(a)}>{s.findings.filter(f => f.action === a).length}</Metric>)}</div>
    <Card><h3>Readiness</h3>{[
      ["Business decisions",s.open ? `${s.open} open` : s.cs_id ? "Complete" : "Not run"],
      ["Source validation and regressions",s.report ? s.report.passed ? "Passed" : "Failed" : "Not run"],
      ["Catalog baseline", done ? `Published v${s.change_set?.published_version}` : s.current_version === s.base_version ? `Current at v${s.base_version}` : "Changed · analyze again"],
      ["Exact revision approval",s.approval ? `Approved by ${s.approval.by}` : "Awaiting reviewer"],
    ].map(([label,value]) => <ListRow key={label}><span>{label}</span><b>{value}</b></ListRow>)}</Card>
    {s.cs_id && <Disclosure title="Review proposed changes"><Link path={`changesets/${s.cs_id}`}>Open catalog change set</Link>
      {s.findings.map(f => <p key={f.ref}>{pretty(f.action)} · <Link path={path(s,"findings",f.ref)}>{f.label}</Link></p>)}</Disclosure>}
    {!done && <Toolbar><Button disabled={busy || !reviewer || s.state !== "ready" || s.base_version !== s.current_version}
      onClick={() => act("approve")}>Approve this revision</Button><Button variant="primary"
      disabled={busy || !reviewer || s.state !== "approved" || s.base_version !== s.current_version} onClick={() => act("publish")}>Publish model</Button>
      {!reviewer && <small>A reviewer approves and publishes this revision.</small>}</Toolbar>}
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
  if (error || !s || s.id !== id) return <Page className="studio"><LoadState error={error} retry={reload}/></Page>;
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
  return <Page className="studio">
    <PageHeader title={s.title} back={<Link path="studio">Knowledge Studio</Link>}
      meta={`${s.domain} · ${s.owner} · ${s.cs_id || "New draft on first save"} · Saved ${date(s.updated_at)}`}
      actions={<><InspectRun session={s.id} label="Agent runs" /><Status value={s.state} /></>} />
    {(!s.staged || csId !== s.cs_id) && <Toolbar>
      {s.cs_id && csId !== s.cs_id && !["published","cancelled"].includes(s.state) && <Button onClick={()=>setCsId(s.cs_id)}>Use draft {s.cs_id}</Button>}
      <Link path={"studio/import?copy="+s.id}>Reopen inputs in selected change set</Link>
    </Toolbar>}
    {s.staged && s.draft_changed && !["published","cancelled","analyzing","validating"].includes(s.state) &&
      <Alert>The draft changed since analysis. <Button variant="text" disabled={busy} onClick={()=>act("analyze")}>Refresh findings</Button></Alert>}
    <TabNav aria-label="Modeling stages">{stages.map(v => <Link key={v} className="tab" aria-current={v === current ? "page" : undefined}
      path={path(s,v)}>{pretty(v)}{v === "review" && s.open > 0 && <Badge tone="draft">{s.open}</Badge>}</Link>)}</TabNav>
    {(issue || s.error) && <Alert tone="danger" role="alert">{issue || s.error}</Alert>}
    {s.current_version !== s.base_version && s.state !== "published" && <Alert>The catalog advanced to v{s.current_version}. Reconcile it from the Queries stage.</Alert>}
    <Component s={s} act={act} busy={busy} selected={selected}/>
  </Page>;
}
