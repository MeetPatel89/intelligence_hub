import { useDialogs } from "./ui/Dialog";
import { useMemo, useState } from "react";
import { api } from "./api";
import { useApp, useLoad } from "./state";
import { ROLE_LABEL } from "./components";
import { RightPanel } from "./panels";
import { Studio } from "./studio/Studio";
import { Home } from "./pages/Home";
import { ModelView } from "./pages/ModelView";
import { DatasetEditor } from "./pages/DatasetEditor";

import { Verify } from "./pages/Verify";
import { ChangeSets, ChangeSetReview } from "./pages/ChangeSets";
import { IssuesPage } from "./pages/IssuesPage";
import { Technical } from "./pages/Technical";
import { DomainPage } from "./pages/DomainPage";

function Header() {
  const { prompt } = useDialogs();
  const { user, setUser, users, csId, setCsId, status, go, model, bump, domain, setDomain, createDomain } = useApp();
  const { rightTab, setRightTab, openAssistant } = useApp();
  const [open] = useLoad(() => api.get("/api/changesets?status=open"), [csId]);
  const newCs = async () => {
    const title = await prompt({ title: "New change set", label: "Change set title", action: "Create" });
    if (title === null) return;
    const cs = await api.post("/api/changesets", { title });
    setCsId(cs.id);
  };
  const domains: any[] = model ? Object.values(model.elements.domain) : [];
  const pickDomain = async (id: string) => {
    if (id !== "__new__") {
      setDomain(id);
      return go("home");
    }
    if (await createDomain()) go("domain");
  };
  return (
    <header className="header">
      <div className="brand" onClick={() => go("home")}>
        Semantic Catalog <span className="muted">prototype</span>
      </div>
      <label className="check muted" title="Datasets, examples, conventions and identifier defaults are scoped to a domain; value sets and datasets can be shared across domains">
        Domain
        <select value={domain} onChange={(e) => pickDomain(e.target.value)}>
          {domains.length === 0 && <option value="">…</option>}
          {domains.map((d) => <option key={d.id} value={d.id}>{d.label}{model.drafted.includes(`domain:${d.id}`) ? " (draft)" : ""}</option>)}
          {user.role !== "viewer" && <option value="__new__">+ New domain…</option>}
        </select>
      </label>
      <div className="cs-select">
        <span className="muted">Change set</span>
        <select value={csId || ""} onChange={(e) => setCsId(e.target.value || null)} key={bump}>
          <option value="">— published v{status?.version} (edits start a new one) —</option>
          {(open || []).map((c: any) => (
            <option key={c.id} value={c.id}>
              {c.id}: {c.title} ({(c.counts?.pending || 0) + (c.counts?.conflict || 0)} to review)
            </option>
          ))}
        </select>
        <button className="btn small" onClick={newCs}>New</button>
        {csId && <button className="btn small primary" onClick={() => go(`changesets/${csId}`)}>Review</button>}
      </div>
      <Search />
      <div className="spacer" />
      {user.role !== "viewer" && <button id="assistant-toggle" type="button" className="btn"
        aria-controls="catalog-side-panel" aria-expanded={rightTab !== "hidden"}
        onClick={() => rightTab === "assistant" ? setRightTab("hidden") : openAssistant()}>Assistant</button>}
      {user.role === "viewer" && <span className="badge warn" title="Viewers can ask questions and report issues; they cannot change the model">read-only</span>}
      <span className={`badge ${status?.llm?.configured ? "ok" : ""}`} title="Set IHUB_CHAT_MODEL or configure LLM_BASE_URL and LLM_MODEL">
        LLM: {status?.llm?.configured ? status.llm.model : "off (rules)"}
      </span>
      <select
        className="user-select" disabled={!!status.identity}
        value={user.name}
        onChange={(e) => setUser(users.find((u) => u.name === e.target.value)!)}
        title="Switch persona to see role-based behavior"
      >
        {users.map((u) => (
          <option key={u.name} value={u.name}>
            {u.name} — {ROLE_LABEL[u.role]}
          </option>
        ))}
      </select>
    </header>
  );
}

