import { useEffect, useLayoutEffect, useRef, useState, type ComponentType, type MouseEventHandler, type SVGProps } from "react";
import { useApp, useDomainDatasets, usePaged } from "../state";
import { Badge, IconButton, Link, isPlainClick } from "../ui";
import { BookOpen, Bot, CircleAlert, Database, FileCode, FileSpreadsheet, GitBranch, HardDrive, Home, Layers, Link2, ListTree,
  MessageSquare, Network, PanelLeftClose, PanelLeftOpen, SearchCheck, Sigma, Tags, X } from "../ui/icons";
import { refOf } from "../model";
import { ChatModelDialog, takeReturned, type Returned } from "./ChatModel";

type Entry = { page: string; label: string; Icon: ComponentType<SVGProps<SVGSVGElement>>; roles?: string[]; needs?: string };
// Grouped by the layer each object belongs to: business meaning, the logical model agents query, and physical sources.
// An entry with `roles` is shown to those roles only, and one that `needs` a part of the app where /api/status has it.
const groups: { label: string; entries: Entry[] }[] = [
  { label: "Workspace", entries: [
    { page: "home", label: "Home", Icon: Home },
    { page: "ask", label: "Ask", Icon: MessageSquare },
    { page: "investigations", label: "Investigations", Icon: SearchCheck, needs: "repositories" },
    { page: "studio", label: "Knowledge Studio", Icon: BookOpen },
    { page: "dictionary", label: "Data dictionary", Icon: FileSpreadsheet, roles: ["business_owner", "developer", "reviewer"] },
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
    { page: "assets", label: "Agent assets", Icon: Bot, roles: ["developer", "reviewer"], needs: "repositories" },
  ] },
  { label: "Quality", entries: [
    { page: "changesets", label: "Change sets", Icon: GitBranch },
    { page: "issues", label: "Issues", Icon: CircleAlert },
    { page: "runs", label: "Agent runs", Icon: ListTree, roles: ["developer", "reviewer"] },
  ] },
];

const SIDEBAR_DATASETS = 20;

function DatasetShortcuts({ onNavigate }: { onNavigate: MouseEventHandler<HTMLAnchorElement> }) {
  const { route, model } = useApp();
  const datasets = useDomainDatasets();
  // The first datasets of the domain and the one that is open; the Datasets page lists and filters them all.
  const shown = route.page === "datasets" ? route.parts[1] : undefined;
  const listed = datasets.slice(0, SIDEBAR_DATASETS);
  const beyond = shown && !listed.some(d => d.name === shown) ? datasets.find(d => d.name === shown) : undefined;
  if (beyond) listed.push(beyond);
  const changed = new Set<string>((model?.drafted || []).map((ref: string) => ref.split("/")[0]));
  if (!datasets.length) return null;
  return <ul className="nav-datasets">
    {listed.map(d => <li key={d.name}>
      <Link path={`datasets/${d.name}`} className="nav-link" aria-current={shown === d.name ? "page" : undefined}
        onClick={onNavigate}>
        <span className="nav-label">{d.label}</span>
        {changed.has(refOf(model, d.name)) &&
          <span className="dot" role="img" aria-label="changed in change set" title="changed in change set" />}
      </Link>
    </li>)}
    {datasets.length > listed.length && <li>
      <Link path="datasets" className="nav-link nav-more" onClick={onNavigate}>All {datasets.length.toLocaleString()} datasets</Link>
    </li>}
  </ul>;
}

/** Fixed positioning escapes the scrolling navigation. Keyboard focus may scroll the link into view. */
function SidebarHint({ label }: { label: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const hint = ref.current!;
    const anchor = hint.parentElement!;
    const nav = anchor.closest("nav");
    const position = () => {
      const rect = anchor.getBoundingClientRect();
      const bounds = nav?.getBoundingClientRect();
      hint.hidden = !!bounds && (rect.bottom <= bounds.top || rect.top >= bounds.bottom);
      const top = rect.top + (rect.height - hint.offsetHeight) / 2;
      hint.style.top = Math.max(0, Math.min(top, window.innerHeight - hint.offsetHeight)) + "px";
    };
    position();
    window.addEventListener("resize", position);
    nav?.addEventListener("scroll", position);
    return () => {
      window.removeEventListener("resize", position);
      nav?.removeEventListener("scroll", position);
    };
  }, [label]);
  return <span ref={ref} role="tooltip" className="sidebar-hint"><span>{label}</span></span>;
}

