import { useContext, type CSSProperties, type ReactNode } from "react";
import { qs } from "../../api";
import { useApp } from "../../state";
import { SqlBlock } from "../../studio/shared";
import { RetrievalTab } from "../../trace";
import { Alert, Badge, DataTable, Disclosure, EmptyState } from "../../ui";
import { ChevronRight, Clock, Coins, Layers } from "../../ui/icons";
import { outcomeText, StepIcon, TraceTree } from "../../TraceTree";
import { duration, money, number } from "../../usage";
import { ancestors, branches, StepStatus } from "../../waterfall";
import { Body, Facts, MessageBody, RunContent, Transcript } from "./parts";
import { RunProposalLink } from "./RunProposal";
import { bodyText, isStub, missingNote, reveal, words, type Message, type RunCall, type RunMeta, type RunStep, type Stub } from "./shared";

const KINDS: Record<string, string> = { model: "Model call", tool: "Tool", retrieval: "Search", context: "Context", sql: "SQL", step: "Step" };
const score = (value: number) => value ? value.toFixed(3) : "—";
const tokensOf = (calls: RunCall[]) => calls.reduce((sum, call) => sum + (call.usage.execution_tokens || 0), 0);

/** Switching the presentation leaves the step addressed by the run URL selected. */
export function Timeline({ meta, total, runId }: { meta: RunMeta; total: number; runId: string }) {
  const { route, go } = useApp();
  const bySpan = new Map<number, RunCall[]>();
  for (const call of meta.calls) if (call.span != null) bySpan.set(call.span, [...(bySpan.get(call.span) || []), call]);
  const steps = branches(meta.steps);
  if (!steps.length) return <EmptyState>This run recorded no steps.</EmptyState>;
  const wanted = Number(route.query.get("step") ?? NaN);
  const selected = steps.find(({ item }) => item.id === wanted) || steps.find(({ item }) => item.status === "error") || steps[0];
  const span = Math.max(total, ...meta.steps.map(step => step.start_ms + (step.duration_ms || 0)), 1);
  const path = (id: number) => `runs/${runId}${qs({ tab: "timeline", step: id })}`;
  return <div className="run-timeline">
    <TraceTree steps={steps} total={span} label="Steps" selected={selected}
      link={step => ({ path: path(step.id), onClick: event => { event.preventDefault(); go(path(step.id)); } })}
      detail={step => <Shown stub={step.shown} />}
      tokens={step => {
        const calls = bySpan.get(step.id);
        return calls && <span className="tiny">{number(tokensOf(calls))} tok</span>;
      }} />
    <StepDetail key={selected.item.id} step={selected.item} parents={ancestors(selected).map(branch => branch.item)}
      calls={bySpan.get(selected.item.id) || []} meta={meta} />
  </div>;
}

function Shown({ stub }: { stub?: Stub }) {
  const { content } = useContext(RunContent);
  const text = stub && bodyText(content, stub);
  return text ? <span className="muted">{text}</span> : null;
}

function StepSection({ title, note, output, children }: {
  title: string; note?: string; output?: boolean; children: ReactNode;
}) {
  return <Disclosure className={`step-section${output ? " output" : ""}`} open
    title={<span>{title}{note && <span className="step-section-note"> {note}</span>}</span>}>
    {children}
  </Disclosure>;
}

function CallSummary({ call }: { call: RunCall }) {
  const u = call.usage;
  return <div className="call-summary">
    <span className="mono">{u.model}</span>
    <span><Layers aria-hidden="true" />{number(u.execution_tokens)} tokens</span>
    <span><Coins aria-hidden="true" />{money(u.cost_micro_usd)}{u.cost_estimated && u.cost_micro_usd != null ? " (estimated)" : ""}</span>
  </div>;
}

