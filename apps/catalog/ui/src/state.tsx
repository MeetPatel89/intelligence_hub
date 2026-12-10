import { LoadState, Page } from "./ui";
import { useDialogs } from "./ui/Dialog";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { api, qs, setApiUser, type User } from "./api";
import { datasetsOf } from "./model";
import { newWorkbench, restoreWorkbench, type WorkbenchQuery, type WorkbenchState } from "./workbench";

export type Selection = { kind: string; id: string; sub?: string } | null;
export type Route = { page: string; parts: string[]; query: URLSearchParams };
export type ToastAction = { label: string; run: () => void };
type StudioFocus = { label?: string; domain?: string; csId?: string | null; ref?: string; query?: WorkbenchQuery | null };

type Ctx = {
  proposed?: string;
  user: User;
  setUser: (u: User) => void;
  users: User[];
  status: any;
  csId: string | null;
  setCsId: (id: string | null, expected?: string | null) => void;
  model: any;
  reloadModel: (cs?: string | null) => Promise<void>;
  workbench: WorkbenchState;
  setWorkbench: Dispatch<SetStateAction<WorkbenchState>>;
  selection: Selection;
  setSelection: (s: Selection) => void;
  route: Route;
  go: (hash: string) => void;
  routePath: (path: string) => string;
  /** Navigate to the exact place an element reference (e.g. dataset:licenses/fields/status) is edited. */
  refPath: (ref: string, tab?: string) => string;
  openRef: (ref: string, tab?: string) => void;
  toast: (msg: string, kind?: "ok" | "err", action?: ToastAction) => void;
  toasts: { id: number; msg: string; kind: string; action?: ToastAction }[];
  edit: (kind: string, elementId: string, after: any, summary?: string, extra?: any) => Promise<any>;
  bump: number;
  refreshAll: () => void;
  rightTab: string;
  setRightTab: (t: string) => void;
  openAssistant: () => void;
  studioFocus: (StudioFocus & { route: Route }) | null;
  setStudioFocus: Dispatch<SetStateAction<Ctx["studioFocus"]>>;
  studioSource: { session: string; query: WorkbenchQuery; artifact?: string } | null;
  setStudioSource: Dispatch<SetStateAction<Ctx["studioSource"]>>;
  /** The domain being worked on: datasets, examples, conventions and defaults are scoped to it. */
  domain: string;
  setDomain: (id: string) => void;
  createDomain: () => Promise<string | null>;
  /** Element reference → what currently fails for it (validation errors, and failing checks and verified examples
   * among the kept results). */
  failing: Record<string, string[]>;
};

const AppContext = createContext<Ctx>(null as any);
export const useApp = () => useContext(AppContext);

export function useDomainDatasets() {
  const { model, domain } = useApp();
  return datasetsOf(model, domain).sort((a, b) => a.label.localeCompare(b.label));
}

/** Associate assistant context with the current page, even when the panel is closed. */
export function useStudioFocus(focus?: StudioFocus) {
  const { route, setStudioFocus } = useApp();
  const { label, domain, csId, ref, query } = focus || {};
  const { sql, dialect, question } = query || {};
  const active = !!focus;
  const querySelected = query !== undefined;
  useLayoutEffect(() => {
    if (!active) return;
    setStudioFocus({ route, label, domain, csId, ref,
      query: sql?.trim() && dialect ? { sql, dialect, question: question || "" } : querySelected ? null : undefined });
  }, [active, route, label, domain, csId, ref, sql, dialect, question, querySelected, setStudioFocus]);
}

export function selectionFromRef(ref: string): Selection {
  const separator = ref.indexOf(":");
  if (separator < 1) return null;
  const [id, ...sub] = ref.slice(separator + 1).split("/");
  return id ? { kind: ref.slice(0, separator), id, sub: sub.join("/") || undefined } : null;
}

/** Reuse the catalog editors for a pending Studio candidate and its draft. */
export function EditorScope({overrides, children}: {overrides: Partial<Ctx>; children: ReactNode}) {
  const app = useApp();
  return <AppContext.Provider value={{...app, ...overrides}}>{children}</AppContext.Provider>;
}

function parseHash(): Route {
  const raw = window.location.hash.replace(/^#\/?/, "") || "home";
  if (raw === "query" || raw.startsWith("query?")) {
    const compare = new URLSearchParams(raw.split("?")[1]).get("mode") === "compare";
    window.history.replaceState(null, "", "#/" + (compare ? "studio/compare" : "studio/import?resume=1"));
    return parseHash();
  }
  const [path, query] = raw.split("?");
  const parts = path.split("/").filter(Boolean);
  return { page: parts[0] || "home", parts, query: new URLSearchParams(query || "") };
}

let toastId = 0;

export function AppProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<any>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api.get("/api/status").then(s => active && setStatus(s), e => active && setError(e.message));
    return () => { active = false; };
  }, []);
  if (!status) return <Page><LoadState error={error} label="Loading catalog…" /></Page>;
  return <CatalogProvider key={status.profile} status={status} setStatus={setStatus}>{children}</CatalogProvider>;
}

