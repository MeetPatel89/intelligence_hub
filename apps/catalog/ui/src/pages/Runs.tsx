import { useEffect, useRef, useState } from "react";
import { api, canObserve, qs } from "../api";
import { useApp, useLoad } from "../state";
import { Button, DataTable, EmptyState, Link, LoadState, Metric, Page, PageHeader, Pager, Toolbar } from "../ui";
import { RefreshCw, Search } from "../ui/icons";
import { duration, money, number } from "../usage";
import { RunDetail } from "./runs/RunDetail";
import { AGENTS, RunStatus, RunsDenied, STATUS_LABELS, runCost, runTime, runTitle, when, type RunRow } from "./runs/shared";

type Listing = {
  runs: RunRow[]; total: number; authors: string[];
  stats: { runs: number; failed: number; tokens: number; cost_micro_usd: number | null; unpriced: number;
    median_ms: number | null; p95_ms: number | null };
};

const SIZE = 50;
const FILTERS = ["q", "agent", "status", "author", "period", "session"] as const;
const PERIODS = { "1h": "Last hour", "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" };

/** How long a run's prompts and results are kept, from the server's settings. */
export function retentionLine(observability?: { capture_content: boolean; retention_days: number | null; result_rows?: number | null }) {
  if (!observability) return null;
  if (!observability.capture_content) return "Content capture is off. Runs keep their steps, timings, tokens and tool names, without prompts or results.";
  const rows = observability.result_rows;
  const answers = rows === 0 ? " Rows of answers are not kept." : rows ? ` An answer keeps its first ${rows.toLocaleString()} rows.` : "";
  return (observability.retention_days
    ? `Prompts and results are kept for ${observability.retention_days} day${observability.retention_days === 1 ? "" : "s"}. After that a run keeps its steps, timings and tokens.`
    : "Prompts and results are kept with every run.") + answers;
}

export function Runs() {
  const { route, user } = useApp();
  if (!canObserve(user)) return <RunsDenied />;
  return route.parts[1] ? <RunDetail key={route.parts[1]} id={route.parts[1]} /> : <RunList />;
}

