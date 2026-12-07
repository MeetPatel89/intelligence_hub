import { useContext, type CSSProperties, type ReactNode } from "react";
import { qs } from "../../api";
import { useApp } from "../../state";
import { SqlBlock } from "../../studio/shared";
import { RetrievalTab } from "../../trace";
import { Alert, Badge, DataTable, EmptyState, Link } from "../../ui";
import { Activity, Cpu, Database, Layers, Search, Wrench } from "../../ui/icons";
import { duration, money, number } from "../../usage";
import { Body, Facts, MessageBody, RunContent, Transcript } from "./parts";
import { bodyText, isStub, missingNote, reveal, words, type Message, type RunCall, type RunMeta, type RunStep, type Stub } from "./shared";

const ICONS: Record<string, typeof Cpu> = { model: Cpu, tool: Wrench, retrieval: Search, context: Layers, sql: Database };
const KINDS: Record<string, string> = { model: "Model call", tool: "Tool", retrieval: "Search", context: "Context", sql: "SQL", step: "Step" };
const ENDED: Record<string, [string, "danger" | "warning" | "neutral"]> = {
  error: ["failed", "danger"], limit: ["limit reached", "warning"], stopped: ["stopped", "neutral"] };
const score = (value: number) => value ? value.toFixed(3) : "—";
const tokensOf = (calls: RunCall[]) => calls.reduce((sum, call) => sum + (call.usage.execution_tokens || 0), 0);

/** Every step of a run in order, with a bar for when it ran, and the selected step in full beside it. */
export function Timeline({ meta, total, runId }: { meta: RunMeta; total: number; runId: string }) {
  const { route, go } = useApp();
  const bySpan = new Map<number, RunCall[]>();
  for (const call of meta.calls) if (call.span != null) bySpan.set(call.span, [...(bySpan.get(call.span) || []), call]);
  const steps = meta.steps;
  if (!steps.length) return <EmptyState>This run recorded no steps.</EmptyState>;
  const wanted = Number(route.query.get("step") ?? NaN);
  const selected = steps.find(step => step.id === wanted) || steps.find(step => step.status === "error") || steps[0];
  const span = Math.max(total, ...steps.map(step => step.start_ms + (step.duration_ms || 0)), 1);
  const path = (id: number) => `runs/${runId}${qs({ tab: "timeline", step: id })}`;
  return <div className="run-timeline">
    <ol className="run-steps" aria-label="Steps">{steps.map(step => {
      const Icon = ICONS[step.kind] || Activity;
      const calls = bySpan.get(step.id) || [];
      const style = { "--depth": step.depth, "--offset": `${(step.start_ms / span) * 100}%`,
        "--share": `${Math.max(((step.duration_ms || 0) / span) * 100, .5)}%` } as CSSProperties;
      return <li key={step.id}>
        <Link path={path(step.id)} className={`run-step ${step.status}`} style={style}
          aria-current={step.id === selected.id ? "true" : undefined}
          onClick={event => { event.preventDefault(); go(path(step.id)); }}>
          <span className="run-step-name"><Icon aria-hidden="true" /><span><b>{step.name}</b> <Shown stub={step.shown} /></span>
            {ENDED[step.status] && <Badge tone={ENDED[step.status][1]}>{ENDED[step.status][0]}</Badge>}</span>
          <span className="run-step-figures">{calls.length > 0 && <span>{number(tokensOf(calls))} tok</span>}
            <span>{duration(step.duration_ms)}</span></span>
          <span className="run-step-bar" aria-hidden="true" />
        </Link>
      </li>;
    })}</ol>
    <StepDetail key={selected.id} step={selected} calls={bySpan.get(selected.id) || []} meta={meta} />
  </div>;
}

function Shown({ stub }: { stub?: Stub }) {
  const { content } = useContext(RunContent);
  const text = stub && bodyText(content, stub);
  return text ? <span className="muted">{text}</span> : null;
}

