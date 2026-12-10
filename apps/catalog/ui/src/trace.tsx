import { useState, type CSSProperties } from "react";
import { Badge, CopyButton, DataTable, Disclosure, Metric, Tabs } from "./ui";
import { CallList, duration, money, number, type Call } from "./usage";

export type Span = { name: string; start_ms: number; duration_ms: number | null; depth: number; status: string; detail: Record<string, any> };
export type Candidate = { ref: string; label: string; score: number; lexical: number; vector: number;
  via?: string | null; why?: string | null; chosen?: boolean; tied?: boolean; close?: boolean; named?: boolean };
export type Retrieval = { purpose: string; mode: string; warnings: string[]; candidates: Candidate[]; reason?: string; tie_margin?: number;
  considered?: number };
export type Attempt = { output: string; error: string | null };
export type Trace = {
  duration_ms: number; spans: Span[]; retrieval: Retrieval[];
  planner: { used: string; requested?: string; llm?: { system: string; context: string; datasets: string[]; attempts: Attempt[] } } | null;
  usage: { model_calls: number; execution_tokens: number; cost_micro_usd: number | null; calls: Call[]; duration_ms?: number } | null;
};

const OPEN_KEY = "verify.trace.open";
const TABS = ["Retrieval", "Context", "Model calls"];
const read = (key: string) => { try { return localStorage.getItem(key); } catch { return null; } };
const write = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* Kept for this page only. */ } };
const score = (value: number) => value ? value.toFixed(3) : "—";

