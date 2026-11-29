import { type ReactNode } from "react";
import { api, qs } from "../api";
import { useLoad } from "../state";
import { Dependencies } from "./Dependencies";

export type Session = {
  id: string; domain: string; title: string; state: string; owner: string; updated_at: string;
  revision: number; cs_id: string | null; base_version: number; total: number; analyzed: number; open: number; error: string | null;
};
export type Finding = { ref: string; label: string; type: string; layer: string; action: string; queries: string[];
  evidence: Record<string, boolean>; limitations?: string[] };
export type Decision = { id: string; title: string; detail: string; affected: string[]; queries: string[];
  options: Record<string, string>; dimension_options?: Record<string,string>; dimensions?: string[]; status: string; choice: string | null; actor: string | null; note: string; role: string };
export type Artifact = { artifact: string; dialect: string; connection: string; questions: string[]; complete: boolean;
  issues: string[]; inference_status: string | null; inference_detail?: string };
export type Report = { query: string; mode: string; structural: string; reference: string; equivalence: string; columns?: string[];
  snapshot?: string; rows?: number; reference_dialect?: string; execution_dialect?: string; holdouts?: {question:string; expect:string; outcome:string; passed:boolean}[]; group_tests?: Record<string,string>; business_test?: string; expected_rows?: number; compiled_sql?: string; reference_count?: number; compiled_count?: number; limitation?: string };
type Issue = { element: string; level: string; message: string };
export type Workspace = Session & { context: {staging?: string}; selected?: string[]; staged?: string[];
  draft_revision?: string; draft_changed?: boolean; queries: Artifact[]; findings: Finding[]; decisions: Decision[];
  current_version: number; approval: { by: string; at: string; digest: string } | null;
  report: { at: string; passed: boolean; queries: Report[]; structural: Issue[]; profiling: Issue[]; profiles?: {ref:string; kind:string; max_matches?:number; keys_seen?:number; rows?:number; unmapped_non_null?:number; limitation:string}[]; regression_failures: string[] } | null;
  change_set: { published_version: number | null } | null };
