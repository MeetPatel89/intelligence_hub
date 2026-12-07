import { Alert, Badge, Page, PageHeader, type Tone } from "../../ui";
import { duration, money } from "../../usage";

/** The facts of one recorded run, as listed (see ihub_semantic.run_store). */
export type RunRow = {
  id: string; agent: "assistant" | "answering"; status: string; started_at: string; duration_ms: number | null;
  author: string | null; role: string | null; domain: string | null; change_set_id: string | null; session_id: string | null;
  model: string | null; model_calls: number; tool_calls: number; tool_errors: number;
  input_tokens: number | null; output_tokens: number | null; execution_tokens: number; cost_micro_usd: number | null;
  error: string | null; title: string | null; content_state: "captured" | "off" | "pruned";
};

export const AGENTS: Record<string, string> = { assistant: "Modeling assistant", answering: "Answering agent" };
const STATUSES: Record<string, [string, Tone]> = {
  running: ["Running", "draft"], ok: ["Completed", "success"], unanswered: ["Unanswered", "warning"],
  error: ["Failed", "danger"], stopped: ["Stopped", "neutral"], limit: ["Limit reached", "warning"],
  interrupted: ["Interrupted", "danger"],
};
export const STATUS_LABELS = Object.fromEntries(Object.entries(STATUSES).map(([key, [label]]) => [key, label]));

export function RunStatus({ status }: { status: string }) {
  const [label, tone] = STATUSES[status] || [status.replaceAll("_", " "), "neutral" as Tone];
  return <Badge tone={tone}>{label}</Badge>;
}

export const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
/** A run with no model call costs nothing; one with calls and no price is unpriced. */
export const runCost = (run: Pick<RunRow, "cost_micro_usd" | "model_calls">) =>
  run.cost_micro_usd != null ? money(run.cost_micro_usd) : run.model_calls ? "Unpriced" : "—";
export const runTime = (run: Pick<RunRow, "duration_ms" | "status">) => run.status === "running" ? "Running…" : duration(run.duration_ms);
/** What a run without kept content is called. */
export const runTitle = (run: Pick<RunRow, "title" | "content_state">) => run.title
  || (run.content_state === "off" ? "Content not captured" : run.content_state === "pruned" ? "Content removed after retention" : "No input");

export function RunsDenied() {
  return <Page>
    <PageHeader title="Agent runs" />
    <Alert>Agent runs are open to developers and reviewers. They hold what other people asked and what the model was shown.</Alert>
  </Page>;
}