function StepDetail({ step, calls, meta }: { step: RunStep; calls: RunCall[]; meta: RunMeta }) {
  const { content, state } = useContext(RunContent);
  const { data } = step;
  const chats = meta.calls.filter(call => call.operation === "chat");
  const facts: [string, ReactNode][] = Object.entries(step.detail).map(([key, value]) =>
    [words(key).replace(/^./, c => c.toUpperCase()), isStub(value) ? bodyText(content, value) ?? missingNote(value, state) : String(value)]);
  const rest = Object.entries(data).filter(([key]) => !HANDLED.has(key));
  return <section className="run-step-detail" aria-label="Selected step">
    <header className="run-step-head">
      <h2>{step.name} <Shown stub={step.shown} /></h2>
      <div className="cluster small muted">
        <span>{KINDS[step.kind] || words(step.kind)}</span>
        <span>Started at {duration(step.start_ms)}</span><span>Took {duration(step.duration_ms)}</span>
        {ENDED[step.status] && <Badge tone={ENDED[step.status][1]}>{ENDED[step.status][0]}</Badge>}
        {!step.live && <span>Not shown to the person while it ran</span>}
      </div>
    </header>
    <Facts items={[...facts, ["Call ID", data.call_id && <span className="mono">{data.call_id}</span>],
      ["Fell back", data.fallback && <Inline value={data.fallback} />]]} />
    {data.truncated && <Alert>The result was longer than a tool result may be, so the model saw a shortened copy. The whole result is below.</Alert>}
    {calls.map((call, index) => <CallView key={index} call={call}
      previous={call.operation === "chat" ? chats[chats.indexOf(call) - 1] : undefined} />)}
    <Body title="Arguments" value={data.arguments} />
    <Body title="Result" value={data.result} />
    <Body title="Model output" value={data.output} />
    <Body title="Error" value={data.error} tone="danger" />
    <Body title="Search text" value={data.query} code={false} />
    {data.warnings?.map((warning: any, index: number) => <Alert key={index}><Inline value={warning} /></Alert>)}
    {data.statements && <Statements statements={data.statements} />}
    {data.parts && <Sections parts={data.parts} />}
    {data.history?.length > 0 && <div className="stack"><b className="small">Conversation as received</b>
      <Transcript label="Conversation as received" messages={data.history.map((m: any): Message => ({ role: m.role, text: m.content }))} /></div>}
    {data.hits && <Hits hits={data.hits} />}
    {data.retrieval && <div className="run-table"><RetrievalTab retrieval={reveal(content, data.retrieval)} /></div>}
    {data.planner && <Planner planner={data.planner} />}
    {rest.map(([key, value]) => <Body key={key} title={words(key)} value={JSON.stringify(reveal(content, value), null, 2)} />)}
  </section>;
}
const HANDLED = new Set(["call_id", "fallback", "truncated", "arguments", "result", "output", "error", "query", "warnings",
  "statements", "parts", "history", "hits", "retrieval", "planner"]);

function Inline({ value }: { value: any }) {
  const { content, state } = useContext(RunContent);
  return <>{isStub(value) ? bodyText(content, value) ?? missingNote(value, state) : String(value)}</>;
}

/** One model or embedding call: what was sent, what came back and what it cost. */
export function CallView({ call, previous }: { call: RunCall; previous?: RunCall }) {
  const usage = call.usage;
  const reported = usage.usage_source === "reported";
  const seen = previous?.messages && new Set([...previous.messages, previous.reply].map(message => JSON.stringify(message)));
  const fresh = seen && new Set((call.messages || []).flatMap((message, index) => seen.has(JSON.stringify(message)) ? [] : [index]));
  return <div className="run-call stack">
    <Facts items={[
      ["Model", <>{usage.model}{call.served_model && call.served_model !== usage.model && <span className="muted"> · served by {call.served_model}</span>}</>],
      ["Finish reason", call.finish_reason && words(call.finish_reason)],
      ["Response ID", call.response_id && <span className="mono">{call.response_id}</span>],
      ["Input tokens", reported ? <>{number(usage.input_tokens)}{usage.cached_input_tokens > 0 && <span className="muted"> · {number(usage.cached_input_tokens)} cached</span>}
        <span className="muted"> · estimated {number(usage.estimated_input)}</span></> : <>{number(usage.estimated_input)} <span className="muted">estimated</span></>],
      ["Output tokens", reported && <>{number(usage.output_tokens)}{usage.reasoning_tokens > 0 && <span className="muted"> · {number(usage.reasoning_tokens)} reasoning</span>}</>],
      ["Cost", call.usage.cost_micro_usd != null && <>{money(usage.cost_micro_usd)}{usage.cost_estimated ? " (estimated)" : ""}</>],
      ["Output limit", call.max_output_tokens != null && `${number(call.max_output_tokens)} tokens${call.json_output ? " · JSON output" : ""}`],
      ["Tools offered", call.tools && number(call.tools.names.length)],
      ["Attempts", usage.attempts > 1 && number(usage.attempts)],
    ]} />
    {call.error && <Body title={`${call.error.type}${call.error.reason ? ` (${words(call.error.reason)})` : ""}`} value={call.error.message} note="failed" tone="danger" />}
    {call.reply && <div className="stack"><b className="small">Reply</b>
      <div className="run-message assistant"><MessageBody message={call.reply} /></div></div>}
    {call.messages && <div className="stack"><b className="small">Messages sent ({call.messages.length})</b>
      <Transcript label="Messages sent" messages={call.messages} fresh={fresh} /></div>}
  </div>;
}

