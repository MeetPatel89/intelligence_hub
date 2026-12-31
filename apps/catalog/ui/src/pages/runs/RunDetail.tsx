import { useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, api, download, qs } from "../../api";
import { RefLink, ResultTable, RichText } from "../../components";
import { useApp } from "../../state";
import { SqlBlock } from "../../studio/shared";
import { Alert, Badge, Button, Card, CopyButton, DataTable, Disclosure, EmptyState, Link, LoadState, Page, PageHeader, Pager, TabNav } from "../../ui";
import { ArrowLeft, ChevronRight, Clock, Coins, Cpu, Download, Layers, RefreshCw, Wrench } from "../../ui/icons";
import { duration, money, number, signed } from "../../usage";
import { Body, Facts, RunContent, Transcript } from "./parts";
import { AGENTS, RunStatus, bodyText, isStub, missingNote, reveal, runCost, runTime, runTitle, when, words,
  type RunCall, type RunDoc, type RunMeta } from "./shared";
import { Sections, Timeline } from "./Timeline";
import { RunProposalLink } from "./RunProposal";

const TABS = ["overview", "timeline", "prompt", "usage", "raw"];
const label = (tab: string) => tab.replace(/^./, c => c.toUpperCase());

/** One recorded run: what it was given, every step it took, what the model saw and what it cost. */
export function RunDetail({ id }: { id: string }) {
  const { route, user } = useApp();
  const [state, setState] = useState<{ run?: RunDoc; error?: Error; loading: boolean }>({ loading: true });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setState(current => ({ ...current, error: undefined, loading: true }));
    api.get(`/api/runs/${encodeURIComponent(id)}`)
      .then(run => live && setState({ run, loading: false }), error => live && setState({ error, loading: false }));
    return () => { live = false; };
  }, [id, attempt, user.name, user.role]);
  const { run, error, loading } = state;
  const back = <Link path="runs">Agent runs</Link>;
  if (error || !run || run.id !== id) {
    const missing = error instanceof ApiError && error.status === 404;
    return <Page><PageHeader title="Agent run" back={back} />
      {missing ? <EmptyState>No run has the ID <span className="mono">{id}</span>. Runs are cleared when the catalog is reset.</EmptyState>
        : <LoadState label="Loading the run…" error={error?.message} retry={() => setAttempt(n => n + 1)} />}</Page>;
  }
  const tab = TABS.includes(route.query.get("tab") || "") ? route.query.get("tab")! : "overview";
  const meta = run.meta;
  const turn = run.session.findIndex(other => other.id === run.id);
  const window = meta?.facts.window;
  const studio = run.agent === "studio";
  return <RunContent.Provider value={{ content: run.content, state: run.content_state, highlightJson: tab === "timeline",
    assistantChangeSet: run.agent === "assistant" ? run.change_set_id : null }}>
    <Page width="wide" className="run-detail">
      <header className="run-heading">
        <div className="run-heading-actions">
          <div className="page-back"><ArrowLeft aria-hidden="true" />{back}<ChevronRight aria-hidden="true" />
            <span className="mono run-id" title={run.id}>{run.id}</span><CopyButton text={run.id} label="Copy run ID" />
          </div>
          <div className="cluster run-controls">
            <Button size="small" variant="text" onClick={() => setAttempt(n => n + 1)} disabled={loading}><RefreshCw aria-hidden="true" />Refresh</Button>
            <Button size="small" onClick={() => download(`/api/runs/${encodeURIComponent(run.id)}`, `${run.id}.json`)}><Download aria-hidden="true" />Download JSON</Button>
          </div>
        </div>
        <div className="run-meta">
          <div className="cluster">
            <h1 className={run.title ? undefined : "muted"}>{runTitle(run)}</h1>
            <RunStatus status={run.status} />
          </div>
          <div className="cluster run-byline">
            <span>{AGENTS[run.agent] || run.agent}</span>
            <time dateTime={run.started_at}>{when(run.started_at)}</time>
            {run.author && <span>{run.author}{run.role && ` (${words(run.role)})`}</span>}
            {run.domain && <span>{run.domain}</span>}
            {run.change_set_id && <Link path={`changesets/${run.change_set_id}`}>{run.change_set_id}</Link>}
            {run.model && <span className="mono">{run.model}</span>}
          </div>
        </div>
        <div className="run-totals" role="group" aria-label="Run totals">
          <span><Clock aria-hidden="true" /><span className="sr-only">Time </span><b>{runTime(run)}</b></span>
          <span><Cpu aria-hidden="true" /><b>{number(run.model_calls)}</b> {run.model_calls === 1 ? "model call" : "model calls"}</span>
          <span><Wrench aria-hidden="true" /><b>{number(run.tool_calls)}</b> {run.tool_calls === 1 ? "tool call" : "tool calls"}
            {run.tool_errors > 0 && <b className="err-text"> · {run.tool_errors} failed</b>}</span>
          <span><Layers aria-hidden="true" /><b>{number(run.execution_tokens)}</b> tokens
            {run.input_tokens != null && <span className="tiny">({number(run.input_tokens)} in, {number(run.output_tokens)} out)</span>}</span>
          <span><Coins aria-hidden="true" /><span className="sr-only">Cost </span><b>{runCost(run)}</b></span>
          {window?.peak != null && window.limit > 0 && <span>
            <b>{Math.round(window.peak / window.limit * 100)}%</b> context peak <span className="tiny">({number(window.peak)} of {number(window.limit)})</span>
          </span>}
        </div>
      </header>
      {studio && run.session_id && turn >= 0 && <nav className="cluster small run-turns" aria-label="Knowledge Studio session">
        <span>Run {turn + 1} of {run.session.length} in this Knowledge Studio session</span>
        {turn > 0 && <Link path={`runs/${run.session[turn - 1].id}`}>Previous run</Link>}
        {turn < run.session.length - 1 && <Link path={`runs/${run.session[turn + 1].id}`}>Next run</Link>}
        {run.session.length > 1 && <Link path={`runs${qs({ session: run.session_id })}`}>All runs</Link>}
        <Link path={`studio/${run.session_id}`}>Open the session</Link>
      </nav>}
      {!studio && run.session.length > 1 && turn >= 0 && <nav className="cluster small run-turns" aria-label="Conversation">
        <span>Turn {turn + 1} of {run.session.length} in this conversation</span>
        {turn > 0 && <Link path={`runs/${run.session[turn - 1].id}`}>Previous turn</Link>}
        {turn < run.session.length - 1 && <Link path={`runs/${run.session[turn + 1].id}`}>Next turn</Link>}
        <Link path={`runs${qs({ session: run.session_id })}`}>All turns</Link>
      </nav>}
      {run.content_state !== "captured" && <Alert className="run-retention" tone="neutral">{run.content_state === "off"
        ? "Content capture was off for this run. Its steps, timings, tokens and tool names are kept, without prompts or results."
        : "The prompts and results of this run were removed after the retention period. Its steps, timings and tokens are kept."}</Alert>}
      {!meta ? <Alert>{run.status === "running" ? "This run is still going. Its steps appear when it ends."
        : "The server stopped while this run was going, so its steps were not recorded."}</Alert> : <>
        <TabNav aria-label="Run sections">{TABS.map(name => <Link key={name} className="tab" path={`runs/${run.id}${qs({ tab: name })}`}
          aria-current={tab === name ? "page" : undefined}>{label(name)}
          {name === "timeline" && <span className="tab-count" title="Recorded steps">{meta.steps.length}<span className="sr-only"> recorded steps</span></span>}</Link>)}</TabNav>
        {tab === "overview" && <Overview run={run} meta={meta} />}
        {tab === "timeline" && <Timeline meta={meta} total={run.duration_ms || 0} runId={run.id} />}
        {tab === "prompt" && <Prompt run={run} meta={meta} />}
        {tab === "usage" && <Usage meta={meta} />}
        {tab === "raw" && <Raw run={run} />}
      </>}
    </Page>
  </RunContent.Provider>;
}