export function Sidebar({ open, onClose, collapsed, onToggle }: {
  open: boolean; onClose: () => void; collapsed: boolean; onToggle?: () => void;
}) {
  const { route, user, status } = useApp();
  const head = useRef<HTMLDivElement>(null);
  const nav = useRef<HTMLElement>(null);
  const [hint, setHint] = useState("");
  // Someone GitHub returned from Connect is shown the dialog they left, with how it went.
  const [returned, setReturned] = useState<Returned | null>(takeReturned);
  const [choosing, setChoosing] = useState(returned !== null);
  const openIssues = usePaged("/api/corrections?open=true&limit=1").total;
  const modelName = status?.llm?.configured ? status.llm.model : "off (rules)";
  const ToggleIcon = collapsed ? PanelLeftOpen : PanelLeftClose;

  useEffect(() => {
    if (open) head.current?.querySelector("button")?.focus();
  }, [open]);
  // Restoring dataset shortcuts can push the current section below the visible links.
  useLayoutEffect(() => {
    const list = nav.current!;
    const active = list.querySelector('[aria-current="page"]');
    if (!active) return;
    const { top, bottom } = active.getBoundingClientRect();
    const bounds = list.getBoundingClientRect();
    if (bottom > bounds.bottom) list.scrollTop += bottom - bounds.bottom;
    else if (top < bounds.top) list.scrollTop -= bounds.top - top;
  }, [collapsed, open, route.page, route.parts[1]]);
  useEffect(() => setHint(""), [route, collapsed, user.role]);
  useEffect(() => {
    if (!hint) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHint("");
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  }, [hint]);

  const describe = (key: string, label: string) => {
    if (!collapsed) return;
    const show = () => setHint(key);
    const hide = () => setHint("");
    return { "aria-label": label, onMouseEnter: show, onFocus: show, onMouseLeave: hide, onBlur: hide };
  };
  const navigate: MouseEventHandler<HTMLAnchorElement> = event => {
    if (isPlainClick(event)) {
      setHint("");
      onClose();
    }
  };

  return <>
    {open && <div className="navigation-scrim" onClick={onClose} />}
    <aside id="catalog-navigation" className={open ? "sidebar open" : "sidebar"} aria-label="Catalog navigation" onKeyDown={event => {
      if (!open) return;
      if (event.key === "Escape") onClose();
      if (event.key !== "Tab") return;
      const first = head.current?.querySelector("button");
      const links = event.currentTarget.querySelectorAll<HTMLAnchorElement>("a[href]");
      const last = links[links.length - 1];
      if (event.shiftKey && event.target === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && event.target === last) {
        event.preventDefault();
        first?.focus();
      }
    }}>
      <div className="sidebar-head" ref={head}>
        {!collapsed && <span>{groups[0].label}</span>}
        {onToggle ? <IconButton className="sidebar-toggle" label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          variant="text" aria-controls="catalog-navigation" aria-expanded={!collapsed} onClick={onToggle}>
          <ToggleIcon aria-hidden="true" />
        </IconButton> :
          <IconButton label="Close menu" variant="text" onClick={onClose}><X aria-hidden="true" /></IconButton>}
      </div>
      <nav ref={nav} aria-label="Workspace navigation" className="sidebar-links">
        {groups.map(({ label, entries }, index) => <div key={label} className="nav-group">
          {!collapsed && index > 0 && <p>{label}</p>}
          {entries.filter(entry => (entry.roles ? entry.roles.includes(user.role) : entry.page !== "studio" || user.role !== "viewer")
            && (!entry.needs || status?.[entry.needs])).map(({ page, label: name, Icon }) => {
            const isDatasets = page === "datasets";
            const current = route.page === page && (collapsed || !isDatasets || !route.parts[1]);
            const issues = page === "issues" && openIssues > 0;
            const description = issues ? `Issues (${openIssues} open)` : name;
            return <div key={page}>
              <Link path={page} className={route.page === page ? "nav-link active" : "nav-link"}
                aria-current={current ? "page" : undefined} onClick={navigate} {...describe(page, description)}>
                <Icon aria-hidden="true" />
                {!collapsed && <span className="nav-label">{name}</span>}
                {issues && (collapsed ? <span className="issue-dot" aria-hidden="true" /> : <Badge tone="warning">{openIssues}</Badge>)}
                {collapsed && hint === page && <SidebarHint label={description} />}
              </Link>
              {isDatasets && !collapsed && <DatasetShortcuts onNavigate={navigate} />}
            </div>;
          })}
        </div>)}
      </nav>
      <footer className="sidebar-footer">
        <button type="button" className="model-button" aria-haspopup="dialog"
          title={collapsed ? undefined : "Choose what your own requests run on"}
          onClick={() => { setHint(""); setChoosing(true); }} {...describe("status", "Model " + modelName)}>
          <span className={status?.llm?.configured ? "status-dot on" : "status-dot"} aria-hidden="true" />
          {!collapsed && <><span>Model</span><span className="model-name">{modelName}</span></>}
          {collapsed && hint === "status" && <SidebarHint label={"Model " + modelName} />}
        </button>
      </footer>
    </aside>
    {choosing && <ChatModelDialog returned={returned} onClose={() => { setChoosing(false); setReturned(null); }} />}
  </>;
}
