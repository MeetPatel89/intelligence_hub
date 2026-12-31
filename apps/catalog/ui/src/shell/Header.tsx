import { type ComponentPropsWithoutRef, type ReactNode } from "react";
import { api } from "../api";
import { ROLE_LABEL } from "../components";
import { useApp, useLoad, usePaged } from "../state";
import { Avatar, Badge, Button, IconButton, Link } from "../ui";
import { useDialogs } from "../ui/Dialog";
import { ChevronDown, Menu, MessageSquare, Moon, Plus, Sun } from "../ui/icons";
import { useTheme } from "../theme";
import { Brand } from "./Brand";
import { Search } from "./Search";

/** A dropdown of the header, drawn as one control: what it is called, what is chosen and an arrow. The browser's own
 * select lies unseen over all of it, so a click anywhere opens the list, the list lines up with the control and the
 * focus ring goes round the whole. */
function Switcher({ name, lead, shown, className, children, ...select }: ComponentPropsWithoutRef<"select"> & {
  name: string; lead?: ReactNode; shown: string;
}) {
  return <div className={className ? `switcher ${className}` : "switcher"}>
    {lead ?? <span className="switcher-name" aria-hidden="true">{name}</span>}
    <span className="switcher-value" aria-hidden="true">{shown}</span>
    <ChevronDown aria-hidden="true" />
    <select aria-label={name} title={shown} {...select}>{children}</select>
  </div>;
}

export function Header({ navigationOpen, onToggleNavigation }: {
  navigationOpen: boolean; onToggleNavigation: () => void;
}) {
  const { user, setUser, users, csId, setCsId, status, go, model, domain, setDomain, createDomain, toast,
    rightTab, setRightTab, openAssistant } = useApp();
  const { prompt } = useDialogs();
  const [theme, toggleTheme] = useTheme();
  // The newest open change sets. The active one is offered even when it is older than those.
  const open = usePaged("/api/changesets?status=open&limit=200", [csId]).items;
  const [older] = useLoad(() => csId && !open.some((c: any) => c.id === csId)
    ? api.get(`/api/changesets/${csId}?full=false`).then((r) => r.change_set, () => null) : Promise.resolve(null), [csId, open.length]);
  const count = (c: any) => (c.counts?.pending || 0) + (c.counts?.conflict || 0);
  const active = open.find((c: any) => c.id === csId) || (older?.id === csId ? older : undefined);
  const domains: any[] = model ? Object.values(model.elements.domain) : [];
  const domainLabel = (d: any) => d.label + (model.drafted.includes(`domain:${d.name}`) ? " (draft)" : "");
  const chosen = domains.find(d => d.name === domain);

  const newChangeSet = async () => {
    const title = await prompt({ title: "New change set", label: "Change set title", action: "Create" });
    if (title === null) return;
    try {
      const cs = await api.post("/api/changesets", { title });
      setCsId(cs.id);
    } catch (error: any) {
      toast(error.message, "err");
    }
  };
  const pickDomain = async (id: string) => {
    if (id !== "__new__") {
      setDomain(id);
      go("home");
    } else if (await createDomain()) {
      go("domain");
    }
  };

  return <header className="shell-header">
    <IconButton id="navigation-toggle" className="navigation-toggle" label="Menu"
      aria-controls="catalog-navigation" aria-expanded={navigationOpen} onClick={onToggleNavigation}>
      <Menu aria-hidden="true" />
    </IconButton>
    <Brand />
    <Switcher name="Domain" className="domain-control" shown={chosen ? domainLabel(chosen) : "…"}
      value={domain} onChange={event => pickDomain(event.target.value)}>
      {domains.length === 0 && <option value="">…</option>}
      {domains.map(d => <option key={d.name} value={d.name}>{domainLabel(d)}</option>)}
      {model && user.role !== "viewer" && <option value="__new__">+ New domain…</option>}
    </Switcher>
    <div className={`change-set-control ${csId ? "draft" : ""}`}>
      <Switcher name="Change set" shown={active ? `${active.id}: ${active.title}` : csId || `none (published v${status?.version})`}
        value={csId || ""} onChange={event => setCsId(event.target.value || null)}>
        <option value="">— published v{status?.version} (edits start a new one) —</option>
        {csId && !active && <option value={csId}>{csId}</option>}
        {active && !open.includes(active) && <option value={active.id}>{active.id}: {active.title} ({count(active)} to review)</option>}
        {open.map((c: any) => <option key={c.id} value={c.id}>{c.id}: {c.title} ({count(c)} to review)</option>)}
      </Switcher>
      {csId && <>
        {active && <Badge tone="draft" title={`${count(active)} to review`} aria-label={`${count(active)} to review`}>{count(active)}</Badge>}
        <Link path={`changesets/${csId}`} variant="default" size="small">Review</Link>
      </>}
      <IconButton label="New change set" size="small" onClick={newChangeSet}><Plus aria-hidden="true" /></IconButton>
    </div>
    <Search />
    <div className="persona-control">
      {user.role !== "viewer" && <Button id="assistant-toggle" aria-controls="catalog-side-panel" aria-expanded={rightTab !== "hidden"}
        onClick={() => rightTab === "assistant" ? setRightTab("hidden") : openAssistant()}>
        <MessageSquare aria-hidden="true" />Assistant
      </Button>}
      {user.role === "viewer" && <Badge tone="warning" title="Viewers can ask questions and report issues; they cannot change the model">read-only</Badge>}
      <IconButton id="theme-toggle" label={theme === "dark" ? "Use the light theme" : "Use the dark theme"} onClick={toggleTheme}>
        {theme === "dark" ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
      </IconButton>
      <Switcher name="Persona" className="persona" lead={<Avatar name={user.name} />} shown={`${user.name} — ${ROLE_LABEL[user.role]}`}
        disabled={!!status.identity} title="Switch persona to see role-based behavior" value={user.name}
        onChange={event => setUser(users.find(u => u.name === event.target.value)!)}>
        {users.map(u => <option key={u.name} value={u.name}>{u.name} — {ROLE_LABEL[u.role]}</option>)}
      </Switcher>
    </div>
  </header>;
}