/** What happened behind one answer, for developers and reviewers: timings, retrieval, model context and usage. */
export function TracePanel({ trace, label = "Developer trace" }: { trace: Trace; label?: string }) {
  const [tab, setTab] = useState(() => TABS.includes(read("verify.trace.tab") || "") ? read("verify.trace.tab")! : TABS[0]);
  const usage = trace.usage;
  const calls = usage?.calls || [];
  const chat = calls.filter(c => c.operation === "chat").length;
  const modes = [...new Set(trace.retrieval.map(r => r.mode).filter(Boolean))];
  const summary = [duration(trace.duration_ms), `${number(chat)} model call${chat === 1 ? "" : "s"}`,
    `${number(usage?.execution_tokens ?? 0)} tokens`, money(usage?.cost_micro_usd ?? (calls.length ? null : 0)),
    modes.length ? `${modes.join(" and ")} retrieval` : "no retrieval"];
  const total = Math.max(trace.duration_ms, 1);
  return <section className="trace" aria-label={label}>
    <Disclosure open={read(OPEN_KEY) === "1"} onToggle={open => write(OPEN_KEY, open ? "1" : "0")}
      title={<span className="trace-summary"><b>Trace</b>{summary.map(s => <span key={s}>{s}</span>)}</span>}>
      <div className="trace-body">
        <div className="metrics trace-metrics">
          <Metric label="Total time">{duration(trace.duration_ms)}</Metric>
          <Metric label="Model calls">{number(chat)}</Metric>
          <Metric label="Tokens">{number(usage?.execution_tokens ?? 0)}</Metric>
          <Metric label="Cost">{money(usage?.cost_micro_usd ?? (calls.length ? null : 0))}</Metric>
          <Metric label="Planner">{trace.planner?.used || "verified query"}</Metric>
        </div>
        <DataTable dense aria-label="Answer steps" className="trace-steps">
          <thead><tr><th scope="col">Step</th><th scope="col" className="num">Start</th><th scope="col" className="num">Time</th>
            <th scope="col" className="trace-timeline-head"><span className="sr-only">Timeline</span></th></tr></thead>
          <tbody>{trace.spans.map((s, i) => {
            const style = { "--offset": `${(s.start_ms / total) * 100}%`, "--share": `${Math.max(((s.duration_ms ?? 0) / total) * 100, .5)}%`,
              "--depth": s.depth } as CSSProperties;
            const facts = Object.entries(s.detail || {}).filter(([k]) => k !== "error").map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`);
            return <tr key={i} className={s.status === "error" ? "error" : undefined}>
              <td style={style} className="trace-step"><span>{s.name}</span>
                {s.status === "error" && <Badge tone="danger">failed</Badge>}
                {(facts.length > 0 || s.detail?.error) && <small className="muted">{s.detail?.error || facts.join(" · ")}</small>}</td>
              <td className="num mono">{duration(s.start_ms)}</td>
              <td className="num mono">{duration(s.duration_ms)}</td>
              <td className="trace-timeline" style={style}><span className="trace-bar" aria-hidden="true" /></td>
            </tr>;
          })}</tbody>
        </DataTable>
        <Tabs label="Trace details" tabs={TABS} active={tab} onChange={t => { setTab(t); write("verify.trace.tab", t); }} />
        {tab === "Retrieval" && <RetrievalTab retrieval={trace.retrieval} />}
        {tab === "Context" && <ContextTab planner={trace.planner} />}
        {tab === "Model calls" && (calls.length ? <div className="small"><CallList calls={calls} /></div>
          : <p className="muted small">No model or embedding calls were made for this answer.</p>)}
      </div>
    </Disclosure>
  </section>;
}

export function RetrievalTab({ retrieval }: { retrieval: Retrieval[] }) {
  if (!retrieval.length) return <p className="muted small">Retrieval did not run: the question matched an approved wording exactly.</p>;
  return <div className="stack">{retrieval.map((r, i) => <div key={i} className="stack">
    <div className="small"><b>{r.purpose}</b> <span className="muted">· {r.mode} search · {r.considered != null && r.considered > r.candidates.length
      ? `best ${r.candidates.length} of ${r.considered}` : `${r.candidates.length} candidates`}
      {r.tie_margin != null && ` · ties within ${Math.round(r.tie_margin * 100)}%`}</span></div>
    {r.reason && <div className="small muted">{r.reason}</div>}
    {r.warnings.map(w => <div key={w} className="small warn-text">{w}</div>)}
    <DataTable dense aria-label={`${r.purpose} candidates`}>
      <thead><tr><th scope="col">Candidate</th><th scope="col" className="num">Score</th><th scope="col" className="num">Words</th>
        <th scope="col" className="num">Meaning</th><th scope="col">Matched on</th><th scope="col"><span className="sr-only">Outcome</span></th></tr></thead>
      <tbody>{r.candidates.map(c => <tr key={c.ref}>
        <td><span>{c.label}</span> <span className="mono tiny muted">{c.ref}</span></td>
        <td className="num mono">{score(c.score)}</td><td className="num mono">{score(c.lexical)}</td><td className="num mono">{score(c.vector)}</td>
        <td className="small">{c.via || c.why || ""}</td>
        <td>{c.chosen ? <Badge tone="success">chosen</Badge> : c.tied ? <Badge tone="warning">tied</Badge>
          : c.close ? <Badge tone="draft">suggested</Badge> : null}</td>
      </tr>)}</tbody>
    </DataTable>
  </div>)}</div>;
}

function ContextTab({ planner }: { planner: Trace["planner"] }) {
  if (!planner) return <p className="muted small">No planner ran: an approved verified query answered.</p>;
  const llm = planner.llm;
  if (!llm) return <p className="muted small">The rule-based planner answered. It reads the catalog directly and sends nothing to a model.</p>;
  return <div className="stack">
    <div className="small muted">{planner.used === "llm" ? "Planned by the model." : "The model's plans failed; the rule-based planner answered."}
      {" "}Datasets described in full: {llm.datasets.join(", ") || "none"}.</div>
    <TextBlock title="System prompt" text={llm.system} />
    <TextBlock title="Catalog context and question" text={llm.context} />
    {llm.attempts.map((a, i) => <TextBlock key={i} title={`Attempt ${i + 1} output`} text={a.output}
      note={a.error ? `Rejected: ${a.error}` : "Accepted"} tone={a.error ? "danger" : "success"} />)}
  </div>;
}

function TextBlock({ title, text, note, tone }: { title: string; text: string; note?: string; tone?: "danger" | "success" }) {
  return <div className="trace-text">
    <div className="row between"><span className="small"><b>{title}</b> {note && <Badge tone={tone}>{note}</Badge>}</span>
      <CopyButton text={text} label={`Copy ${title.toLowerCase()}`} /></div>
    <pre className="code-block" tabIndex={0}>{text}</pre>
  </div>;
}
