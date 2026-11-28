import { useRef, useState, type FormEvent } from "react";
import { api } from "../api";
import { useApp, useLoad } from "../state";
import { Advanced, Link, Load, type Overview, type Workspace } from "./shared";

type Pair = { question: string; sql: string; dialect: string; connection: string };
export function Import({ session, onSaved }: { session?: Workspace; onSaved?: () => void }) {
  const { status, model, domain, user, go, toast } = useApp();
  const [overview, reload, , error] = useLoad<Overview>(() => api.get("/api/studio"), []);
  const [title, setTitle] = useState("");
  const [dom, setDom] = useState(domain);
  const [scope, setScope] = useState("");
  const [documentation, setDoc] = useState("");
  const [infer, setInfer] = useState(!!status.llm?.configured);
  const blank = (): Pair => ({ question: "", sql: "", dialect: status.dialect, connection: overview?.connection || "" });
  const [rows, setRows] = useState<Pair[]>([blank()]);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const request = useRef<{ payload: string; key: string } | null>(null);
  const saved = Object.values<any>(model.elements.reference_query).filter(q => q.domain === (session?.domain || dom));
  if (error || !overview) return <Load error={error} retry={reload}/>;
  const add = (incoming: Pair[]) => {
    setRows(old => [...old.filter(r => r.question || r.sql), ...incoming]);
  };
  const set = (i: number, change: Partial<Pair>) => {
    setRows(old => old.map((r, n) => n === i ? { ...r, ...change } : r));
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
      const body = { title: title.trim(), domain: dom || "general",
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
      onSaved?.();
      go(`studio/${s.id}/queries`);
    } catch (e: any) { setIssue(e.message); }
    finally { setBusy(false); }
  };
  return <div className="studio"><Link path="studio">Knowledge Studio</Link><header><h1>{session ? "Add queries" : "Build from queries"}</h1>
    <p>Pair each question with the SQL that answers it. Review the batch before starting analysis.</p></header>
    <form onSubmit={submit} className="studio-form"><fieldset disabled={busy || !["developer", "reviewer"].includes(user.role)}>
      {!session && <div className="studio-toolbar"><label>Session name<input required maxLength={180} value={title} onChange={e => setTitle(e.target.value)} placeholder="Quarterly licensing reports"/></label>
        <label>Domain{Object.keys(model.elements.domain).length ? <select value={dom} onChange={e => setDom(e.target.value)}>
          {Object.values<any>(model.elements.domain).map(d => <option key={d.id} value={d.id}>{d.label}</option>)}</select> :
          <input value={dom} onChange={e => setDom(e.target.value)} placeholder="general" pattern="[A-Za-z0-9_-]+"/>}</label></div>}
      <div className="studio-section-title"><h2>Imported queries</h2><div className="studio-toolbar">
        <input type="file" ref={file} hidden multiple accept=".sql,.csv,.json" onChange={e => upload(e.target.files)}/>
        <button type="button" className="btn" onClick={() => file.current?.click()}>Upload files</button>
        {!!saved.length && <select aria-label="Import a catalog query" value="" onChange={e => {
          const s = saved.find(q => q.id === e.target.value); if (s) add([{...blank(), question:s.question, sql:s.sql, dialect:s.dialect}]);
        }}><option value="">From query library…</option>{saved.map(q => <option key={q.id} value={q.id}>{q.question || q.id}</option>)}</select>}</div></div>
      {rows.map((r, i) => <div className="studio-panel import-record" key={i}>
        <label>Business question <span className="sr-only">{i+1}</span><input required maxLength={2000} value={r.question} onChange={e => set(i, { question: e.target.value })}/></label>
        <label>SQL <span className="sr-only">{i+1}</span><textarea required rows={5} maxLength={64000} spellCheck={false} className="mono" value={r.sql} onChange={e => set(i, { sql: e.target.value })}/></label>
        <div className="studio-toolbar"><label>Source<select required value={r.connection || overview.connection} onChange={e => set(i, {connection:e.target.value})}>
          {r.connection && r.connection !== overview.connection && <option value={r.connection} disabled>{r.connection} (unavailable)</option>}
          <option value={overview.connection}>{overview.connection}</option></select></label>
          <label>Dialect<select value={r.dialect} onChange={e => set(i, {dialect:e.target.value})}><option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></label>
          {rows.length > 1 && <button type="button" className="link" onClick={() => setRows(rows.filter((_, n) => n !== i))}>Remove</button>}</div>
      </div>)}
      <button className="btn" type="button" onClick={() => setRows([...rows, blank()])}>Add another query</button>
      {!session && <Advanced title="Reporting scope and supporting documentation"><label>Reporting scope<input value={scope} maxLength={1000} onChange={e => setScope(e.target.value)}/></label>
        <label>Supporting documentation<textarea rows={4} value={documentation} maxLength={16000} onChange={e => setDoc(e.target.value)}/></label></Advanced>}
      {!session && status.llm?.configured && <label className="studio-check"><input type="checkbox" checked={infer} onChange={e => setInfer(e.target.checked)}/>
        Use {status.llm.model} to interpret the submitted SQL, questions and documentation</label>}
      {issue && <p role="alert" className="studio-alert">{issue}</p>}
      <button className="btn primary" disabled={rows.some(r => !r.sql.trim() || !r.question.trim() || (r.connection && r.connection !== overview.connection))}>
        {busy ? "Working…" : "Analyze queries"}</button>
    </fieldset></form></div>;
}
