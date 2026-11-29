import { useEffect, useRef } from "react";
import { api } from "../api";
import { useApp, useLoad } from "../state";
import { Badge, IconButton, Link, isPlainClick } from "../ui";
import { Activity, BookOpen, CircleAlert, Database, FlaskConical, GitBranch, Home, Layers, Network, X } from "../ui/icons";

const groups = [
  { label: "Workspace", entries: [
    { page: "home", label: "Home", Icon: Home },
    { page: "studio", label: "Knowledge Studio", Icon: BookOpen },
  ] },
  { label: "Model", entries: [
    { page: "domain", label: "Domain & values", Icon: Layers },
    { page: "model", label: "Model view", Icon: Network },
    { page: "datasets", label: "Datasets", Icon: Database },
  ] },
  { label: "Quality", entries: [
    { page: "verify", label: "Verify / ask", Icon: FlaskConical },
    { page: "changesets", label: "Change sets", Icon: GitBranch },
    { page: "issues", label: "Issues", Icon: CircleAlert },
  ] },
  { label: "Sources", entries: [
    { page: "technical", label: "Technical catalog", Icon: Database },
  ] },
];

export function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { route, model, domain, user, status } = useApp();
  const brand = useRef<HTMLDivElement>(null);
  const datasets = Object.values<any>(model?.elements.dataset || {}).filter(d => d.domain === domain)
    .sort((a, b) => a.label.localeCompare(b.label));
  const [corrections] = useLoad(() => api.get("/api/corrections"), []);
  const openIssues = (corrections || []).filter((c: any) => !["resolved", "wont_fix"].includes(c.status)).length;

  useEffect(() => {
    if (open) brand.current?.querySelector("button")?.focus();
  }, [open]);

  return <>
    {open && <div className="navigation-scrim" onClick={onClose} />}
    <aside id="catalog-navigation" className={`sidebar ${open ? "open" : ""}`} onKeyDown={event => {
      const closeButton = brand.current?.querySelector("button");
      if (!open || !closeButton?.getClientRects().length) return;
      if (event.key === "Escape") onClose();
      if (event.key !== "Tab") return;
      const links = event.currentTarget.querySelectorAll<HTMLAnchorElement>("a[href]");
      const last = links[links.length - 1];
      if (event.shiftKey && event.target === links[0]) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && event.target === last) {
        event.preventDefault();
        links[0].focus();
      }
    }}>
      <div className="sidebar-brand" ref={brand}>
        <Link path="home" onClick={event => { if (isPlainClick(event)) onClose(); }}><Layers aria-hidden="true" />Semantic Catalog</Link>
        <IconButton className="navigation-close" label="Close menu" variant="text" onClick={onClose}><X aria-hidden="true" /></IconButton>
      </div>
      <nav aria-label="Workspace navigation" className="sidebar-links">
        {groups.map(({ label, entries }) => <div key={label} className="nav-group">
          <p>{label}</p>
          {entries.filter(entry => entry.page !== "studio" || user.role !== "viewer").map(({ page, label: name, Icon }) => {
            const isDatasets = page === "datasets";
            const path = isDatasets ? (datasets.length ? `datasets/${datasets[0].id}` : "technical") : page;
            return <div key={page}>
              <Link path={path} className={`nav-link ${route.page === page ? "active" : ""}`}
                aria-current={route.page === page && !isDatasets ? "page" : undefined}
                onClick={event => { if (isPlainClick(event)) onClose(); }}>
                <Icon aria-hidden="true" /><span>{name}</span>
                {page === "issues" && openIssues > 0 && <Badge tone="warning">{openIssues}</Badge>}
              </Link>
              {isDatasets && datasets.length > 0 && <ul className="nav-datasets">
                {datasets.map(d => <li key={d.id}>
                  <Link path={`datasets/${d.id}`} className="nav-link" aria-current={route.page === page && route.parts[1] === d.id ? "page" : undefined}
                    onClick={event => { if (isPlainClick(event)) onClose(); }}>
                    <span>{d.label}</span>
                    {model.drafted.some((ref: string) => ref === `dataset:${d.id}` || ref.startsWith(`dataset:${d.id}/`)) &&
                      <span className="dot" role="img" aria-label="changed in change set" title="changed in change set" />}
                  </Link>
                </li>)}
              </ul>}
            </div>;
          })}
        </div>)}
      </nav>
      <footer className="sidebar-footer" title="Set IHUB_CHAT_MODEL or configure LLM_BASE_URL and LLM_MODEL">
        <Activity aria-hidden="true" /><span>LLM</span>
        <Badge tone={status?.llm?.configured ? "success" : "neutral"}>{status?.llm?.configured ? status.llm.model : "off (rules)"}</Badge>
      </footer>
    </aside>
  </>;
}