function Text({ value }: { value: any }) {
  const { content, state } = useContext(RunContent);
  if (value == null || value === "") return null;
  return <>{isStub(value) ? bodyText(content, value) ?? <span className="muted">{missingNote(value, state)}</span> : String(value)}</>;
}
const TASKS: Record<string, string> = { interpret: "Interpret a query", validate: "Validate the draft" };

/** What the model proposed about a query and Knowledge Studio kept. */
function Observations({ stub }: { stub: any }) {
  const { content, state } = useContext(RunContent);
  const kept: any[] | null = isStub(stub) && "$json" in stub && content && stub.$json in content ? content[stub.$json] : null;
  if (!kept) return isStub(stub) ? <div><b className="small">Observations</b><p className="run-missing small">{missingNote(stub, state)}</p></div> : null;
  if (!kept.length) return <p className="muted small">No observation was kept.</p>;
  return <div className="stack"><b className="small">Observations</b>
    {kept.map((observation, index) => <div key={index} className="run-observation">
      <div className="cluster"><b>{observation.label}</b><Badge>{words(observation.candidate || "")}</Badge>
        {observation.target && <span className="mono small">{observation.target}</span>}</div>
      <p className="run-prose">{observation.meaning}</p>
      {observation.uncertainty && <p className="small muted">{observation.uncertainty}</p>}
    </div>)}</div>;
}

