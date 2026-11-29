import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, qs } from "../api";
import { Grid } from "../components";
import { LICENSING_SAMPLES, newWorkbench, type Sample } from "../workbench";
import { useApp, useLoad, useStudioFocus } from "../state";
import { Advanced, Link, Load, type Overview, type Workspace } from "./shared";

type Pair = { question: string; sql: string; dialect: string; connection: string };
const commentQuestion = (sql: string) => (sql.match(/^\s*--[ \t]*([^\r\n]+)/)?.[1].trim() || "").slice(0,2000);
export function Import({ session, onSaved }: { session?: Workspace; onSaved?: () => void }) {
  const { status, model, domain, setDomain, user, go, toast, csId, setCsId, workbench, setWorkbench, openAssistant, setStudioSource, route } = useApp();
  const targetCs=session ? session.cs_id : csId;
  const wrongDraft=csId!==targetCs;
  const key = [status.profile, "studio.import", session?.id || "new"].join(".");
  const [previous] = useState(() => {
    try { return JSON.parse(sessionStorage.getItem(key) || "null"); } catch { return null; }
  });
  const copy = route.query.get("copy");
  const resume = route.query.get("resume") === "1";
  const [overview, reload, , error] = useLoad<Overview>(() => api.get("/api/studio"), []);
  const [title, setTitle] = useState<string>(previous?.title || "");
  const [dom, setDom] = useState(previous?.domain || domain);
  const [scope, setScope] = useState(previous?.scope || "");
  const [documentation, setDoc] = useState(previous?.documentation || "");
  const [infer, setInfer] = useState(!!status.llm?.configured);
  const blank = (): Pair => ({ question: "", sql: "", dialect: status.dialect, connection: overview?.connection || "" });
  const [rows, setRows] = useState<Pair[]>(() => {
    if (!resume && previous?.rows?.length) return previous.rows;
    if (!session && !copy && workbench.query.sql) return [{...blank(), ...workbench.query,
      question:workbench.query.question || commentQuestion(workbench.query.sql)}];
    return [blank()];
  });
  const [activeRow, setActiveRow] = useState(0);
  const activeQuery = rows[activeRow] || rows[0];
  useStudioFocus({ label: "Add queries", domain: session?.domain || dom, csId: targetCs, query: activeQuery });
  const [preview, setPreview] = useState<{row: Pair; result: any} | null>(null);
  useEffect(() => {
    try { sessionStorage.setItem(key, JSON.stringify({rows, title, domain: dom, scope, documentation})); } catch { /* Editor still works in memory. */ }
  }, [key, rows, title, dom, scope, documentation]);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const request = useRef<{ payload: string; key: string } | null>(null);
  useEffect(() => {
    if (!copy) return;
    let active = true;
    setBusy(true);
    (async () => {
      const source: Workspace = await api.get("/api/studio/sessions/" + encodeURIComponent(copy));
      const items = await Promise.all(source.queries.map(q => api.get(`/api/studio/sessions/${source.id}/queries/${q.artifact}`)));
      if (active) {
        setRows(items.flatMap(item => item.questions.map(question => ({sql: item.sql, dialect: item.dialect,
          connection: item.connection, question, expected: item.expected, holdouts: item.holdouts || []}))));
        setTitle(source.title); setDom(domain || source.domain);
      }
    })().catch(e => active && setIssue(e.message)).finally(() => active && setBusy(false));
    return () => { active = false; };
  }, [copy]);
  const samples: Sample[] = status.workbench_samples || LICENSING_SAMPLES;
  const saved = Object.values<any>(model.elements.reference_query).filter(q => q.domain === (session?.domain || dom));
  if (error || !overview) return <Load error={error} retry={reload}/>;
  const add = (incoming: Pair[]) => {
    setRows(old => [...old.filter(r => r.question || r.sql), ...incoming.map(r=>({...r,question:r.question || commentQuestion(r.sql)}))]);
  };
  const set = (i: number, change: Partial<Pair>) => {
    setActiveRow(i);
    const old = rows[i];
    if (change.sql !== undefined && (!old.question || old.question === commentQuestion(old.sql))) {
      change.question = commentQuestion(change.sql);
    }
    const next = {...old, ...change};
    setRows(rows.map((r, n) => n === i ? next : r));
    setWorkbench(newWorkbench(next));
  };
  const inspectQuery = (row: Pair) => {
    const queryDomain=session?.domain || dom;
    if(queryDomain && model.elements.domain[queryDomain]) setDomain(queryDomain);
    setWorkbench({...newWorkbench(row), inspecting: true});
    go("studio/evidence"+qs({from:session ? "studio/"+session.id+"/import" : undefined}));
  };
  const upload = async (files: FileList | null) => {
    if (!files) return;
    setBusy(true); setIssue("");
    try {
      const incoming: Pair[] = [];
      for (const f of Array.from(files)) {
        const body = new FormData();
        body.set("file", f); body.set("dialect", status.dialect);
        incoming.push(...await api.post("/api/studio/preview", body));
      }
      add(incoming);
    } catch (e: any) { setIssue(e.message); }
    finally { setBusy(false); if (file.current) file.current.value = ""; }
  };
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setIssue("");
    try {
      const queries = rows.map(r => ({ ...r, connection: r.connection || overview.connection }));
      const body = { staging: "selective", cs_id: csId, title: (title.trim() || rows[0].question.trim()).slice(0,180), domain: dom || "general",
        domain_label: model.elements.domain[dom]?.label || dom || "General", scope, documentation, infer, queries };
      const payload = JSON.stringify(body);
      if (request.current?.payload !== payload) request.current = { payload, key: crypto.randomUUID() };
      const s = session
        ? await api.post(`/api/studio/sessions/${session.id}/queries`, { revision: session.revision, queries })
        : await api.post("/api/studio/sessions", { ...body, request_key: request.current.key });
      if (s.state === "draft") {
        try {
          await api.post(`/api/studio/sessions/${s.id}/analyze`, { revision: s.revision });
        } catch (e) {
          const message = e instanceof Error ? e.message : "Check the session status and retry.";
          toast(`Queries saved. Analysis request failed. ${message}`, "err");
        }
      }
      sessionStorage.removeItem(key);
      if (activeQuery?.sql.trim()) setStudioSource({ session: s.id, query: activeQuery });
      onSaved?.();
      go(`studio/${s.id}/queries`);
    } catch (e: any) { setIssue(e.message); }
    finally { setBusy(false); }
  };
  return <div className="studio"><Link path="studio">Knowledge Studio</Link><header><h1>Add queries</h1>
    <p>{targetCs ? `Findings will use draft ${targetCs}.` : "A change set will be created when you first stage a finding."} <Link path="studio/compare">Compare variants</Link></p></header>
    {wrongDraft && <p className="studio-alert">This session uses a different draft. <button className="link" onClick={()=>setCsId(targetCs)}>
      Use {targetCs || "published catalog"}</button></p>}
    <form onSubmit={submit} className="studio-form"><fieldset disabled={busy || wrongDraft || !["developer", "reviewer"].includes(user.role)}>
      {!session && <div className="studio-toolbar"><label>Session name<input maxLength={180} value={title} onChange={e => setTitle(e.target.value)} placeholder={rows[0]?.question || "Defaults to the first business question"}/></label>
        <label>Domain{Object.keys(model.elements.domain).length ? <select value={dom} onChange={e => setDom(e.target.value)}>
          {Object.values<any>(model.elements.domain).map(d => <option key={d.id} value={d.id}>{d.label}</option>)}</select> :
          <input value={dom} onChange={e => setDom(e.target.value)} placeholder="general" pattern="[A-Za-z0-9_-]+"/>}</label></div>}
      <div className="studio-section-title"><h2>Imported queries</h2><div className="studio-toolbar">
        <input type="file" ref={file} hidden multiple accept=".sql,.csv,.json" onChange={e => upload(e.target.files)}/>
        <button type="button" className="btn" onClick={() => file.current?.click()}>Upload files</button>
        {!!samples.length && <select aria-label="Load sample query" value="" onChange={e => {
          const sample: Sample = samples[Number(e.target.value)];
          add([{...blank(), question: sample.question, sql: sample.sql, dialect: sample.dialect}]);
        }}><option value="">Load a sample…</option>{samples.map((v: Sample,i: number) => <option key={i} value={i}>{v.name}</option>)}</select>}
        {!!saved.length && <select aria-label="Import a catalog query" value="" onChange={e => {
          const s = saved.find(q => q.id === e.target.value); if (s) add([{...blank(), question:s.question, sql:s.sql, dialect:s.dialect}]);
        }}><option value="">From query library…</option>{saved.map(q => <option key={q.id} value={q.id}>{q.question || q.id}</option>)}</select>}</div></div>
      {rows.map((r, i) => <div className="studio-panel import-record" key={i} onFocus={() => setActiveRow(i)}>
        <label>Business question <span className="sr-only">{i+1}</span><input required maxLength={2000} value={r.question} onChange={e => set(i, { question: e.target.value })}/></label>
        <label>SQL <span className="sr-only">{i+1}</span><textarea required rows={5} maxLength={64000} spellCheck={false} className="mono" value={r.sql} onChange={e => set(i, { sql: e.target.value })}/></label>
        <div className="studio-toolbar"><label>Source<select required value={r.connection || overview.connection} onChange={e => set(i, {connection:e.target.value})}>
          {r.connection && r.connection !== overview.connection && <option value={r.connection} disabled>{r.connection} (unavailable)</option>}
          <option value={overview.connection}>{overview.connection}</option></select></label>
          <label>Dialect<select value={r.dialect} onChange={e => set(i, {dialect:e.target.value})}><option value="tsql">T-SQL</option><option value="sqlite">SQLite</option>{["postgres","snowflake","databricks"].map(d => <option key={d}>{d}</option>)}</select></label>
          <button type="button" className="btn" disabled={!r.sql.trim()} onClick={async () => {
            setBusy(true); setIssue("");
            try { setPreview({row:r, result:await api.post("/api/extract/run",{sql:r.sql,dialect:r.dialect})}); }
            catch(e:any) {setIssue(e.message);} finally {setBusy(false);}
          }}>Preview rows</button>
          <button type="button" className="link" disabled={!r.sql.trim() || !domain} onClick={()=>inspectQuery(r)}>Inspect SQL evidence</button>
          <button type="button" className="link" onClick={() => { setActiveRow(i); openAssistant(); }}>Ask assistant</button>
          {rows.length > 1 && <button type="button" className="link" onClick={() => {
            setRows(rows.filter((_, n) => n !== i));
            setActiveRow(Math.min(i, rows.length - 2));
          }}>Remove</button>}</div>
        {preview?.row === r && <section aria-label="Query preview"><h3>Result preview</h3>
          <Grid columns={preview.result.columns} rows={preview.result.rows} max={50}/></section>}
        {!["tsql","sqlite"].includes(r.dialect) && <p>Preview and inspect this dialect here. Modeling sessions support T-SQL and SQLite.</p>}
      </div>)}
      <button className="btn" type="button" onClick={() => setRows([...rows, blank()])}>Add another query</button>
      {!session && <Advanced title="Reporting scope and supporting documentation"><label>Reporting scope<input value={scope} maxLength={1000} onChange={e => setScope(e.target.value)}/></label>
        <label>Supporting documentation<textarea rows={4} value={documentation} maxLength={16000} onChange={e => setDoc(e.target.value)}/></label></Advanced>}
      {!session && status.llm?.configured && <label className="studio-check"><input type="checkbox" checked={infer} onChange={e => setInfer(e.target.checked)}/>
        Use {status.llm.model} to interpret the submitted SQL, questions and documentation</label>}
      {issue && <p role="alert" className="studio-alert">{issue}</p>}
      <button type="submit" className="btn primary" disabled={rows.some(r => !["tsql","sqlite"].includes(r.dialect) || !r.sql.trim() || !r.question.trim() || (r.connection && r.connection !== overview.connection))}>
        {busy ? "Working…" : "Analyze queries"}</button>
    </fieldset></form></div>;
}
