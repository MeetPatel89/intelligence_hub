export type User = { name: string; role: string; title?: string };

let currentUser: User = JSON.parse(localStorage.getItem("user") || "null") || { name: "j.doe", role: "developer" };

export function setApiUser(u: User) {
  currentUser = u;
  localStorage.setItem("user", JSON.stringify(u));
}

/** Recorded agent runs hold what other people asked and what the model was shown. */
export const canObserve = (user: User) => user.role === "developer" || user.role === "reviewer";
/** Whoever keeps the files agents are made of sees what a repository holds and syncs it. */
export const canMaintain = canObserve;

export class ApiError extends Error {
  status: number;
  body: any;
  constructor(status: number, body: any) {
    super(body?.detail || `HTTP ${status}`);
    this.status = status;
    this.body = body;
  }
}

function init(method: string, body?: any, extra: Record<string, string> = {}): RequestInit {
  const headers: Record<string, string> = { "X-User": currentUser.name, "X-Role": currentUser.role, ...extra };
  if (body instanceof FormData) return { method, headers, body };
  if (body === undefined) return { method, headers };
  return { method, headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

async function json(res: Response): Promise<any> {
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

async function request(method: string, path: string, body?: any): Promise<any> {
  return json(await fetch(path, init(method, body)));
}

/** A step or note an agent reports while it works (see ihub_semantic.progress). */
export type ProgressEvent =
  | { type: "step"; id: number; state: "start" | "done" | "error" | "stopped"; label: string; depth: number;
      detail?: string; duration_ms?: number; error?: string }
  | { type: "thought"; source: "note" | "reasoning"; text: string };

/** POST and follow the run's progress as Server-Sent Events, resolving with its result. A server or proxy
 * that answers with plain JSON gives the same result without progress. Aborting `signal` stops the run.
 * A run with something to show before it ends sends it as a partial body: `onPartial` gets it then, and the
 * result that completes it is laid over it, since the server does not send twice what the partial carried. */
async function stream(path: string, body: any, { onEvent, onPartial, signal }: {
  onEvent?: (e: ProgressEvent) => void; onPartial?: (body: any) => void; signal?: AbortSignal;
} = {}): Promise<any> {
  const res = await fetch(path, { ...init("POST", body, { Accept: "text/event-stream" }), signal });
  if (!res.ok || !res.body || !(res.headers.get("content-type") || "").includes("text/event-stream")) return json(res);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let partial: any = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n?/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const frame = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (!data.length) continue; // A keep-alive comment.
      const payload = JSON.parse(data.join("\n"));
      if (event === "progress") onEvent?.(payload);
      else if (event === "partial") { partial = payload; onPartial?.(payload); }
      else if (event === "result") return partial ? { ...partial, ...payload } : payload;
      else if (event === "error") throw new ApiError(payload.status, payload);
    }
  }
  throw new ApiError(0, { detail: "The connection closed before the answer arrived. Try again." });
}

export const api = {
  get: (p: string) => request("GET", p),
  post: (p: string, b?: any) => request("POST", p, b ?? {}),
  put: (p: string, b?: any) => request("PUT", p, b ?? {}),
  patch: (p: string, b?: any) => request("PATCH", p, b ?? {}),
  delete: (p: string) => request("DELETE", p),
  stream,
};

/** Save a file the API serves to signed-in users. */
export async function download(path: string, filename: string) {
  const res = await fetch(path, { headers: { "X-User": currentUser.name, "X-Role": currentUser.role } });
  if (!res.ok) throw new ApiError(res.status, await res.json().catch(() => null));
  const url = URL.createObjectURL(await res.blob());
  const a = Object.assign(document.createElement("a"), { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}

export function qs(params: Record<string, any>) {
  const s = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null && v !== "")
    .map(([k, v]) => `${k}=${encodeURIComponent(v)}`)
    .join("&");
  return s ? `?${s}` : "";
}