const PAGE = 50;
const cell = (value: unknown) => value === null || value === undefined ? "" : String(value).replace(/[\t\n]/g, " ");

/** The rows the person was shown, as the run kept them. Runs recorded before rows were kept have none. */
function Result({ output }: { output: any }) {
  const { content, state } = useContext(RunContent);
  const [page, setOffset] = useState(0);
  if (output.rows_kept == null) return null;
  const stub = isStub(output.rows) && "$json" in output.rows ? output.rows : null;
  const rows: any[][] | null = stub && content && stub.$json in content ? content[stub.$json] : null;
  const kept: number = output.rows_kept, total: number = output.row_count ?? kept;
  // The page is kept while moving between the runs of a conversation; a shorter result starts at its first row.
  const offset = rows && page < rows.length ? page : 0;
  const columns: string[] = output.columns || [];
  const count = `${number(total)} row${total === 1 ? "" : "s"}`;
  return <Card className="run-wide">
    <div className="row between">
      <h2>Result</h2>
      {rows && rows.length > 0 && <CopyButton label="Copy result"
        text={[columns.map(cell), ...rows.map(row => row.map(cell))].map(row => row.join("\t")).join("\n")} />}
    </div>
    <p className="small muted">
      {kept < total ? `The first ${number(kept)} of ${count} were kept with this run.` : `${count}.`}
      {output.truncated && " The answer itself was cut at the row limit."}
    </p>
    {rows ? rows.length > 0 && <>
      <ResultTable columns={columns} rows={rows.slice(offset, offset + PAGE)} max={PAGE} label="Result" />
      <Pager offset={offset} total={rows.length} set={setOffset} size={PAGE} />
    </> : stub ? <p className="run-missing small">{missingNote(stub, state)}</p>
      : total > 0 && <p className="run-missing small">Rows were not kept for this run.</p>}
  </Card>;
}

const has = (value: any) => value != null && value !== "" && !(isStub(value) && "$json" in value && value.bytes <= 2);