function CatalogProvider({ children, status, setStatus }: { children: ReactNode; status: any; setStatus: (s: any) => void }) {
  const { prompt } = useDialogs();
  const prefix = status.profile === "licensing" ? "" : status.profile + ".";
  const [user, setUserState] = useState<User>(status.identity || JSON.parse(localStorage.getItem("user") || "null") || { name: "j.doe", role: "developer" });
  const [csId, setCsIdState] = useState<string | null>(localStorage.getItem(prefix + "csId"));
  const currentCs = useRef(csId);
  const modelRequest = useRef(0);
  const workbenchKey = status.profile + ".workbench";
  const [workbench, setWorkbench] = useState(() => restoreWorkbench(workbenchKey, {sql: "", question: "", dialect: status.dialect, name: ""}));
  useEffect(() => {
    try { localStorage.setItem(workbenchKey, JSON.stringify(workbench.query)); }
    catch { /* The query stays available during navigation if storage is full or disabled. */ }
  }, [workbenchKey, workbench.query]);
  const [model, setModel] = useState<any>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [route, setRoute] = useState<Route>(parseHash);
  const [toasts, setToasts] = useState<any[]>([]);
  const [bump, setBump] = useState(0);
  const [rightTab, setRightTab] = useState(() => route.query.get("assistant") === "1" ? "assistant" : "hidden");
  const openAssistant = () => {
    setRightTab("assistant");
    requestAnimationFrame(() => document.getElementById("assistant-composer")?.focus());
  };
  const [studioFocus, setStudioFocus] = useState<Ctx["studioFocus"]>(null);
  const [studioSource, setStudioSource] = useState<Ctx["studioSource"]>(null);
  const [domainId, setDomainState] = useState<string>(localStorage.getItem(prefix + "domain") || "");
  const [failing, setFailing] = useState<Record<string, string[]>>({});
  const domains = Object.keys(model?.elements?.domain || {});
  const domain = domains.includes(domainId) ? domainId : domains[0] || "";
  const setDomain = (id: string) => {
    localStorage.setItem(prefix + "domain", id);
    setDomainState(id);
  };

  const toast = useCallback((msg: string, kind: "ok" | "err" = "ok", action?: ToastAction) => {
    const id = ++toastId;
    const dismiss = () => setToasts((t) => t.filter((x) => x.id !== id));
    // An action runs at most once and closes its toast; a toast with one stays long enough to read and act on.
    const offered = action && { label: action.label, run: () => { dismiss(); action.run(); } };
    setToasts((t) => [...t, { id, msg, kind, action: offered }]);
    setTimeout(dismiss, action ? 15000 : kind === "err" ? 7000 : 3500);
  }, []);

  const setUser = (u: User) => {
    setStudioSource(null);
    setApiUser(u);
    setUserState(u);
    setBump((b) => b + 1);
  };

  const setCsId = (id: string | null, expected?: string | null) => {
    if (expected !== undefined && currentCs.current !== expected) return;
    currentCs.current = id;
    if (id) localStorage.setItem(prefix + "csId", id);
    else localStorage.removeItem(prefix + "csId");
    setCsIdState(id);
  };

  const reloadModel = useCallback(async (cs = csId) => {
    if (currentCs.current !== cs) return;
    const request = ++modelRequest.current;
    const m = await api.get(`/api/model${qs({ cs })}`);
    if (currentCs.current === cs && request === modelRequest.current) setModel(m);
  }, [csId]);

  useEffect(() => {
    if (bump) api.get("/api/status").then(setStatus);
  }, [bump, setStatus]);

  useEffect(() => {
    if (!csId) return;
    api.get(`/api/changesets/${csId}?full=false`).then(
      (r) => r.change_set.status !== "open" && setCsId(null, csId),
      () => setCsId(null, csId),
    );
  }, [csId, bump]);

  useEffect(() => {
    reloadModel().catch((e) => toast(e.message, "err"));
    // Health reads kept check results (it runs none), after the model so it never blocks it.
    let live = true;
    api.get(`/api/health${qs({ cs: csId })}`).then((h) => live && setFailing(h.failing), () => {});
    return () => {
      live = false;
    };
  }, [reloadModel, bump]);

  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const go = (hash: string) => {
    window.location.hash = hash.startsWith("#") ? hash : `#/${hash}`;
  };

  const refPath = (ref: string, tab?: string) => {
    const [kind, rest = ""] = ref.split(":");
    const [id, section] = rest.split("/");
    if (kind === "dataset") {
      const t = tab || (section === "fields" ? "Fields" : "Overview");
      return `datasets/${id}?tab=${t}`;
    }
    if (kind === "relationship") return `relationships/${id}`;
    if (kind === "metric") return `metrics/${id}`;
    if (kind === "value_mapping") return `values/${id}`;
    if (kind === "verified_query") return `queries/${id}`;
    if (kind === "test") return "verify";
    if (kind === "concept") return "studio/library/" + encodeURIComponent(ref);
    return "domain";
  };

  const openRef = (ref: string, tab?: string) => {
    const [kind, rest = ""] = ref.split(":");
    const [id, section, subId] = rest.split("/");
    const owner = kind === "domain" ? id : model?.elements?.[kind]?.[id]?.domain;
    if (owner && owner !== domain && model?.elements?.domain?.[owner]) setDomain(owner);
    if (kind === "dataset" || kind === "relationship") {
      setSelection({ kind, id, sub: section && subId ? `${section}/${subId}` : undefined });
    }
    go(refPath(ref, tab));
  };

  const edit = async (kind: string, elementId: string, after: any, summary?: string, extra: any = {}) => {
    try {
      const res = await api.post("/api/edit", { cs_id: csId, kind, element_id: elementId, after, summary, base: model.elements[kind]?.[elementId] ?? null, ...extra });
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      if (res.proposal) toast(`Added to ${res.change_set_id}: ${res.proposal.summary}`);
      else toast("No change");
      await reloadModel(res.change_set_id);
      setBump((b) => b + 1);
      return res;
    } catch (e: any) {
      // A clash with someone else's newer change names what they changed and offers to show it.
      if (e.status === 409) toast(e.message, "err", {
        label: "Reload", run: () => { reloadModel(csId).then(() => setBump((b) => b + 1)).catch((r) => toast(r.message, "err")); },
      });
      else toast(e.message, "err");
      throw e;
    }
  };

  const createDomain = async () => {
    const label = (await prompt({ title: "New domain", label: "Name of the new domain",
      message: "A business area with its own owners, datasets and examples.", action: "Create" }))?.trim();
    if (!label) return null;
    const id = label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
    if (!id || domains.includes(id)) {
      toast(id ? "A domain with this name already exists" : "Include a letter or number in the domain name", "err");
      return null;
    }
    try {
      await edit("domain", id, { name: id, label, description: "", owners: { business: [], developer: [], reviewer: [] }, identifier_default: null });
      setDomain(id);
      return id;
    } catch {
      return null; // edit displays the server error.
    }
  };

  return (
    <AppContext.Provider
      value={{
        user, setUser, users: status?.users || [], status, csId, setCsId, model, reloadModel, selection, setSelection,
        route, go, routePath: path => path, refPath, openRef, toast, toasts, edit, bump, refreshAll: () => setBump((b) => b + 1), rightTab, setRightTab, openAssistant,
        domain, setDomain, createDomain, failing, workbench, setWorkbench,
        studioFocus, setStudioFocus, studioSource, setStudioSource,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export type Paged<T = any> = { items: T[]; total: number; more: boolean; loading: boolean; loadMore: () => void; reload: () => void };

/**
 * A list the server pages ({items, next, total}): the first page of `path`, or nothing while `path` is null, and
 * each page after it on `loadMore`. `reload` starts again from the first page.
 */
export function usePaged<T = any>(path: string | null, deps: any[] = []): Paged<T> {
  const { bump, toast } = useApp();
  const [page, setPage] = useState<{ items: T[]; next: string | null; total: number }>({ items: [], next: null, total: 0 });
  const [loading, setLoading] = useState(false);
  const [n, setN] = useState(0);
  const request = useRef(0);
  useEffect(() => {
    const id = ++request.current;
    if (!path) {
      setPage({ items: [], next: null, total: 0 });
      return;
    }
    setLoading(true);
    api.get(path)
      .then((first) => id === request.current && setPage(first))
      .catch((e) => id === request.current && toast(e.message, "err"))
      .finally(() => id === request.current && setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, bump, n, ...deps]);
  const loadMore = () => {
    if (!path || !page.next || loading) return;
    const id = request.current;
    setLoading(true);
    api.get(`${path}${path.includes("?") ? "&" : "?"}cursor=${encodeURIComponent(page.next)}`)
      .then((later) => id === request.current
        && setPage((shown) => ({ items: [...shown.items, ...later.items], next: later.next, total: later.total })))
      .catch((e) => id === request.current && toast(e.message, "err"))
      .finally(() => id === request.current && setLoading(false));
  };
  return { items: page.items, total: page.total, more: !!page.next, loading, loadMore, reload: () => setN((x) => x + 1) };
}

export function useLoad<T = any>(fn: () => Promise<T>, deps: any[]): [T | null, () => void, boolean, string | null] {
  const { bump, toast } = useApp();
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    fn()
      .then((d) => live && setData(d))
      .catch((e) => {
        if (live) {
          setError(e.message);
          toast(e.message, "err");
        }
      })
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, bump, n]);
  return [data, () => setN((x) => x + 1), loading, error];
}
