import { Alert, Badge, Page, PageHeader, type Tone } from "../../ui";
import { duration, money } from "../../usage";

/** The facts of one recorded run, as listed (see ihub_semantic.run_store). */
export type RunRow = {
  id: string; agent: "assistant" | "answering" | "studio" | "describing" | "investigation"; status: string; started_at: string; duration_ms: number | null;
  author: string | null; role: string | null; domain: string | null; change_set_id: string | null; session_id: string | null;
  model: string | null; model_calls: number; tool_calls: number; tool_errors: number;
  input_tokens: number | null; output_tokens: number | null; execution_tokens: number; cost_micro_usd: number | null;
  error: string | null; title: string | null; content_state: "captured" | "off" | "pruned";
};

export const AGENTS: Record<string, string> = { assistant: "Modeling assistant", answering: "Answering agent", studio: "Knowledge Studio",
  describing: "AI fill-in", investigation: "Investigation" };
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

/** A body kept apart from the run's document: its key in `content` and its size (see ihub_semantic.runlog). */
export type Stub = { $text: string; chars: number } | { $json: string; bytes: number };
export type Message = { role: string; text?: Stub; tool_calls?: { id: string; name: string; arguments: Stub }[];
  tool_call_id?: string; reasoning?: Stub[]; opaque_bytes?: number };
export type RunCall = {
  span: number | null; start_ms: number; operation: string; usage: Record<string, any>;
  max_output_tokens?: number | null; json_output?: boolean; messages?: Message[];
  tools?: { names: string[]; specs: Stub }; reply?: Message; finish_reason?: string | null; response_id?: string | null;
  served_model?: string | null; error?: { type: string; message: Stub; reason?: string };
};
export type RunStep = { id: number; name: string; kind: string; start_ms: number; duration_ms: number | null; depth: number;
  status: string; live: boolean; shown?: Stub; detail: Record<string, any>; data: Record<string, any> };
export type RunMeta = {
  input: Record<string, any>; output: Record<string, any>; facts: Record<string, any>;
  error: { type: string; message: Stub; reason?: string } | null; steps: RunStep[]; calls: RunCall[];
  usage: Record<string, any>; environment: Record<string, any>;
};
export type RunDoc = RunRow & {
  meta: RunMeta | null; content: Record<string, any> | null;
  session: { id: string; status: string; started_at: string; title: string | null }[];
  feedback: { corrections: any[]; proposals: any[]; questions: any[] };
};
export type Content = Record<string, any> | null;

export const isStub = (value: any): value is Stub => !!value && typeof value === "object" && ("$text" in value || "$json" in value);
const sizeOf = (stub: Stub) => "$text" in stub ? `${stub.chars.toLocaleString()} characters` : `${stub.bytes.toLocaleString()} bytes`;
/** The text of a body, or null when the run's content was not captured or has been removed. */
export function bodyText(content: Content, stub: Stub): string | null {
  const key = "$text" in stub ? stub.$text : stub.$json;
  if (!content || !(key in content)) return null;
  const value = content[key];
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}
/** A stored value with every body put back, for display. A body that was not kept reads as its size. */
export function reveal(content: Content, value: any): any {
  if (isStub(value)) {
    const key = "$text" in value ? value.$text : value.$json;
    return content && key in content ? content[key] : `(not kept: ${sizeOf(value)})`;
  }
  if (Array.isArray(value)) return value.map(item => reveal(content, item));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, reveal(content, v)]));
  return value;
}
export const missingNote = (stub: Stub, state: RunRow["content_state"]) =>
  `${state === "pruned" ? "Removed after retention" : "Not captured"} · ${sizeOf(stub)}`;
export const words = (value: string) => value.replaceAll("_", " ");