function Overview({ run, meta }: { run: RunDoc; meta: RunMeta }) {
  const { content } = useContext(RunContent);
  const { input, output, facts, environment } = meta;
  const selection = input.selection && [input.selection.kind, reveal(content, input.selection.id)].filter(Boolean).join(":")
    + (input.selection.sub ? `/${reveal(content, input.selection.sub)}` : "");
  const reply = isStub(output.reply) ? bodyText(content, output.reply) : null;
  const sql = isStub(output.sql) ? bodyText(content, output.sql) : null;
  const asked = isStub(input.sql) ? bodyText(content, input.sql) : null;
  const failed = meta.steps.find(step => step.status === "error" && step.live);
  const feedback = run.feedback;
  return <div className="run-overview">
    {meta.error && <Alert tone="danger" className="run-wide"><b>{meta.error.type}</b>{meta.error.reason && ` (${words(meta.error.reason)})`}: <Text value={meta.error.message} />
      {failed && <> <Link path={`runs/${run.id}${qs({ tab: "timeline", step: failed.id })}`}>Open the step that failed</Link></>}</Alert>}
    <div className="run-input-group stack">
      <Card>
        <h2>Input</h2>
        <Body title={run.agent === "assistant" ? "Message" : input.task === "validate" ? "Task" : "Question"} value={input.text} code={false} />
        {input.also_asked?.length > 0 && <div><b className="small">Also asked as</b>
          <ul className="small run-notes">{input.also_asked.map((text: any, index: number) => <li key={index}><Text value={text} /></li>)}</ul></div>}
        <Facts items={[
          ["Studio task", input.task && (TASKS[input.task] || words(input.task))],
          ["Dialect", input.sql && input.dialect],
          ["Mode", input.mode && (facts.mode && facts.mode !== input.mode ? `${words(input.mode)}, run as ${words(facts.mode)}` : words(input.mode))],
          ["Selection", selection && <span className="mono">{selection}</span>],
          ["About", input.ref && <RefLink targetRef={input.ref}>{input.label || input.ref}</RefLink>],
          ["Repository", input.files && <>{input.files.name} at <span className="mono">{input.files.id.slice(0, 10)}</span></>],
          ["Files given", input.files && <span className="mono">{input.files.names.join(", ")}</span>],
          ["Earlier messages", input.history?.length > 1 && number(input.history.length - 1)],
          ["Conversation turn", has(input.turn) && <span className="mono">{input.turn}</span>],
          ["Earlier turns shown", facts.conversation && (facts.conversation.sent
            ? `${number(facts.conversation.sent)}${facts.conversation.shortened ? `, ${number(facts.conversation.shortened)} shortened` : ""}${facts.conversation.omitted ? `, ${number(facts.conversation.omitted)} left out` : ""}${facts.conversation.used ? " · the plan depends on them" : ""}`
            : "None")],
          ["Planner asked for", input.planner && words(input.planner)],
          ["Catalog", input.target && (input.target === "draft" ? `Draft in ${run.change_set_id}` : "Published")],
          ["Route", input.route && input.route !== "auto" && "Skipped verified queries"],
          ["Verified query chosen", input.verified_query],
          ["Grouping", has(input.dimension) && <Text value={input.dimension} />],
        ]} />
        {input.sql && (asked != null ? <div><b className="small">SQL</b><SqlBlock sql={asked} /></div> : <Body title="SQL" value={input.sql} />)}
        {has(input.query) && <Body title="Structured query" value={input.query} />}
        {has(input.parameters) && <Body title="Parameters" value={input.parameters} />}
        {has(input.overrides) && <Body title="Adjustments for this conversation" value={input.overrides} />}
        {input.workbench && <Body title="Workbench" value={JSON.stringify(reveal(content, input.workbench), null, 2)} />}
      </Card>
      <Card className="run-environment">
        <h2>Environment</h2>
        <Facts items={[
          ["Catalog software", environment.version && `v${environment.version}`],
          ["Request", environment.transport === "stream" ? "Streamed with live progress"
            : environment.transport === "background" ? "Background task" : "Plain request"],
          ["Person left before the end", environment.abandoned],
          ["Stop reason", meta.usage.stop_reason && words(meta.usage.stop_reason)],
          ["Assistant prompt", facts.prompt_digest && <span className="mono">{facts.prompt_digest}</span>],
          ["Used a model", facts.llm === false ? "No, answered offline" : undefined],
          ["Context window", environment.context_window && `${number(environment.context_window)} tokens`],
        ]} />
      </Card>
    </div>
    <Card>
      <h2>Output</h2>
      {output.reply && (reply != null ? <div className="run-reply"><RichText text={reply} /></div> : <Body value={output.reply} />)}
      {output.error && <Alert><Text value={output.error} /></Alert>}
      <Facts items={[
        ["Interpretation", output.status && words(output.status)],
        ["Observations kept", output.status && facts.kept != null && number(facts.kept)],
        ["Observations discarded", facts.discarded > 0 && number(facts.discarded)],
        ["Attempt", facts.attempt > 1 && number(facts.attempt)],
        ["Validation", output.passed != null && (output.passed ? "Passed" : "Needs repair")],
        ["Regression tests failed", output.regression_failures > 0 && number(output.regression_failures)],
        ["Search", output.passed != null && output.mode && output.mode !== "not_run" && words(output.mode)],
        ["Declined", output.unanswerable && "Nothing in the catalog answers the question"],
        ["Planner that answered", output.planner && words(output.planner)],
        ["Answered from", output.routing?.chosen && <span className="mono">{output.routing.chosen}</span>],
        ["Why", has(output.routing?.reason) && <Text value={output.routing.reason} />],
        ["Rows", output.row_count != null && `${number(output.row_count)}${output.truncated ? " (cut at the row limit)" : ""}`],
        ["Columns", output.columns?.length > 0 && output.columns.join(", ")],
        ["Grain", has(output.grain) && <Text value={output.grain} />],
        ["Catalog version", output.model_version != null && `v${output.model_version}`],
        ["Suggested instead", output.suggestions?.length > 0 && output.suggestions.join(", ")],
        ["Inputs asked for", output.inputs?.length > 0 && output.inputs.join(", ")],
      ]} />
      {output.statements?.length > 0 && <div><b className="small">Statements</b>
        <ol className="steps">{output.statements.map((one: any, index: number) => <li key={index}><Text value={one.text} />{" "}
          <span className="mono tiny muted">{one.names.join(", ")}</span>{!one.verified && <> <Badge tone="warning">Not verified</Badge></>}</li>)}</ol></div>}
      {output.open_points?.length > 0 && <div><b className="small">Open points</b>
        <ul className="small run-notes">{output.open_points.map((point: any, index: number) => <li key={index}><Text value={point.text} />{" "}
          <span className="mono tiny muted">{point.ref}</span></li>)}</ul></div>}
      {output.steps?.length > 0 && <div><b className="small">Interpretation</b>
        <ol className="steps">{output.steps.map((step: any, index: number) => <li key={index}><Text value={step.text} /></li>)}</ol></div>}
      {output.notes?.length > 0 && <ul className="small muted run-notes">{output.notes.map((note: any, index: number) => <li key={index}><Text value={note} /></li>)}</ul>}
      {output.sql && (sql != null ? <div><b className="small">SQL</b><SqlBlock sql={sql} /></div> : <Body title="SQL" value={output.sql} />)}
      {has(output.diagnostic) && <Alert><Text value={output.diagnostic} /></Alert>}
      {output.observations && <Observations stub={output.observations} />}
      {output.queries?.length > 0 && <DataTable dense aria-label="Verified queries checked">
        <thead><tr><th>Verified query</th><th>Checked as</th><th>Outcome</th><th>Limitation</th></tr></thead>
        <tbody>{output.queries.map((query: any) => <tr key={query.name}>
          <td className="mono">{query.name}</td><td>{words(query.mode || "")}</td>
          <td><Badge tone={query.outcome === "passed" ? "success" : "danger"}>{words(query.outcome)}</Badge></td>
          <td><Text value={query.limitation} /></td></tr>)}</tbody>
      </DataTable>}
      {!output.reply && !output.error && !output.sql && !output.planner && !output.status && output.passed == null && !output.statements?.length
        && <p className="muted small">The run ended without an output.</p>}
    </Card>
    <Result output={output} />
    {(feedback.corrections.length > 0 || feedback.proposals.length > 0 || feedback.questions.length > 0) && <Card className="run-wide">
      <h2>What came of it</h2>
      {feedback.corrections.map(report => <div key={report.id} className="run-outcome">
        <span><Link path="issues">{report.id}</Link> Problem reported by {report.reported_by}: {report.observed || words(report.category)}</span>
        <Badge kind={report.status === "resolved" ? "ok" : "warn"}>{words(report.status)}</Badge></div>)}
      {feedback.proposals.map(proposal => <div key={proposal.id} className="run-outcome">
        <span><RunProposalLink cs={proposal.change_set_id} id={proposal.id} /> {proposal.summary}</span>
        <Badge kind={proposal.status}>{words(proposal.status)}</Badge></div>)}
      {feedback.questions.map(question => <div key={question.id} className="run-outcome">
        <span><b>{question.id}</b> Asked the {words(question.ask_role || "owner")}: {question.text}</span>
        <Badge kind={question.status}>{words(question.status)}</Badge></div>)}
    </Card>}
  </div>;
}

