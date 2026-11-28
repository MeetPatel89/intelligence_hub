import { useState, type ReactNode } from "react";
import { api, qs } from "../api";
import { useLoad } from "../state";

export type Session = {
  id: string; domain: string; title: string; state: string; owner: string; updated_at: string;
  revision: number; cs_id: string | null; base_version: number; total: number; analyzed: number; open: number; error: string | null;
};
export type Finding = { ref: string; label: string; type: string; layer: string; action: string; queries: string[];
  evidence: Record<string, boolean>; limitations?: string[] };
export type Decision = { id: string; title: string; detail: string; affected: string[]; queries: string[];
  options: Record<string, string>; dimension_options?: Record<string,string>; dimensions?: string[]; status: string; choice: string | null; actor: string | null; note: string; role: string };
export type Artifact = { artifact: string; dialect: string; connection: string; questions: string[]; complete: boolean;
  issues: string[]; inference_status: string | null };
export type Report = { query: string; mode: string; structural: string; reference: string; equivalence: string; columns?: string[];
  snapshot?: string; rows?: number; group_tests?: Record<string,string>; business_test?: string; expected_rows?: number; compiled_sql?: string; reference_count?: number; compiled_count?: number; limitation?: string };
type Issue = { element: string; level: string; message: string };
export type Workspace = Session & { queries: Artifact[]; findings: Finding[]; decisions: Decision[];
  current_version: number; approval: { by: string; at: string; digest: string } | null;
  report: { at: string; passed: boolean; queries: Report[]; structural: Issue[]; profiling: Issue[]; profiles?: {ref:string; kind:string; max_matches?:number; keys_seen?:number; rows?:number; unmapped_non_null?:number; limitation:string}[]; regression_failures: string[] } | null;
  change_set: { published_version: number | null } | null };
export type Overview = { connection: string; counts: Record<string, number>; sessions: Session[]; version: number };
export const pretty = (s: string) => (s || "").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
export const date = (s: string) => new Date(s).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
export const href = (path: string) => "#/" + path;
export function Link({ path, children, primary = false }: { path: string; children: ReactNode; primary?: boolean }) {
  return <a className={primary ? "btn primary" : undefined} href={href(path)}>{children}</a>;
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
export function Advanced({ title, children }: { title: string; children: ReactNode }) {
  return <details className="studio-advanced"><summary>{title}</summary>{children}</details>;
}
export function Pager({ offset, total, set, size = 30 }: { offset: number; total: number; set: (n: number) => void; size?: number }) {
  return total > size ? <div className="row gap studio-pager"><button className="btn small" disabled={!offset} onClick={() => set(Math.max(0, offset-size))}>Previous</button>
    <span>{offset+1}–{Math.min(total, offset+size)} of {total}</span>
    <button className="btn small" disabled={offset+size >= total} onClick={() => set(offset+size)}>Next</button></div> : null;
}
export function ObjectDetail({ objectRef, sid, path }: { objectRef: string; sid?: string; path: (r: string) => string }) {
  const [data, retry, , error] = useLoad(() => api.get("/api/studio/object" + qs({ ref: objectRef, session_id: sid })), [objectRef, sid]);
  const [direction, setDirection] = useState("upstream");
  const [filter, setFilter] = useState("");
  if (error || !data || data.ref !== objectRef) return <Load error={error} retry={retry}/>;
  const b = data.body;
  const deps = data[direction].filter((d: { label: string; ref: string }) => (d.label + d.ref).toLowerCase().includes(filter.toLowerCase()));
  return <section className="studio-panel inspector" aria-label="Definition details">
    <span className="muted small">{pretty(b.contract?.kind || objectRef.split(":")[0])}</span>
    <h2>{b.label || b.question || b.id}</h2>
    {b.description && <p>{b.description}</p>}
    {b.row_meaning && <p>{b.row_meaning}</p>}
    {b.contract?.fields && <p>Count distinct combinations of {b.contract.fields.map((c: { field: string }) => c.field).join(", ")}. Retain null components.</p>}
    {b.contract?.conditions && <p>Every one of the {b.contract.conditions.length} matching conditions must hold. Cardinality is {b.contract.cardinality}.</p>}
    {b.contract?.members && <p>Source values {b.contract.members.map((v: {text: string}) => v.text).join(", ")}</p>}
    {b.definition && <><p>{b.definition.scope} · {pretty(b.definition.mode)}</p>
      <Advanced title="Questions and approved inputs"><ul>{b.definition.questions.map((v: string) => <li key={v}>{v}</li>)}</ul>
        <p>Inputs: {Object.values(b.definition.inputs || {}).join(", ") || "None"}</p></Advanced></>}
    {b.sql && <Advanced title="Original SQL"><pre className="sql">{b.sql}</pre></Advanced>}
    {b.reporting_scope && <p>Reporting scope · {b.reporting_scope}</p>}
    {data.validation && <Advanced title="Validation and compiled variant"><p>Reference execution · {pretty(data.validation.reference)}</p>
      <p>Equivalence · {pretty(data.validation.equivalence)} · {data.validation.snapshot || "No source snapshot"}</p>
      {data.validation.limitation && <p>{data.validation.limitation}</p>}
      {data.validation.compiled_sql && <pre className="sql">{data.validation.compiled_sql}</pre>}</Advanced>}
    <Advanced title="Dependencies and impact">
      <div className="studio-toolbar"><select aria-label="Dependency direction" value={direction} onChange={e => setDirection(e.target.value)}>
        <option value="upstream">Depends on</option><option value="downstream">Used by</option></select>
        <input aria-label="Filter dependencies" placeholder="Filter by name or type" value={filter} onChange={e => setFilter(e.target.value)}/></div>
      {deps.length ? <ul className="studio-tree">{deps.map((d: {ref: string; label: string}) => <li key={d.ref}><Link path={path(d.ref)}>{d.label}</Link></li>)}</ul> : <p>No matching dependencies.</p>}
    </Advanced>
    <Advanced title="Structured definition"><pre>{JSON.stringify(b, null, 2)}</pre></Advanced>
    {!!data.changes.length && <Advanced title="Proposed changes"><pre>{JSON.stringify(data.changes, null, 2)}</pre></Advanced>}
    <Advanced title="Revision and review history">{data.history.length + data.decisions.length ? <>
      {data.history.map((r: any) => <p key={r.revision}>v{r.version} · {r.changed_by} · {date(r.changed_at)}</p>)}
      {data.decisions.map((d: any) => <p key={d.id}>{d.text} · {d.author}</p>)}</> : <p>No published revisions.</p>}</Advanced>
  </section>;
}
