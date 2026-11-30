import { Alert, Button, Card, Disclosure, Field, Link, LoadState, Page, PageHeader, SaveBar, Toolbar } from "../ui";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, qs } from "../api";
import { ResultTable } from "../components";
import { LICENSING_SAMPLES, newWorkbench, type Sample } from "../workbench";
import { useApp, useLoad, useStudioFocus } from "../state";
import { type Overview, type Workspace } from "./shared";
import { offerBaseQuery } from "./handoff";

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
  const saved = Object.values<any>(model.elements.verified_query || {}).filter(q => q.domain === (session?.domain || dom));
  if (error || !overview) return <LoadState error={error} retry={reload}/>;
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
  return <Page className="studio"><PageHeader title="Add queries" back={<Link path="studio">Knowledge Studio</Link>}
    meta={<>{targetCs ? `Findings will use draft ${targetCs}.` : "A change set will be created when you first stage a finding."} <Link path="studio/compare">Compare variants</Link></>} />
    {wrongDraft && <Alert>This session uses a different draft. <Button variant="text" onClick={()=>setCsId(targetCs)}>
      Use {targetCs || "published catalog"}</Button></Alert>}
    <form onSubmit={submit} className="stack"><fieldset className="stack" disabled={busy || wrongDraft || !["developer", "reviewer"].includes(user.role)}>
      {!session && <Toolbar className="field-toolbar"><Field>Session name<input maxLength={180} value={title} onChange={e => setTitle(e.target.value)} placeholder={rows[0]?.question || "Defaults to the first business question"}/></Field>
        <Field label="Domain">{Object.keys(model.elements.domain).length ? <select value={dom} onChange={e => setDom(e.target.value)}>
          {Object.values<any>(model.elements.domain).map(d => <option key={d.name} value={d.name}>{d.label}</option>)}</select> :
          <input value={dom} onChange={e => setDom(e.target.value)} placeholder="general" pattern="[A-Za-z0-9_-]+"/>}</Field></Toolbar>}
      <div className="section-heading"><h2>Imported queries</h2><Toolbar>
        <input type="file" ref={file} hidden multiple accept=".sql,.csv,.json" onChange={e => upload(e.target.files)}/>
        <Button type="button" onClick={() => file.current?.click()}>Upload files</Button>
        {!!samples.length && <select aria-label="Load sample query" value="" onChange={e => {
          const sample: Sample = samples[Number(e.target.value)];
          add([{...blank(), question: sample.question, sql: sample.sql, dialect: sample.dialect}]);
        }}><option value="">Load a sample…</option>{samples.map((v: Sample,i: number) => <option key={i} value={i}>{v.name}</option>)}</select>}
        {!!saved.length && <select aria-label="Import a catalog query" value="" onChange={e => {
          const s = saved.find(q => q.name === e.target.value); if (s) add([{...blank(), question:s.question, sql:s.sql, dialect:s.dialect}]);
        }}><option value="">From query library…</option>{saved.map(q => <option key={q.name} value={q.name}>{q.question || q.name}</option>)}</select>}</Toolbar></div>
      {rows.map((r, i) => <Card as="div" className="stack" key={i} onFocus={() => setActiveRow(i)}>
        <Field>Business question <span className="sr-only">{i+1}</span><input required maxLength={2000} value={r.question} onChange={e => set(i, { question: e.target.value })}/></Field>
        <Field>SQL <span className="sr-only">{i+1}</span><textarea required rows={5} maxLength={64000} spellCheck={false} className="mono" value={r.sql} onChange={e => set(i, { sql: e.target.value })}/></Field>
        <Toolbar className="field-toolbar"><Field>Source<select required value={r.connection || overview.connection} onChange={e => set(i, {connection:e.target.value})}>
          {r.connection && r.connection !== overview.connection && <option value={r.connection} disabled>{r.connection} (unavailable)</option>}
          <option value={overview.connection}>{overview.connection}</option></select></Field>
          <Field>Dialect<select value={r.dialect} onChange={e => set(i, {dialect:e.target.value})}><option value="tsql">T-SQL</option><option value="sqlite">SQLite</option>{["postgres","snowflake","databricks"].map(d => <option key={d}>{d}</option>)}</select></Field>
          <Button type="button" disabled={!r.sql.trim()} onClick={async () => {
            setBusy(true); setIssue("");
            try { setPreview({row:r, result:await api.post("/api/extract/run",{sql:r.sql,dialect:r.dialect})}); }
            catch(e:any) {setIssue(e.message);} finally {setBusy(false);}
          }}>Preview rows</Button>
          <Button variant="text" type="button" disabled={!r.sql.trim() || !domain} onClick={()=>inspectQuery(r)}>Inspect SQL evidence</Button>
          <Button variant="text" type="button" disabled={!r.sql.trim() || !["tsql","sqlite"].includes(r.dialect)} onClick={() => {
            offerBaseQuery({sql:r.sql, dialect:r.dialect, from: r.question.trim() ? `“${r.question.trim()}”` : "Add queries"});
            go("studio/create"+qs({type:"base_query", cs:targetCs || csId}));
          }}>Save as base query</Button>
          <Button variant="text" type="button" onClick={() => { setActiveRow(i); openAssistant(); }}>Ask assistant</Button>
          {rows.length > 1 && <Button variant="text" type="button" onClick={() => {
            setRows(rows.filter((_, n) => n !== i));
            setActiveRow(Math.min(i, rows.length - 2));
          }}>Remove</Button>}</Toolbar>
        {preview?.row === r && <section aria-label="Query preview"><h3>Result preview</h3>
          <ResultTable columns={preview.result.columns} rows={preview.result.rows} max={50}/></section>}
        {!["tsql","sqlite"].includes(r.dialect) && <p>Preview and inspect this dialect here. Modeling sessions support T-SQL and SQLite.</p>}
      </Card>)}
      <Button type="button" onClick={() => setRows([...rows, blank()])}>Add another query</Button>
      {!session && <Disclosure title="Reporting scope and supporting documentation"><Field>Reporting scope<input value={scope} maxLength={1000} onChange={e => setScope(e.target.value)}/></Field>
        <Field>Supporting documentation<textarea rows={4} value={documentation} maxLength={16000} onChange={e => setDoc(e.target.value)}/></Field></Disclosure>}
      {!session && status.llm?.configured && <label className="check"><input type="checkbox" checked={infer} onChange={e => setInfer(e.target.checked)}/>
        Use {status.llm.model} to interpret the submitted SQL, questions and documentation</label>}
      {issue && <Alert tone="danger" role="alert">{issue}</Alert>}
      <SaveBar><Button variant="primary" type="submit" disabled={rows.some(r => !["tsql","sqlite"].includes(r.dialect) || !r.sql.trim() || !r.question.trim() || (r.connection && r.connection !== overview.connection))}>
        {busy ? "Working…" : "Analyze queries"}</Button></SaveBar>
    </fieldset></form></Page>;
}