/** What the model was given: system prompt, context, conversation and tools, for one call of the run. */
function Prompt({ run, meta }: { run: RunDoc; meta: RunMeta }) {
  const { route, go } = useApp();
  const { content, state } = useContext(RunContent);
  const chats = meta.calls.filter(call => call.operation === "chat" && call.messages);
  if (!chats.length) return <EmptyState>No model was called in this run, so there is no prompt. {run.agent === "answering"
    ? "The rule-based planner or a verified query answered from the catalog."
    : run.agent === "studio" ? "Knowledge Studio checked the draft against the source." : "The assistant answered offline."}</EmptyState>;
  const index = Math.min(Math.max(Number(route.query.get("call")) || 1, 1), chats.length) - 1;
  const call = chats[index];
  const system = call.messages!.filter(message => message.role === "system");
  const rest = call.messages!.filter(message => message.role !== "system");
  const changed = new Set(chats.map(other => JSON.stringify(other.messages!.filter(m => m.role === "system")))).size > 1;
  const parts = meta.steps.find(step => step.kind === "context" && step.data.parts)?.data.parts;
  const specs: any[] | null = call.tools && content ? content[(call.tools.specs as any).$json] : null;
  return <div className="stack run-prompt">
    {chats.length > 1 && <label className="run-call-pick small">Model call
      <select value={index + 1} onChange={event => go(`runs/${run.id}${qs({ tab: "prompt", call: event.target.value })}`)}>
        {chats.map((_, i) => <option key={i} value={i + 1}>{i + 1} of {chats.length}</option>)}</select>
      {changed && <span className="muted">The system prompt changed during this run.</span>}</label>}
    <section className="stack"><h2>System prompt</h2>
      {system.length ? system.map((message, i) => <Body key={i} value={message.text} />) : <p className="muted small">This call had no system message.</p>}</section>
    {parts && <section className="stack"><h2>Context sections</h2>
      <p className="small muted">Every part of the context considered for the first call, largest shown against the others.</p>
      <Sections parts={parts} call={index + 1} /></section>}
    <section className="stack"><h2>Conversation as sent <span className="tab-count">{rest.length}</span></h2>
      <Transcript label="Conversation as sent" messages={rest} /></section>
    <section className="stack run-tools"><h2>Tools offered <span className="tab-count">{call.tools?.names.length || 0}</span></h2>
      {!call.tools ? <p className="muted small">No tools were offered on this call{call.json_output ? ": it asked for JSON output" : ""}.</p>
        : specs ? specs.map(spec => <Disclosure key={spec.name} title={<span className="run-tool"><span className="mono">{spec.name}</span>
          <span className="muted">{String(spec.description || "").split("\n")[0]}</span></span>}>
          <Body title="Description" value={spec.description} code={false} />
          <Body title="Parameters" value={JSON.stringify(spec.parameters ?? spec.input_schema ?? spec, null, 2)} />
        </Disclosure>)
        : <><p className="mono small">{call.tools.names.join(", ")}</p><p className="run-missing small">{missingNote(call.tools.specs, state)}</p></>}
    </section>
  </div>;
}