function StepDetail({ step, parents, calls, meta }: { step: RunStep; parents: RunStep[]; calls: RunCall[]; meta: RunMeta }) {
  const { content, state } = useContext(RunContent);
  const { data, detail } = step;
  const kind = KINDS[step.kind] || words(step.kind);
  const chats = meta.calls.filter(call => call.operation === "chat");
  const outcome = outcomeText(step);
  const facts: [string, ReactNode][] = Object.entries(detail)
    .filter(([key]) => key !== "error" && !(outcome && key === "outcome"))
    .map(([key, value]) => [words(key).replace(/^./, c => c.toUpperCase()),
      isStub(value) ? bodyText(content, value) ?? missingNote(value, state) : String(value)]);
  if (data.call_id) facts.push(["Call ID", <span className="mono">{data.call_id}</span>]);
  const rest = Object.entries(data).filter(([key]) => !HANDLED.has(key));
  const metadata = <>
    <Facts items={facts} />
    {calls.map((call, i) => <div key={i}>
      {calls.length > 1 && <h3>Call {i + 1}</h3>}
      <CallMetadata call={call} />
    </div>)}
    {rest.map(([key, value]) => <Body key={key} title={words(key)} value={JSON.stringify(reveal(content, value), null, 2)} />)}
  </>;
  const hasPayload = calls.length || data.arguments || data.result || data.query || data.statements || data.planner
    || data.parts || data.hits || data.retrieval || data.history?.length || data.output;
  return <section className="run-step-detail" tabIndex={0} aria-label="Selected step">
    <header className="run-step-head">
      {parents.length > 0 && <div className="step-path">
        <span>Nested under </span>
        {parents.map((p, i) => <span key={p.id}>{i > 0 && <ChevronRight aria-hidden="true" />}{p.name}</span>)}
      </div>}
      <div className="step-heading">
        <StepIcon step={step} />
        <h2>{step.name} <Shown stub={step.shown} /></h2>
        <StepStatus status={step.status} />
      </div>
      <div className="run-step-timing">
        {kind !== step.name && kind !== "Step" && <span>{kind}</span>}
        <span><Clock aria-hidden="true" />Duration <b>{duration(step.duration_ms)}</b></span>
        <span>Started at <b>{duration(step.start_ms)}</b></span>
        {typeof detail.tool === "string" && <span className="mono">{detail.tool}</span>}
        {calls.length === 1 && <CallSummary call={calls[0]} />}
      </div>
      {!step.live && <div className="small muted">Not shown to the person while it ran</div>}
    </header>
    <Body title="Error" value={data.error} tone="danger" />
    {detail.error && detail.error !== data.error && <Body title="Error" value={detail.error} tone="danger" />}
    {data.fallback && <Alert>Fell back · <Inline value={data.fallback} /></Alert>}
    {data.truncated && <Alert>The result was longer than a tool result may be, so the model saw a shortened copy. The whole result is below.</Alert>}
    {data.warnings?.map((warning: any, index: number) => <Alert key={index}><Inline value={warning} /></Alert>)}
    {outcome && <div className="step-outcome"><b>Outcome</b><p>{outcome}</p></div>}
    {calls.map((call, index) => <CallView key={index} call={call} multiple={calls.length > 1}
      previous={call.operation === "chat" ? chats[chats.indexOf(call) - 1] : undefined} />)}
    {data.arguments && <StepSection title="Input"><Body title="Arguments" value={data.arguments} /></StepSection>}
    {data.result && <StepSection title="Output" output><Body title="Result" value={data.result} /></StepSection>}
    {data.output && <StepSection title="Output" output><Body title="Model output" value={data.output} /></StepSection>}
    {data.query && <StepSection title="Input"><Body title="Search text" value={data.query} code={false} /></StepSection>}
    {!!data.history?.length && <StepSection title="Input" note="Conversation as received">
      <Transcript label="Conversation as received" messages={data.history.map((m: any): Message => ({ role: m.role, text: m.content }))} />
    </StepSection>}
    {data.parts && <StepSection title="Context sections"><Sections parts={data.parts} step={step.id} /></StepSection>}
    {data.hits && <StepSection title="Output" note="Search results" output><Hits hits={data.hits} /></StepSection>}
    {data.retrieval && <StepSection title="Retrieval"><div className="run-table"><RetrievalTab retrieval={reveal(content, data.retrieval)} /></div></StepSection>}
    {data.planner && <Planner planner={data.planner} />}
    {data.statements && <Statements statements={data.statements} />}
    {(facts.length > 0 || rest.length > 0 || calls.length > 0) && (hasPayload
      ? <Disclosure className="step-section metadata" title="Metadata">{metadata}</Disclosure>
      : <div className="step-outcome">{metadata}</div>)}
  </section>;
}
const HANDLED = new Set(["call_id", "fallback", "truncated", "arguments", "result", "output", "error", "query", "warnings",
  "statements", "parts", "history", "hits", "retrieval", "planner"]);