/** Business-language search over the model: labels, aliases, value names, and (for developers) source names. */
function Search() {
  const { model, openRef } = useApp();
  const [q, setQ] = useState("");
  const hits = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!model || needle.length < 2) return [];
    const out: { ref: string; label: string; kind: string; tab?: string }[] = [];
    const has = (...xs: any[]) => xs.flat().some((x) => typeof x === "string" && x.toLowerCase().includes(needle));
    for (const ds of Object.values<any>(model.elements.dataset)) {
      if (has(ds.label, ds.description, ds.row_meaning, ds.source?.table)) out.push({ ref: `dataset:${ds.id}`, label: ds.label, kind: "dataset" });
      for (const f of ds.fields)
        if (has(f.label, f.description, f.aliases, f.source)) out.push({ ref: `dataset:${ds.id}/fields/${f.id}`, label: `${ds.label} › ${f.label}`, kind: "field" });
      for (const r of ds.relationships)
        if (has(r.label, r.description)) out.push({ ref: `dataset:${ds.id}/relationships/${r.id}`, label: `${ds.label} › ${r.label}`, kind: "relationship" });
    }
    for (const v of Object.values<any>(model.elements.vocabulary))
      for (const val of v.values)
        if (has(v.label, val.label, val.aliases, val.literals)) out.push({ ref: `vocabulary:${v.id}`, label: `${v.label} › ${val.label} (${val.literals.join(", ")})`, kind: "value" });
    return out.slice(0, 10);
  }, [q, model]);
  return (
    <div className="search">
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search datasets, fields, values…" onBlur={() => setTimeout(() => setQ(""), 200)} />
      {hits.length > 0 && (
        <div className="search-results">
          {hits.map((h) => (
            <a key={h.ref + h.label} onMouseDown={() => { openRef(h.ref); setQ(""); }}>
              <span className="tag">{h.kind}</span> {h.label}
            </a>
          ))}
        </div>
      )}
    </div>
  );
}

const NAV = [
  ["home", "Home"],
  ["studio", "Knowledge Studio"],
  ["domain", "Domain & values"],
  ["model", "Model view"],
  ["datasets", "Datasets"],
  ["verify", "Verify / ask"],
  ["changesets", "Change sets"],
  ["issues", "Issues"],
  ["technical", "Technical catalog"],
];

function Nav() {
  const { route, go, model, domain, user } = useApp();
  const datasets = model ? Object.values(model.elements.dataset).filter((d: any) => d.domain === domain).sort((a: any, b: any) => a.label.localeCompare(b.label)) : [];
  const [corrections] = useLoad(() => api.get("/api/corrections"), []);
  const openIssues = (corrections || []).filter((c: any) => !["resolved", "wont_fix"].includes(c.status)).length;
  return (
    <nav className="nav">
      {NAV.filter(([k]) => k !== "studio" || user.role !== "viewer").map(([k, label]) => (
        <div key={k}>
          <a href={k === "datasets" ? undefined : "#/" + k} className={route.page === k ? "active" : ""} onClick={() => go(k === "datasets" ? (datasets[0] ? `datasets/${(datasets[0] as any).id}` : "technical") : k)}>
            {label}
            {k === "issues" && openIssues > 0 && <span className="badge warn">{openIssues}</span>}
          </a>
          {k === "datasets" &&
            datasets.map((d: any) => (
              <a
                key={d.id}
                className={`sub ${route.page === "datasets" && route.parts[1] === d.id ? "active" : ""}`}
                onClick={() => go(`datasets/${d.id}`)}
              >
                {d.label}
                {model.drafted.some((r: string) => r === `dataset:${d.id}` || r.startsWith(`dataset:${d.id}/`)) && <span className="dot" title="changed in change set" />}
              </a>
            ))}
        </div>
      ))}
    </nav>
  );
}

function Page() {
  const { route } = useApp();
  switch (route.page) {
    case "studio":
      return <Studio />;
    case "domain":
      return <DomainPage />;
    case "model":
      return <ModelView />;
    case "datasets":
      return <DatasetEditor id={route.parts[1]} tab={route.query.get("tab") || "Overview"} />;

    case "verify":
      return <Verify />;
    case "changesets":
      return route.parts[1] ? <ChangeSetReview id={route.parts[1]} /> : <ChangeSets />;
    case "issues":
      return <IssuesPage />;
    case "technical":
      return <Technical />;
    default:
      return <Home />;
  }
}

export default function App() {
  const { toasts, model } = useApp();
  return (
    <div className="app">
      <Header />
      <div className="body">
        <Nav />
        <main className="main">{model ? <Page /> : <div className="muted pad">Loading…</div>}</main>
        <RightPanel />
      </div>
      <div className="toasts">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            {t.msg}
          </div>
        ))}
      </div>
    </div>
  );
}