function Usage({ meta }: { meta: RunMeta }) {
  const window = meta.facts.window;
  const { limits, prices } = meta.environment;
  const stepName = (call: RunCall) => meta.steps.find(step => step.id === call.span)?.name || "—";
  const cell = (value: ReactNode) => <td className="num mono">{value}</td>;
  return <div className="run-usage">
    <section className="stack run-usage-calls"><h2>Model and embedding calls</h2>
      {meta.calls.length === 0 ? <p className="muted small">This run made no model or embedding calls.</p>
        : <div className="run-table"><DataTable className="usage-calls" dense aria-label="Model and embedding calls">
          <colgroup span={2} /><colgroup span={2} /><colgroup span={4} /><colgroup span={2} /><colgroup span={3} />
          <thead>
            <tr>
              <th scope="col" rowSpan={2}>Call and step</th><th scope="col" rowSpan={2}>Model</th>
              <th scope="colgroup" colSpan={2}>Input estimate</th><th scope="colgroup" colSpan={4}>Reported tokens</th>
              <th scope="colgroup" colSpan={2}>Execution</th><th scope="colgroup" colSpan={3}>Transport</th>
            </tr>
            <tr>{["Estimated", "Estimate error", "Input", "Cached", "Output", "Reasoning", "Total tokens", "Cost", "Attempts", "Sent", "Received"]
              .map(name => <th key={name} scope="col" className="num">{name}</th>)}</tr>
          </thead>
          <tbody>{meta.calls.map((call, index) => { const u = call.usage; const reported = u.usage_source === "reported"; return <tr key={index}>
            <th scope="row"><span className="usage-step"><span className="muted">{index + 1}</span>
              <span>{stepName(call)}<span className="muted tiny">{call.operation === "chat" ? "Chat" : words(call.operation)}</span>
                {u.error && <span className="err-text tiny">{u.error}</span>}</span></span></th>
            <td className="mono">{u.model}</td>
            {cell(number(u.estimated_input))}{cell(signed(u.input_error))}
            {cell(reported ? number(u.input_tokens) : "—")}{cell(reported ? number(u.cached_input_tokens) : "—")}
            {cell(reported ? number(u.output_tokens) : "—")}{cell(reported ? number(u.reasoning_tokens) : "—")}
            {cell(<b>{number(u.execution_tokens)}</b>)}{cell(u.cost_micro_usd == null ? "Unpriced" : money(u.cost_micro_usd) + (u.cost_estimated ? "*" : ""))}
            {cell(number(u.attempts))}{cell(`${number(u.request_bytes)} B`)}{cell(`${number(u.response_bytes)} B`)}
          </tr>; })}</tbody>
        </DataTable></div>}
      <p className="small muted">Estimated is what the catalog counted before sending. Estimate error is that count minus what the provider reported.
        {meta.calls.some(call => call.usage.cost_estimated) && " A cost marked * is estimated."}</p>
    </section>
    {window && <Card className="stack"><h2>Context window</h2>
      <Facts items={[
        ["Input capacity", `${number(window.limit)} tokens`], ["Reduces context above", window.soft_limit && `${number(window.soft_limit)} tokens`],
        ["Peak estimate", window.peak != null && `${number(window.peak)} tokens (${Math.round((window.peak_utilization || 0) * 100)}%)`],
        ["Largest reported input", window.peak_reported_input != null && `${number(window.peak_reported_input)} tokens`],
        ["Required context", window.required != null && `${number(window.required)} tokens`],
        ["Reserved for output", window.output_reserve && `${number(window.output_reserve)} tokens`],
        ["Estimator", window.estimator], ["Restarts", window.continuation_restarts > 0 && number(window.continuation_restarts)],
        ["Retries after the provider refused the length", window.context_retries > 0 && number(window.context_retries)],
        ["Older conversation", window.history_summarized && "Sent as excerpts"],
        ["Earlier turns", window.history && (window.history.turns + window.history.excerpts + window.history.omitted > 0) &&
          [`${number(window.history.turns)} shown`, window.history.shortened > 0 && `${number(window.history.shortened)} of them shortened`,
            window.history.excerpts > 0 && `${number(window.history.excerpts)} as excerpts`,
            window.history.omitted > 0 && `${number(window.history.omitted)} left out`].filter(Boolean).join(", ")],
        ["Left out", window.omitted?.length > 0 && window.omitted.join(" · ")],
      ]} />
      {window.compactions?.length > 0 && <div className="run-table"><DataTable dense aria-label="Context reductions">
        <thead><tr><th scope="col">Reduced</th><th scope="col">Because</th><th scope="col" className="num">Before</th><th scope="col" className="num">After</th></tr></thead>
        <tbody>{window.compactions.map((event: any, index: number) => <tr key={index}><td>{words(event.tier)}</td><td>{words(event.reason)}</td>
          {cell(number(event.before))}{cell(number(event.after))}</tr>)}</tbody></DataTable></div>}
    </Card>}
    {limits && <Card className="stack"><h2>Limits in force</h2>
      <Facts items={Object.entries(limits).map(([key, value]): [string, ReactNode] =>
        [words(key).replace(/^./, c => c.toUpperCase()), value == null ? "No limit" : typeof value === "number" ? number(value) : String(value)])} />
      <h2>Prices</h2>
      {prices ? <Facts items={Object.entries(prices).map(([key, value]): [string, ReactNode] =>
        [words(key).replace(/^./, c => c.toUpperCase()), `$${value} per million tokens`])} />
        : <p className="muted small">No prices were configured for this model, so the run is unpriced.</p>}
    </Card>}
  </div>;
}

function Raw({ run }: { run: RunDoc }) {
  const { content: _content, ...stored } = run;
  return <div className="stack run-raw">
    <p className="small muted">The run as stored. Each body is a reference into the run's content, which Download JSON includes{run.content ? "" : " when it is kept"}.</p>
    <Body title="Stored run" value={JSON.stringify(stored, null, 2)} />
  </div>;
}