function RunList() {
  const { route, go, status } = useApp();
  const filters = Object.fromEntries(FILTERS.map(key => [key, route.query.get(key) || ""])) as Record<typeof FILTERS[number], string>;
  const offset = Math.max(0, Number(route.query.get("offset")) || 0);
  const set = (change: Partial<typeof filters> & { offset?: number }) =>
    go("runs" + qs({ ...filters, offset: undefined, ...change, ...(change.offset ? { offset: change.offset } : {}) }));
  const [data, reload, loading, error] = useLoad<Listing>(
    () => api.get("/api/runs" + qs({ ...filters, offset, limit: SIZE })), [route.query.toString()]);
  const filtered = FILTERS.some(key => filters[key]);

  // The address follows the search box once typing pauses. The box follows the address only when the address
  // changed by other means (back, a link), so a change the box asked for never overwrites what is being typed.
  const [search, setSearch] = useState(filters.q);
  const asked = useRef(filters.q);
  useEffect(() => {
    if (filters.q === asked.current) return;
    asked.current = filters.q;
    setSearch(filters.q);
  }, [filters.q]);
  useEffect(() => {
    const text = search.trim();
    if (text === filters.q) return;
    const timer = setTimeout(() => { asked.current = text; set({ q: text }); }, 300);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, filters.q]);
  const clear = () => { asked.current = ""; setSearch(""); go("runs"); };

  const stats = data?.stats;
  return <Page width="wide" className="runs-page">
    <PageHeader title="Agent runs" meta={retentionLine(status?.observability)}
      actions={<Button onClick={reload} disabled={loading}><RefreshCw aria-hidden="true" />Refresh</Button>} />
    {stats && <div className="metrics run-metrics" aria-label="Totals for these runs">
      <Metric label="Runs">{number(stats.runs)}</Metric>
      <Metric label={stats.runs > 0 ? `Failed · ${Math.round(stats.failed / stats.runs * 100)}%` : "Failed"}>
        <span className={stats.failed ? "err-text" : undefined}>{number(stats.failed)}</span>
      </Metric>
      <Metric label="Median time">{duration(stats.median_ms)}</Metric>
      <Metric label="95th percentile">{duration(stats.p95_ms)}</Metric>
      <Metric label="Tokens">{number(stats.tokens)}</Metric>
      <Metric label={stats.cost_micro_usd != null && stats.unpriced > 0 ? `Cost · ${number(stats.unpriced)} runs unpriced` : "Cost"}>
        {stats.cost_micro_usd != null ? money(stats.cost_micro_usd) : stats.unpriced ? "Unpriced" : money(0)}</Metric>
    </div>}
    <Toolbar className="run-filters" role="search" aria-label="Filter runs">
      <label className="catalog-filter run-search"><Search aria-hidden="true" />
        <input type="search" aria-label="Search questions and messages" placeholder="Search questions and messages…"
          value={search} onChange={event => setSearch(event.target.value)} /></label>
      <select aria-label="Agent" value={filters.agent} onChange={event => set({ agent: event.target.value })}>
        <option value="">All agents</option>
        {Object.entries(AGENTS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <select aria-label="Status" value={filters.status} onChange={event => set({ status: event.target.value })}>
        <option value="">Any status</option>
        <option value="failed">Failed, limited or interrupted</option>
        {Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <select aria-label="User" value={filters.author} onChange={event => set({ author: event.target.value })}>
        <option value="">Everyone</option>
        {[...new Set([...(data?.authors || []), ...(filters.author ? [filters.author] : [])])].sort()
          .map(author => <option key={author} value={author}>{author}</option>)}
      </select>
      <select aria-label="Period" value={filters.period} onChange={event => set({ period: event.target.value })}>
        <option value="">Any time</option>
        {Object.entries(PERIODS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      {filtered && <div className="cluster run-filter-actions">
        {filters.session && <span className="run-session-filter small">{filters.session.startsWith("S-") ? "One Knowledge Studio session" : "One conversation"}
          <Button variant="text" size="small" onClick={() => set({ session: "" })}>Show all</Button></span>}
        <Button variant="text" size="small" onClick={clear}>Clear filters</Button>
      </div>}
    </Toolbar>
    {error || !data ? <LoadState label="Loading runs…" error={error} retry={reload} />
      : data.runs.length === 0 ? <EmptyState>{filtered ? "No runs match these filters."
        : "No runs yet. Ask a question on the Ask page or send the assistant a message, and the run appears here."}</EmptyState>
      : <DataTable dense aria-label="Agent runs" className="runs-table" aria-busy={loading}>
        <thead><tr><th scope="col">Input</th><th scope="col">Status</th><th scope="col">Agent</th>
          <th scope="col">Started</th><th scope="col">User</th><th scope="col" className="num">Time</th><th scope="col" className="num">Model calls</th>
          <th scope="col" className="num">Tools</th><th scope="col" className="num">Tokens</th><th scope="col" className="num">Cost</th></tr></thead>
        <tbody>{data.runs.map(run => <tr key={run.id}>
          <td className="run-input"><Link path={`runs/${run.id}`} className={run.title ? undefined : "muted"}
            title={run.title || undefined}>{runTitle(run)}</Link></td>
          <td><RunStatus status={run.status} /></td>
          <td className="run-agent">{AGENTS[run.agent] || run.agent}</td>
          <td className="nowrap"><time dateTime={run.started_at}>{when(run.started_at)}</time></td>
          <td className="nowrap">{run.author || "—"}</td>
          <td className="num">{runTime(run)}</td>
          <td className="num">{number(run.model_calls)}</td>
          <td className="num">{number(run.tool_calls)}{run.tool_errors > 0 && <span className="err-text"> · {run.tool_errors} failed</span>}</td>
          <td className="num">{number(run.execution_tokens)}</td>
          <td className="num">{runCost(run)}</td>
        </tr>)}</tbody>
      </DataTable>}
    {data && <Pager offset={offset} total={data.total} size={SIZE} set={next => set({ offset: next })} />}
  </Page>;
}