function Inline({ value }: { value: any }) {
  const { content, state } = useContext(RunContent);
  return <>{isStub(value) ? bodyText(content, value) ?? missingNote(value, state) : String(value)}</>;
}

function CallMetadata({ call }: { call: RunCall }) {
  const usage = call.usage;
  const reported = usage.usage_source === "reported";
  return <Facts items={[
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
  ]} />;
}

/** Keep each set of sent messages together with its reply and any tool requests. */
function CallView({ call, previous, multiple }: { call: RunCall; previous?: RunCall; multiple: boolean }) {
  const seen = previous?.messages && new Set([...previous.messages, previous.reply].map(message => JSON.stringify(message)));
  const fresh = seen && new Set((call.messages || []).flatMap((message, index) => seen.has(JSON.stringify(message)) ? [] : [index]));
  return <>
    {multiple && <CallSummary call={call} />}
    {call.error && <Body title={`${call.error.type}${call.error.reason ? ` (${words(call.error.reason)})` : ""}`} value={call.error.message} note="failed" tone="danger" />}
    {call.messages && <StepSection title="Input" note={`Messages sent (${call.messages.length})`}>
      <Transcript label="Messages sent" messages={call.messages} fresh={fresh} />
    </StepSection>}
    {call.reply && <StepSection title="Output" output>
      <MessageBody message={call.reply} heading={<span className="run-role">Reply</span>} />
    </StepSection>}
  </>;
}

function Statements({ statements }: { statements: any[] }) {
  const { content, state } = useContext(RunContent);
  return <StepSection title={`SQL run against the source (${statements.length})`}>
    {statements.map((statement, index) => {
      const sql = isStub(statement.sql) ? bodyText(content, statement.sql) : null;
      return <div key={index} className="run-statement">
        {sql != null ? <SqlBlock sql={sql} /> : <p className="run-missing small">{missingNote(statement.sql, state)}</p>}
        <div className="cluster small muted">
          {statement.error ? <Badge tone="danger">failed</Badge> : <span>{number(statement.rows)} row{statement.rows === 1 ? "" : "s"}{statement.truncated ? " (cut at the row limit)" : ""}</span>}
          <span>{duration(statement.duration_ms)}</span>
        </div>
        {statement.error && <Body title="Error" value={statement.error} tone="danger" />}
        {isStub(statement.params) && statement.params.bytes > 2 && <Body title="Parameters" value={statement.params} />}
      </div>;
    })}</StepSection>;
}

/** Each part of the context considered for the prompt: how large it was and whether it went in. */
export function Sections({ parts, step, call }: {
  parts: { title: string; chars: number; required: boolean; kept: boolean }[]; step?: number; call?: number;
}) {
  const { assistantChangeSet } = useContext(RunContent);
  // The recorded title is the section identifier, including for runs saved before the UI offered links.
  const label = (title: string) => {
    const match = /^Active change set proposal (P-[\w-]+)$/.exec(title);
    return assistantChangeSet && match ? <>Active change set proposal{" "}
      <RunProposalLink cs={assistantChangeSet} id={match[1]} step={step} call={call} /></> : title;
  };
  const largest = Math.max(...parts.map(part => part.chars), 1);
  return <div className="run-table"><DataTable dense aria-label="Context sections">
    <thead><tr><th scope="col">Context section</th><th scope="col" className="num">Characters</th>
      <th scope="col" className="run-size-head"><span className="sr-only">Share</span></th><th scope="col">In the prompt</th></tr></thead>
    <tbody>{parts.map((part, index) => <tr key={index}>
      <td>{label(part.title)}{part.required && <small>Required</small>}</td>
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
  return <>
    <Facts items={[["Planner asked for", planner.requested && words(planner.requested)], ["Planner that answered", words(planner.used)],
      ["Datasets described in full", llm?.datasets?.join(", ")]]} />
    {llm && <>
      <StepSection title="Input">
        <Body title="System prompt" value={llm.system} />
        <Body title="Catalog context and question" value={llm.context} />
      </StepSection>
      {!!llm.attempts?.length && <StepSection title="Output" output>
        {llm.attempts.map((attempt: any, index: number) => <Body key={index} title={`Attempt ${index + 1} output`} value={attempt.output}
          note={attempt.error ? "rejected" : "accepted"} tone={attempt.error ? "danger" : "success"} />)}
      </StepSection>}
    </>}
  </>;
}