export type Overview = { connection: string; counts: Record<string, number>; sessions: Session[]; version: number };
export const pretty = (s: string) => (s || "").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
export const date = (s: string) => new Date(s).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
export const href = (path: string) => "#/" + path;
export function Link({ path, children, primary = false, origin }: { path: string; children: ReactNode; primary?: boolean; origin?:string }) {
  return <a className={primary ? "btn primary" : undefined} href={href(path)} onClick={e=>{
    if (origin && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) history.replaceState(history.state,"",href(origin));
  }}>{children}</a>;
}
export function Status({ value }: { value: string }) {
  const color = ["ready", "published", "passed", "approved", "resolved"].includes(value) ? "good" :
    ["failed", "repair_required"].includes(value) ? "bad" : ["awaiting_review", "inconclusive", "deferred"].includes(value) ? "wait" : "";
  return <span className={`studio-status ${color}`}>{pretty(value)}</span>;
}
export function Load({ error, retry }: { error?: string | null; retry?: () => void }) {
  return error ? <p role="alert" className="studio-alert">{error} {retry && <button className="link" onClick={retry}>Retry</button>}</p> :
    <p role="status" className="muted">Loading…</p>;
}
export function SqlBlock({sql}: {sql: string}) {
  const tokens = sql.split(/(--[^\n]*|'(?:''|[^'])*'|\b(?:select|distinct|from|join|left|inner|where|exists|and|or|on|as|in|group|by|order|case|when|then|else|end|count|having|union|null)\b)/gi);
  return <pre className="sql"><code>{tokens.map((t,i) => i % 2 === 0 ? t :
    <span key={i} className={t.startsWith("'") ? "sql-string" : t.startsWith("--") ? "sql-comment" : "sql-keyword"}>{t}</span>)}</code></pre>;
}
export function Advanced({ title, children }: { title: string; children: ReactNode }) {
  return <details className="studio-advanced"><summary>{title}</summary>{children}</details>;
}
export function Pager({ offset, total, set, size = 30 }: { offset: number; total: number; set: (n: number) => void; size?: number }) {
  return total > size ? <div className="row gap studio-pager"><button className="btn small" disabled={!offset} onClick={() => set(Math.max(0, offset-size))}>Previous</button>
    <span>{offset+1}–{Math.min(total, offset+size)} of {total}</span>
    <button className="btn small" disabled={offset+size >= total} onClick={() => set(offset+size)}>Next</button></div> : null;
}
export function ObjectDetail({ objectRef, sid, cs, path, detail }: { objectRef: string; sid?: string; cs?: string | null; path: (r: string) => string; detail?:any }) {
  const [data, retry, , error] = useLoad(() => detail ? Promise.resolve(detail) :
    api.get("/api/studio/object" + qs({ ref: objectRef, session_id: sid, cs_id: cs })), [objectRef, sid, cs,detail]);
  if (error || !data || data.ref !== objectRef) return <Load error={error} retry={retry}/>;
  const b = data.body;
  return <section className="studio-panel inspector" aria-label="Definition details">
    <span className="muted small">{pretty(b.contract?.kind || objectRef.split(":")[0])}</span>
    <h2>{b.label || b.question || b.id}</h2>
    {b.description && <p>{b.description}</p>}
    {b.columns && objectRef.startsWith("technical:") && <Advanced title={`Physical columns (${b.columns.length})`}>
      <table className="studio-table"><thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th>Declared key</th></tr></thead>
      <tbody>{b.columns.map(c => <tr key={c.name}><td>{c.name}</td><td>{c.type}</td><td>{c.nullable ? "Yes" : "No"}</td><td>{c.pk ? "Primary key" : "—"}</td></tr>)}</tbody></table></Advanced>}
    {b.row_meaning && <p>{b.row_meaning}</p>}
    {b.contract?.fields && <p>Count distinct combinations of {b.contract.fields.map((c: { field: string }) => c.field).join(", ")}. Retain null components.</p>}
    {b.contract?.conditions && <p>Every one of the {b.contract.conditions.length} matching conditions must hold. Cardinality is {b.contract.cardinality}.</p>}
    {b.contract?.members && <p>Source values {b.contract.members.map((v: {text: string}) => v.text).join(", ")}</p>}
    {b.definition && <><p>{b.definition.scope} · {pretty(b.definition.mode)}</p>
      <Advanced title="Questions and approved inputs"><ul>{b.definition.questions.map((v: string) => <li key={v}>{v}</li>)}</ul>
        <p>Inputs: {Object.values(b.definition.inputs || {}).join(", ") || "None"}</p></Advanced></>}
    {b.sql && <Advanced title="Original SQL"><SqlBlock sql={b.sql}/></Advanced>}
    {b.reporting_scope && <p>Reporting scope · {b.reporting_scope}</p>}
    {data.validation && <Advanced title="Validation and compiled variant"><p>Reference execution · {pretty(data.validation.reference)}</p>
      <p>Equivalence · {pretty(data.validation.equivalence)} · {data.validation.snapshot || "No source snapshot"}</p>
      {data.validation.limitation && <p>{data.validation.limitation}</p>}
      {data.validation.compiled_sql && <SqlBlock sql={data.validation.compiled_sql}/>}</Advanced>}
    <Advanced title="Dependencies and impact">
      <Dependencies focus={{ref: objectRef, label: b.label || b.question || b.id}} upstream={data.upstream}
        downstream={data.downstream} session={sid} cs={cs} url={ref => href(path(ref))}/>
    </Advanced>
    <Advanced title="Structured definition"><pre>{JSON.stringify(b, null, 2)}</pre></Advanced>
    {!!data.changes.length && <Advanced title="Changes from the base revision">
      <ul>{data.descriptions.map((change: string, i: number) => <li key={i}>{change}</li>)}</ul>
      <Advanced title="Structured diff"><pre>{JSON.stringify(data.changes, null, 2)}</pre></Advanced></Advanced>}
    <Advanced title="Revision and review history">{data.history.length + data.decisions.length ? <>
      {data.history.map((r: any) => <p key={r.revision}>v{r.version} · {r.changed_by} · {date(r.changed_at)}</p>)}
      {data.decisions.map((d: any) => <p key={d.id}>{d.text} · {d.author}</p>)}</> : <p>No published revisions.</p>}</Advanced>
  </section>;
}

export function objectPath(ref: string, origin: string, cs: string | null, session?: string) {
  return "studio/object/" + encodeURIComponent(ref) + qs({from:origin, cs, session});
}