function Statements({ statements }: { statements: any[] }) {
  const { content, state } = useContext(RunContent);
  return <div className="stack"><b className="small">SQL run against the source ({statements.length})</b>
    {statements.map((statement, index) => {
      const sql = isStub(statement.sql) ? bodyText(content, statement.sql) : null;
      return <div key={index} className="run-statement">
        {sql != null ? <SqlBlock sql={sql} /> : <p className="run-missing small">{missingNote(statement.sql, state)}</p>}
        <div className="cluster small muted">
          {statement.error ? <Badge tone="danger">failed</Badge> : <span>{number(statement.rows)} row{statement.rows === 1 ? "" : "s"}{statement.truncated ? " (cut at the row limit)" : ""}</span>}
          <span>{duration(statement.duration_ms)}</span>
        </div>
        {statement.error && <Body title="Error" value={statement.error} />}
        {isStub(statement.params) && statement.params.bytes > 2 && <Body title="Parameters" value={statement.params} />}
      </div>;
    })}</div>;
}

/** Each part of the context considered for the prompt: how large it was and whether it went in. */
export function Sections({ parts }: { parts: { title: string; chars: number; required: boolean; kept: boolean }[] }) {
  const largest = Math.max(...parts.map(part => part.chars), 1);
  return <div className="run-table"><DataTable dense aria-label="Context sections">
    <thead><tr><th scope="col">Context section</th><th scope="col" className="num">Characters</th>
      <th scope="col" className="run-size-head"><span className="sr-only">Share</span></th><th scope="col">In the prompt</th></tr></thead>
    <tbody>{parts.map((part, index) => <tr key={index}>
      <td>{part.title}{part.required && <small>Required</small>}</td>
      <td className="num mono">{number(part.chars)}</td>
      <td className="run-size" style={{ "--share": `${(part.chars / largest) * 100}%` } as CSSProperties}><span aria-hidden="true" /></td>
      <td>{part.kept ? <Badge tone="success">included</Badge> : <Badge tone="warning">left out</Badge>}</td>
    </tr>)}</tbody>
  </DataTable></div>;
}

function Hits({ hits }: { hits: { ref: string; label: string; score: number; lexical: number; vector: number }[] }) {
  if (!hits.length) return <p className="small muted">The search found nothing.</p>;
  return <div className="run-table"><DataTable dense aria-label="Search results">
    <thead><tr><th scope="col">Result</th><th scope="col" className="num">Score</th><th scope="col" className="num">Words</th>
      <th scope="col" className="num">Meaning</th></tr></thead>
    <tbody>{hits.map(hit => <tr key={hit.ref}>
      <td>{hit.label} <span className="mono tiny muted">{hit.ref}</span></td>
      <td className="num mono">{score(hit.score)}</td><td className="num mono">{score(hit.lexical)}</td><td className="num mono">{score(hit.vector)}</td>
    </tr>)}</tbody>
  </DataTable></div>;
}

function Planner({ planner }: { planner: any }) {
  const llm = planner.llm;
  return <div className="stack">
    <Facts items={[["Planner asked for", planner.requested && words(planner.requested)], ["Planner that answered", words(planner.used)],
      ["Datasets described in full", llm?.datasets?.join(", ")]]} />
    {llm && <>
      <Body title="System prompt" value={llm.system} />
      <Body title="Catalog context and question" value={llm.context} />
      {llm.attempts?.map((attempt: any, index: number) => <Body key={index} title={`Attempt ${index + 1} output`} value={attempt.output}
        note={attempt.error ? "rejected" : "accepted"} tone={attempt.error ? "danger" : "success"} />)}
    </>}
  </div>;
}
