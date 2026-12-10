import { useEffect, useRef } from "react";
import { api } from "../api";
import { useApp, useDomainDatasets, usePaged } from "../state";
import { Badge, IconButton, Link, isPlainClick } from "../ui";
import { Activity, BookOpen, CircleAlert, Database, FileCode, FlaskConical, GitBranch, HardDrive, Home, Layers, Link2, ListTree, Network, Sigma, Tags, X } from "../ui/icons";
import type { ComponentType, SVGProps } from "react";
import { refOf } from "../model";

type Entry = { page: string; label: string; Icon: ComponentType<SVGProps<SVGSVGElement>>; roles?: string[] };
// Grouped by the layer each object belongs to: business meaning, the logical model agents query, and physical sources.
// An entry with `roles` is shown to those roles only.
const groups: { label: string; entries: Entry[] }[] = [
  { label: "Workspace", entries: [
    { page: "home", label: "Home", Icon: Home },
    { page: "studio", label: "Knowledge Studio", Icon: BookOpen },
  ] },
  { label: "Business", entries: [
    { page: "domain", label: "Domain & concepts", Icon: Layers },
  ] },
  { label: "Logical model", entries: [
    { page: "model", label: "Model view", Icon: Network },
    { page: "datasets", label: "Datasets", Icon: Database },
    { page: "relationships", label: "Relationships", Icon: Link2 },
    { page: "metrics", label: "Metrics", Icon: Sigma },
    { page: "values", label: "Value mappings", Icon: Tags },
    { page: "queries", label: "Verified queries", Icon: FileCode },
  ] },
  { label: "Technical", entries: [
    { page: "technical", label: "Technical catalog", Icon: HardDrive },
  ] },
  { label: "Quality", entries: [
    { page: "verify", label: "Verify / ask", Icon: FlaskConical },
    { page: "changesets", label: "Change sets", Icon: GitBranch },
    { page: "issues", label: "Issues", Icon: CircleAlert },
    { page: "runs", label: "Agent runs", Icon: ListTree, roles: ["developer", "reviewer"] },
  ] },
];

const SIDEBAR_DATASETS = 20;

export function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { route, model, user, status } = useApp();
  const head = useRef<HTMLDivElement>(null);
  const datasets = useDomainDatasets();
  // The first datasets of the domain and the one that is open; the Datasets page lists and filters them all.
  const shown = route.page === "datasets" ? route.parts[1] : undefined;
  const listed = datasets.slice(0, SIDEBAR_DATASETS);
  const beyond = shown && !listed.some(d => d.name === shown) ? datasets.find(d => d.name === shown) : undefined;
  if (beyond) listed.push(beyond);
  const changed = new Set<string>((model?.drafted || []).map((ref: string) => ref.split("/")[0]));
  const openIssues = usePaged("/api/corrections?open=true&limit=1").total;

  useEffect(() => {
    if (open) head.current?.querySelector("button")?.focus();
  }, [open]);

  return <>
    {open && <div className="navigation-scrim" onClick={onClose} />}
    <aside id="catalog-navigation" className={`sidebar ${open ? "open" : ""}`} onKeyDown={event => {
      const closeButton = head.current?.querySelector("button");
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
      <div className="sidebar-head" ref={head}>
        <IconButton className="navigation-close" label="Close menu" variant="text" onClick={onClose}><X aria-hidden="true" /></IconButton>
      </div>
      <nav aria-label="Workspace navigation" className="sidebar-links">
        {groups.map(({ label, entries }) => <div key={label} className="nav-group">
          <p>{label}</p>
          {entries.filter(entry => entry.roles ? entry.roles.includes(user.role) : entry.page !== "studio" || user.role !== "viewer").map(({ page, label: name, Icon }) => {
            const isDatasets = page === "datasets";
            const current = route.page === page && (!isDatasets || !route.parts[1]);
            return <div key={page}>
              <Link path={page} className={`nav-link ${route.page === page ? "active" : ""}`}
                aria-current={current ? "page" : undefined}
                onClick={event => { if (isPlainClick(event)) onClose(); }}>
                <Icon aria-hidden="true" /><span>{name}</span>
                {page === "issues" && openIssues > 0 && <Badge tone="warning">{openIssues}</Badge>}
              </Link>
              {isDatasets && datasets.length > 0 && <ul className="nav-datasets">
                {listed.map(d => <li key={d.name}>
                  <Link path={`datasets/${d.name}`} className="nav-link" aria-current={route.page === page && route.parts[1] === d.name ? "page" : undefined}
                    onClick={event => { if (isPlainClick(event)) onClose(); }}>
                    <span>{d.label}</span>
                    {changed.has(refOf(model, d.name)) &&
                      <span className="dot" role="img" aria-label="changed in change set" title="changed in change set" />}
                  </Link>
                </li>)}
                {datasets.length > listed.length && <li>
                  <Link path="datasets" className="nav-link nav-more" onClick={event => { if (isPlainClick(event)) onClose(); }}>
                    <span>All {datasets.length.toLocaleString()} datasets</span>
                  </Link>
                </li>}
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
