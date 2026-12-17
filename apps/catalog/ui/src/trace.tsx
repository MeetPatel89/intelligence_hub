import { useState, type ReactNode } from "react";
import { Alert, Badge, CopyButton, DataTable, Disclosure, Tabs } from "./ui";
import { Layers } from "./ui/icons";
import { branches, StepLabel, StepStatus, TimeAxis, TimeBar } from "./waterfall";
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
export function TracePanel({ trace, label = "Developer trace", inspect }: { trace: Trace; label?: string; inspect?: ReactNode }) {
  const [tab, setTab] = useState(() => TABS.includes(read("verify.trace.tab") || "") ? read("verify.trace.tab")! : TABS[0]);
  const usage = trace.usage;
  const calls = usage?.calls || [];
  const chat = calls.filter(c => c.operation === "chat").length;
  const modes = [...new Set(trace.retrieval.map(r => r.mode).filter(Boolean))];
  const summary = [duration(trace.duration_ms), `${number(chat)} model call${chat === 1 ? "" : "s"}`,
    `${number(usage?.execution_tokens ?? 0)} tokens`, money(usage?.cost_micro_usd ?? (calls.length ? null : 0)),
    modes.length ? `${modes.join(" and ")} retrieval` : "no retrieval"];
  const total = Math.max(trace.duration_ms, 1);
  const steps = branches(trace.spans);
  return <section className="trace" aria-label={label}>
    <Disclosure className="trace-panel" open={read(OPEN_KEY) === "1"} onToggle={open => write(OPEN_KEY, open ? "1" : "0")}
      title={<span className="trace-summary"><b>Trace</b>{summary.map(s => <span key={s}>{s}</span>)}</span>} actions={inspect}>
      <div className="trace-body">
        <div className="trace-waterfall">
          <DataTable dense aria-label="Answer steps" className="trace-steps">
            <thead><tr><th scope="col">Step</th><th scope="col" className="num">Start</th><th scope="col" className="num">Duration</th>
              <th scope="col" className="trace-timing"><span className="sr-only">Timeline</span><TimeAxis total={total} /></th></tr></thead>
            <tbody>{steps.map((branch, i) => {
              const s = branch.item;
              const facts = Object.entries(s.detail || {}).filter(([k]) => k !== "error");
              return <tr key={i}>
                <td className="trace-step">
                  <StepLabel branch={branch} icon={branch.hasChildren && <Layers />} parentName={branch.parent?.item.name}>
                    <span className="step-title">{s.name}</span> <StepStatus status={s.status} />
                    {s.detail?.error ? <span className="trace-facts err-text">{s.detail.error}</span> :
                      facts.length > 0 && <span className="trace-facts">{facts.map(([key, value]) =>
                        <span key={key}><span className="muted">{key.replaceAll("_", " ")}</span> {String(value)}</span>)}</span>}
                  </StepLabel>
                </td>
                <td className="num muted">{duration(s.start_ms)}</td>
                <td className="num">{duration(s.duration_ms)}</td>
                <td className="trace-timing"><TimeBar step={s} total={total} group={branch.hasChildren} /></td>
              </tr>;
            })}</tbody>
          </DataTable>
          <div className="time-note row between wrap gap">
            <span>Planner <b>{trace.planner?.used || "verified query"}</b></span>
            {steps.some(step => step.hasChildren) && <span>Parent durations include nested steps.</span>}
          </div>
        </div>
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
  return <div className="stack">{retrieval.map((r, i) => <div key={i} className="retrieval">
    <div className="cluster small"><b>{r.purpose}</b><span className="muted">{r.mode} search</span>
      <span className="muted">{r.considered != null && r.considered > r.candidates.length
        ? `best ${r.candidates.length} of ${r.considered}` : `${r.candidates.length} candidate${r.candidates.length === 1 ? "" : "s"}`}</span>
      {r.tie_margin != null && <span className="muted">ties within {Math.round(r.tie_margin * 100)}%</span>}</div>
    {r.reason && <div className="small">{r.reason}</div>}
    {r.warnings.map(w => <Alert role="note" key={w} className="small">{w}</Alert>)}
    <DataTable dense aria-label={`${r.purpose} candidates`}>
      <thead><tr><th scope="col">Candidate</th><th scope="col" className="num">Score</th><th scope="col" className="num">Words</th>
        <th scope="col" className="num">Meaning</th><th scope="col">Matched on</th><th scope="col">Outcome</th></tr></thead>
      <tbody>{r.candidates.map(c => <tr key={c.ref} className={c.chosen ? "selected" : undefined}>
        <td><span>{c.label}</span> <span className="mono tiny muted">{c.ref}</span></td>
        <td className="num mono"><b>{score(c.score)}</b></td><td className="num mono">{score(c.lexical)}</td><td className="num mono">{score(c.vector)}</td>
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
      note={a.error ? "Rejected" : "Accepted"} error={a.error} />)}
  </div>;
}

function TextBlock({ title, text, note, error }: { title: string; text: string; note?: string; error?: string | null }) {
  return <div className="trace-text">
    <div className="row between wrap gap"><span className="small"><b>{title}</b> {note && <Badge tone={error ? "danger" : "success"}>{note}</Badge>}</span>
      <CopyButton text={text} label={`Copy ${title.toLowerCase()}`} /></div>
    {error && <Alert tone="danger" role="note" className="small">{error}</Alert>}
    <pre className="code-block" tabIndex={0}>{text}</pre>
  </div>;
}
