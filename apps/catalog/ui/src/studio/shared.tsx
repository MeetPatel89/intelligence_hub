import { Badge, Button, Card, DataTable, Disclosure, href, LoadState, Toolbar } from "../ui";
import { useRef } from "react";
import { api, qs } from "../api";
import { useApp, useLoad } from "../state";
import { Dependencies } from "./Dependencies";
import { expressionText } from "../model";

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
export type Overview = { connection: string; counts: Record<string, number>; pending?: Record<string, number>; sessions: Session[]; version: number };
export const pretty = (s: string) => (s || "").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
export const date = (s: string) => new Date(s).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
export function Status({ value }: { value: string }) {
  return <Badge kind={value}>{pretty(value)}</Badge>;
}
export function SqlBlock({sql}: {sql: string}) {
  const tokens = sql.split(/(--[^\n]*|'(?:''|[^'])*'|\b(?:select|distinct|from|join|left|inner|where|exists|and|or|on|as|in|group|by|order|case|when|then|else|end|count|having|union|null)\b)/gi);
  return <pre className="sql"><code>{tokens.map((t,i) => i % 2 === 0 ? t :
    <span key={i} className={t.startsWith("'") ? "sql-string" : t.startsWith("--") ? "sql-comment" : "sql-keyword"}>{t}</span>)}</code></pre>;
}
export function Pager({ offset, total, set, size = 30 }: { offset: number; total: number; set: (n: number) => void; size?: number }) {
  return total > size ? <Toolbar><Button size="small" disabled={!offset} onClick={() => set(Math.max(0, offset-size))}>Previous</Button>
    <span>{offset+1}–{Math.min(total, offset+size)} of {total}</span>
    <Button size="small" disabled={offset+size >= total} onClick={() => set(offset+size)}>Next</Button></Toolbar> : null;
}
export function ObjectDetail({ objectRef, sid, cs, path, detail }: { objectRef: string; sid?: string; cs?: string | null; path: (r: string) => string; detail?:any }) {
  const [data, retry, , error] = useLoad(() => detail ? Promise.resolve(detail) :
    api.get("/api/studio/object" + qs({ ref: objectRef, session_id: sid, cs_id: cs })), [objectRef, sid, cs,detail]);
  if (error || !data || data.ref !== objectRef) return <LoadState error={error} retry={retry}/>;
  const b = data.body;
  return <Card className="stack inspector" aria-label="Definition details">
    <span className="muted small">{pretty(objectRef.split(":")[0])}</span>
    <h2>{b.label || b.question || b.name || b.id}</h2>
    {b.description && <p>{b.description}</p>}
    {b.columns && objectRef.startsWith("technical:") && <Disclosure title={`Physical columns (${b.columns.length})`}>
      <DataTable><thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th>Declared key</th></tr></thead>
      <tbody>{b.columns.map(c => <tr key={c.name}><td>{c.name}</td><td>{c.type}</td><td>{c.nullable ? "Yes" : "No"}</td><td>{c.pk ? "Primary key" : "—"}</td></tr>)}</tbody></DataTable></Disclosure>}
    {b.row_meaning && <p>{b.row_meaning}</p>}
    {b.expression && objectRef.startsWith("metric:") && <p><span className="mono">{expressionText(b.expression)}</span>{b.dataset ? ` over ${b.dataset}` : ""}</p>}
    {b.from_columns && <p>{b.from} → {b.to} on {b.from_columns.map((c: string, i: number) => `${c} = ${b.to_columns[i]}`).join(" and ")} · {pretty(b.cardinality)}</p>}
    {b.sql && <><p>{b.scope} · {pretty(b.status)} · {b.semantic_query ? "modelled from the catalog" : "reviewed SQL only"}</p>
      <Disclosure title="Questions and approved inputs"><ul>{[b.question, ...(b.questions || [])].map((v: string) => <li key={v}>{v}</li>)}</ul>
        <p>Inputs: {(b.parameters || []).map((p: any) => `${p.name}${p.field ? ` (${p.field})` : ""}`).join(", ") || "None"}</p></Disclosure></>}
    {b.sql && <Disclosure title="Original SQL"><SqlBlock sql={b.sql}/></Disclosure>}
    {b.reporting_scope && <p>Reporting scope · {b.reporting_scope}</p>}
    {data.validation && <Disclosure title="Validation and compiled variant"><p>Reference execution · {pretty(data.validation.reference)}</p>
      <p>Equivalence · {pretty(data.validation.equivalence)} · {data.validation.snapshot || "No source snapshot"}</p>
      {data.validation.limitation && <p>{data.validation.limitation}</p>}
      {data.validation.compiled_sql && <SqlBlock sql={data.validation.compiled_sql}/>}</Disclosure>}
    <Disclosure title="Dependencies and impact" keepMounted>
      <Dependencies focus={{ref: objectRef, label: b.label || b.question || b.name || b.id}} upstream={data.upstream}
        downstream={data.downstream} session={sid} cs={cs} url={ref => href(path(ref))}/>
    </Disclosure>
    <Disclosure title="Structured definition"><pre className="code-block">{JSON.stringify(b, null, 2)}</pre></Disclosure>
    {!!data.changes.length && <Disclosure title="Changes from the base revision">
      <ul>{data.descriptions.map((change: string, i: number) => <li key={i}>{change}</li>)}</ul>
      <Disclosure title="Structured diff"><pre className="code-block">{JSON.stringify(data.changes, null, 2)}</pre></Disclosure></Disclosure>}
    <Disclosure title="Revision and review history">{data.history.length + data.decisions.length ? <>
      {data.history.map((r: any) => <p key={r.revision}>v{r.version} · {r.changed_by} · {date(r.changed_at)}</p>)}
      {data.decisions.map((d: any) => <p key={d.id}>{d.text} · {d.author}</p>)}</> : <p>No published revisions.</p>}</Disclosure>
  </Card>;
}

export function objectPath(ref: string, origin: string, cs: string | null, session?: string) {
  return "studio/object/" + encodeURIComponent(ref) + qs({from:origin, cs, session});
}

/** New or changed reviewed SQL goes through Knowledge Studio: open a session for it and start the analysis. */
export function useAnalyzeQuery() {
  const { status, model, go, refreshAll, toast } = useApp();
  const requestKey = useRef(crypto.randomUUID());
  return async (body: any, targetCs: string | null) => {
    const query = { connection: body.connection || status.connection, dialect: body.dialect, sql: body.sql, question: body.question,
      label: body.label || "", description: body.description || "", ai_context: body.ai_context?.instructions || "" };
    const session = await api.post("/api/studio/sessions", { staging: "selective", cs_id: targetCs, title: body.question.slice(0, 180),
      domain: body.domain, domain_label: model.elements.domain[body.domain]?.label || body.domain, scope: body.scope || "",
      request_key: requestKey.current, queries: [query] });
    go("studio/" + session.id + "/queries");
    if (session.state === "draft") {
      try { await api.post(`/api/studio/sessions/${session.id}/analyze`, { revision: session.revision }); refreshAll(); }
      catch (e: any) { toast("Query saved. " + e.message, "err"); }
    }
  };
}
