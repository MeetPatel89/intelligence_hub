import { Card, DataTable, Disclosure, EmptyState, LoadState } from "./ui";
import { api, qs } from "./api";
import { useLoad } from "./state";

export const number = (value: number | null | undefined) => value == null ? "—" : value.toLocaleString();
export const money = (micros: number | null | undefined) => micros == null ? "Unpriced" :
  (micros / 1_000_000).toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 6 });
/** Milliseconds as "0.4 ms", "840 ms" or "1.8 s". */
export const duration = (ms: number | null | undefined) => ms == null ? "—" :
  ms < 10 ? `${ms.toLocaleString(undefined, { maximumFractionDigits: 1 })} ms` : ms < 1000 ? `${Math.round(ms)} ms`
    : `${(ms / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 })} s`;
export const signed = (value: number | null) => value == null ? "—" : (value > 0 ? "+" : "") + number(value);

export type Call = {
  id: number; operation: string; model: string; method: string; factor: number; estimated_input: number;
  input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null;
  cached_input_tokens: number | null; cache_write_tokens: number | null; unattributed_tokens: number | null;
  input_error: number | null; execution_tokens: number; usage_source: string; error: string | null;
  cost_micro_usd: number | null; cost_estimated: number; request_bytes: number; response_bytes: number; attempts: number;
  duration_ms?: number;
};
type Budget = {
  version?: number; used?: number; limit?: number; peak?: number; peak_utilization?: number; remaining_capacity?: number;
  estimator?: string; peak_reported_input?: number | null; model_calls?: number; tool_calls?: number; calls?: Call[]; stop_reason?: string;
  execution_tokens?: number; cost_micro_usd?: number | null; estimated_usage?: boolean; continuation_restarts?: number;
  peak_provider_data_bytes?: number; peak_tool_result_bytes?: number;
  provider_usage?: { input_tokens?: number; output_tokens?: number };
  request_bytes?: number; response_bytes?: number; history_summarized?: boolean; omitted?: string[];
  compactions?: { reason: string; tier: string; before: number; after: number }[];
};

export function RunUsage({ budget }: { budget: Budget }) {
  const b = budget;
  return <div className="small">
    {b.version === 2 ? <>
      <div><b>Input capacity</b> {number(b.limit)} tokens</div>
      <div>Peak estimate {number(b.peak)} ({number(Math.round((b.peak_utilization ?? 0) * 100))}%)
        {" · "}Last estimate {number(b.used)}{" · "}Estimated room {number(b.remaining_capacity)}</div>
      {b.peak_reported_input != null && <div>Largest reported input {number(b.peak_reported_input)} tokens</div>}
      <div><b>Turn total</b> {number(b.execution_tokens)} tokens{b.estimated_usage && " (includes estimates)"}
        {" · "}{money(b.cost_micro_usd)}{b.calls?.some(c => c.cost_estimated) && b.cost_micro_usd != null && " (estimated)"}</div>
      <div>{number(b.model_calls)} model calls · {number(b.tool_calls)} tool calls · {b.stop_reason?.replaceAll("_", " ")}</div>
      <div>Sent {number(b.request_bytes)} bytes · Received {number(b.response_bytes)} bytes</div>
      <CallList calls={b.calls || []} />
      {!!b.compactions?.length && <Disclosure title={`Context reductions (${b.compactions.length})`}>
        {b.compactions.map((event, i) => <div key={i}>{event.tier.replaceAll("_", " ")} · {event.reason.replaceAll("_", " ")}
          {" · "}{number(event.before)} → {number(event.after)} estimated tokens</div>)}
      </Disclosure>}
    </> : <>
      <div>Legacy byte estimate {number(b.used)} / {number(b.limit)}</div>
      {b.model_calls != null && <div>{number(b.model_calls)} model requests · Peak {number(b.peak)} · {number(b.continuation_restarts)} refreshes</div>}
      {b.peak_provider_data_bytes != null && <div>Peak continuation {number(b.peak_provider_data_bytes)} bytes · Tool results {number(b.peak_tool_result_bytes)} bytes</div>}
      {b.provider_usage && <div>Reported across requests · {number(b.provider_usage.input_tokens)} input · {number(b.provider_usage.output_tokens)} output</div>}
    </>}
    {b.history_summarized && <div>Older conversation shown as excerpts.</div>}
    {!!b.omitted?.length && <Disclosure title="Omitted context">{b.omitted.join(" · ")}</Disclosure>}
  </div>;
}

/** One disclosure per model or embedding call: estimates against reported usage, cost and errors. */
export function CallList({ calls }: { calls: Call[] }) {
  return <>{calls.map((c, index) => <Disclosure key={c.id ?? index} title={`${c.operation === "chat" ? "Model" : "Embedding"} call ${index + 1} · ${number(c.execution_tokens)} tokens${c.duration_ms != null ? ` · ${duration(c.duration_ms)}` : ""}`}>
    <div>{c.model} · {c.method} · correction factor {c.factor.toFixed(2)}</div>
    <div>Estimated input {number(c.estimated_input)} · Reported input {number(c.usage_source === "reported" ? c.input_tokens : null)}
      {" · "}Estimate error {signed(c.input_error)}</div>
    {c.usage_source === "reported" ? <>
      <div>Cached input {number(c.cached_input_tokens)} · Cache writes {number(c.cache_write_tokens)}</div>
      <div>Output {number(c.output_tokens)} · Reasoning {number(c.reasoning_tokens)}</div>
    </> : <div>{c.usage_source === "total_only" ? `Provider reported ${number(c.unattributed_tokens)} tokens without a breakdown.`
      : c.usage_source === "estimated" ? "Provider usage unavailable. Execution usage estimated." : "Request rejected."}</div>}
    <div>{number(c.attempts)} transport attempts · {money(c.cost_micro_usd)}{c.cost_estimated ? " (estimated)" : ""}</div>
    {c.error && <div>{c.error}</div>}
  </Disclosure>)}</>;
}

type Group = { name: string; calls: number; execution_tokens: number; estimated_usage_calls: number;
  priced_micro_usd: number | null; unpriced_calls: number; estimated_cost_calls: number };
type Totals = { groups: Group[] };

export function DomainUsage({ domain }: { domain: string }) {
  const [data, retry, loading, error] = useLoad<Totals>(() => api.get(`/api/usage${qs({ domain, group_by: "feature" })}`), [domain]);
  return <Card>
    <h3>Model usage</h3>
    {error || loading || !data ? <LoadState label="Loading usage…" error={error} retry={retry} />
      : data.groups.length === 0 ? <EmptyState>No model calls recorded in this domain.</EmptyState>
      : <DataTable dense>
        <thead><tr><th>Feature</th><th>Calls</th><th>Execution tokens</th><th>Cost</th></tr></thead>
        <tbody>{data.groups.map(group => <tr key={group.name}>
          <td>{group.name}</td><td>{number(group.calls)}</td>
          <td>{number(group.execution_tokens)}{group.estimated_usage_calls > 0 && ` (estimated on ${group.estimated_usage_calls} calls)`}</td>
          <td>{money(group.priced_micro_usd)}{group.estimated_cost_calls > 0 && " (includes estimates)"}
            {group.unpriced_calls > 0 && group.priced_micro_usd != null && ` + ${group.unpriced_calls} unpriced calls`}</td>
        </tr>)}</tbody>
      </DataTable>}
  </Card>;
}
