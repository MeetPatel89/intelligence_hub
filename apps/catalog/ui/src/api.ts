export type User = { name: string; role: string; title?: string };

let currentUser: User = JSON.parse(localStorage.getItem("user") || "null") || { name: "j.doe", role: "developer" };

export function setApiUser(u: User) {
  currentUser = u;
  localStorage.setItem("user", JSON.stringify(u));
}

export class ApiError extends Error {
  status: number;
  body: any;
  constructor(status: number, body: any) {
    super(body?.detail || `HTTP ${status}`);
    this.status = status;
    this.body = body;
  }
}

async function request(method: string, path: string, body?: any): Promise<any> {
  const init: RequestInit = {
    method,
    headers: { "X-User": currentUser.name, "X-Role": currentUser.role } as Record<string, string>,
  };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

export const api = {
  get: (p: string) => request("GET", p),
  post: (p: string, b?: any) => request("POST", p, b ?? {}),
  put: (p: string, b?: any) => request("PUT", p, b ?? {}),
  patch: (p: string, b?: any) => request("PATCH", p, b ?? {}),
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
