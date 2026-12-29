import {
  createContext, useContext, useId, useLayoutEffect, useRef, useState, type ComponentPropsWithoutRef, type ComponentType, type ReactNode, type SVGProps,
} from "react";
import { ArrowLeft, Check, ChevronDown, ChevronRight, Copy } from "./icons";

type DivProps = ComponentPropsWithoutRef<"div">;
type SectionProps = ComponentPropsWithoutRef<"section">;
type ButtonProps = ComponentPropsWithoutRef<"button"> & {
  variant?: "default" | "primary" | "text" | "danger";
  size?: "small";
};

const classes = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(" ");

export function Button({ variant = "default", size, className, type = "button", ...props }: ButtonProps) {
  return <button {...props} type={type} className={classes("button", variant, size, className)} />;
}

export function IconButton({ label, children, ...props }: ButtonProps & { label: string }) {
  return <Button {...props} className={classes("icon-button", props.className)} aria-label={label} title={props.title || label}>
    {children}
  </Button>;
}

export const href = (path: string) => "#/" + path;
/** A page may carry its origin into local links. Shell links outside this scope start fresh. */
export const PageNavigation = createContext<{
  path: (path: string) => string;
  breadcrumbs?: (title: ReactNode) => ReactNode;
}>({ path: path => path });

export function Link({ path, href: url, origin, primary, variant, size, className, onClick, ...props }:
  ComponentPropsWithoutRef<"a"> & { path?: string; origin?: string; primary?: boolean; variant?: "default" | "primary"; size?: "small" }) {
  const buttonVariant = primary ? "primary" : variant;
  const navigation = useContext(PageNavigation);
  return <a {...props} href={path === undefined ? url : href(navigation.path(path))}
    className={classes(buttonVariant && "button", buttonVariant, size, className)}
    onClick={event => {
      if (origin && isPlainClick(event)) history.replaceState(history.state, "", href(navigation.path(origin)));
      onClick?.(event);
    }} />;
}

export function isPlainClick(event: React.MouseEvent<HTMLAnchorElement>) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && !event.defaultPrevented;
}

export type Tone = "neutral" | "success" | "warning" | "danger" | "draft";
const statusTones: Record<string, Tone> = {
  ok: "success", accepted: "success", approved: "success", certified: "success", ready: "success",
  published: "success", passed: "success", pass: "success", resolved: "success", fully_modeled: "success",
  warn: "warning", warning: "warning", needs_attention: "warning", stale: "warning", deferred: "warning", inconclusive: "warning", awaiting_review: "warning",
  unreviewed: "warning",
  err: "danger", error: "danger", conflict: "danger", fail: "danger", failed: "danger", failing: "danger", rejected: "danger", repair_required: "danger",
  pending: "draft", draft: "draft", staged: "draft", open: "draft", analyzing: "draft", validating: "draft",
};
export function statusTone(status?: string): Tone {
  return statusTones[status?.toLowerCase().replaceAll(" ", "_") ?? ""] || "neutral";
}

export function Badge({ kind, tone = statusTone(kind), className, ...props }: ComponentPropsWithoutRef<"span"> & { kind?: string; tone?: Tone }) {
  return <span {...props} className={classes("badge", tone, className)} />;
}

export function Card({ as: Tag = "section", className, ...props }: SectionProps & { as?: "section" | "article" | "div" }) {
  return <Tag {...props} className={classes("card", className)} />;
}

export function ListRow({ className, ...props }: DivProps) {
  return <div {...props} className={classes("list-row", className)} />;
}

type IconType = ComponentType<SVGProps<SVGSVGElement>>;

/** One figure with what it counts. `path` makes the tile a link to where the figure is worked on. */
export function StatTile({ icon: Icon, value, label, hint, path, tone }: {
  icon: IconType; value: ReactNode; label: ReactNode; hint?: ReactNode; path?: string; tone?: Tone;
}) {
  const body = <><span className="stat-icon"><Icon aria-hidden="true" /></span>
    <span className="stat-text"><strong className="stat-value">{value}</strong><span className="stat-label">{label}</span>
      {hint && <span className="stat-hint">{hint}</span>}</span></>;
  return path === undefined ? <div className={classes("stat-tile", tone)}>{body}</div>
    : <Link path={path} className={classes("stat-tile", tone)}>{body}</Link>;
}

/** A link shown as a card: where it leads and, in one line, what is there. */
export function LinkCard({ icon: Icon, title, children, path }: { icon: IconType; title: ReactNode; children?: ReactNode; path: string }) {
  return <Link path={path} className="link-card"><span className="link-card-icon"><Icon aria-hidden="true" /></span>
    <span className="link-card-text"><strong>{title}</strong>{children && <span>{children}</span>}</span></Link>;
}

/** A person's initials: "j.doe" is JD. */
export function Avatar({ name }: { name: string }) {
  const parts = name.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  return <span className="avatar" aria-hidden="true">{(parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2))}</span>;
}

export function Metric({ label, children }: { label: ReactNode; children: ReactNode }) {
  return <div className="metric"><strong>{children}</strong><span>{label}</span></div>;
}

export function Page({ width, className, ...props }: DivProps & { width?: "wide" | "full" }) {
  return <div {...props} className={classes("page", width, className)} />;
}

export function PageHeader({ title, meta, actions, back, heading: Heading = "h1", className }: {
  title: ReactNode; meta?: ReactNode; actions?: ReactNode; back?: ReactNode; heading?: "h1" | "h2"; className?: string;
}) {
  const { breadcrumbs } = useContext(PageNavigation);
  return <header className={classes("page-header", className)}>
    {Heading === "h1" && breadcrumbs ? breadcrumbs(title) :
      back && <div className="page-back"><ArrowLeft aria-hidden="true" />{back}</div>}
    <div className="page-heading">
      <div className="page-title"><Heading>{title}</Heading>{meta && <div className="page-meta">{meta}</div>}</div>
      {actions && <div className="cluster page-actions">{actions}</div>}
    </div>
  </header>;
}

export function Tabs({ tabs, active, onChange, label, segmented }: {
  tabs: string[]; active: string; onChange: (tab: string) => void; label?: string; segmented?: boolean;
}) {
  return <div className={classes("tabs", segmented && "segmented")} role="group" aria-label={label}>
    {tabs.map(tab => <button type="button" key={tab} className="tab" aria-pressed={tab === active}
      onClick={() => onChange(tab)}>{tab}</button>)}
  </div>;
}

export function TabNav({ children, className, ...props }: ComponentPropsWithoutRef<"nav">) {
  const ref = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const nav = ref.current!;
    const current = nav.querySelector<HTMLElement>('[aria-current="page"]');
    if (!current) return;
    const left = current.offsetLeft;
    const right = left + current.offsetWidth;
    if (left < nav.scrollLeft) nav.scrollLeft = left;
    else if (right > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = right - nav.clientWidth;
  }, [children]);
  return <nav {...props} ref={ref} className={classes("tabs", className)}>{children}</nav>;
}

export function DataTable({ dense, editable, tall, className, children, ...props }:
  ComponentPropsWithoutRef<"table"> & { dense?: boolean; editable?: boolean; tall?: boolean }) {
  return <div className={classes("table-scroll", tall && "tall")} tabIndex={0} role="region"
    aria-label={props["aria-label"] ? props["aria-label"] + " scroll area" : "Table scroll area"}>
    <table {...props} className={classes("data-table", dense && "dense", editable && "editable", className)}>{children}</table>
  </div>;
}

export function Disclosure({ title, actions, children, open = false, keepMounted = false, className, onToggle }: {
  title: ReactNode; actions?: ReactNode; children: ReactNode; open?: boolean; keepMounted?: boolean; className?: string;
  onToggle?: (open: boolean) => void;
}) {
  const [expanded, setExpanded] = useState(open);
  const id = useId();
  const Icon = expanded ? ChevronDown : ChevronRight;
  return <div className={classes("disclosure", className)}>
    <Button variant="text" className="disclosure-toggle" aria-expanded={expanded} aria-controls={id}
      onClick={() => { setExpanded(!expanded); onToggle?.(!expanded); }}><Icon aria-hidden="true" />{title}</Button>
    {actions}
    <div id={id} className="disclosure-body" hidden={!expanded}>{(expanded || keepMounted) && children}</div>
  </div>;
}

/** Copies text to the clipboard and confirms for a moment. */
export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); }
    catch { setDone(false); }
  };
  return <Button variant="text" size="small" className="copy-button" onClick={copy} aria-label={done ? "Copied" : label}>
    {done ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}{done ? "Copied" : "Copy"}</Button>;
}

export function Field({ label, hint, children, className, ...props }:
  Omit<ComponentPropsWithoutRef<"label">, "children"> & { label?: ReactNode; hint?: ReactNode; children: ReactNode | ((hintId: string) => ReactNode) }) {
  const hintId = useId();
  return <div className={classes("field", className)}>
    <label {...props}>{label}{typeof children === "function" ? children(hintId) : children}</label>
    {hint && <small id={hintId} className="muted">{hint}</small>}
  </div>;
}

export function Toolbar({ className, ...props }: DivProps) {
  return <div {...props} className={classes("toolbar", className)} />;
}

/** Previous and next over a list served in pages. Hidden while everything fits on one page. */
export function Pager({ offset, total, set, size = 30 }: { offset: number; total: number; set: (n: number) => void; size?: number }) {
  return total > size ? <Toolbar><Button size="small" disabled={!offset} onClick={() => set(Math.max(0, offset - size))}>Previous</Button>
    <span>{offset + 1}–{Math.min(total, offset + size)} of {total.toLocaleString()}</span>
    <Button size="small" disabled={offset + size >= total} onClick={() => set(offset + size)}>Next</Button></Toolbar> : null;
}

export function SaveBar({ message, children, className, ...props }: DivProps & { message?: ReactNode }) {
  return <div {...props} className={classes("save-bar", className)}>
    {message && <div className="grow">{message}</div>}
    {children}
  </div>;
}

export function Alert({ tone = "warning", className, role, ...props }: DivProps & { tone?: Tone }) {
  return <div {...props} role={role ?? (tone === "danger" ? "alert" : undefined)} className={classes("alert", tone, className)} />;
}

/** Nothing to show: an optional icon and title, a line saying why or what to do, and the action that fills it. */
export function EmptyState({ icon: Icon, title, action, children, className, ...props }:
  Omit<DivProps, "title"> & { icon?: IconType; title?: ReactNode; action?: ReactNode }) {
  return <div {...props} className={classes("empty-state", className)}>
    {Icon && <span className="empty-icon"><Icon aria-hidden="true" /></span>}
    {title && <strong>{title}</strong>}
    {children && <span>{children}</span>}
    {action}
  </div>;
}

export function LoadState({ error, retry, label = "Loading…" }: { error?: string | null; retry?: () => void; label?: string }) {
  if (error) return <Alert tone="danger">{error} {retry && <Button variant="text" onClick={retry}>Retry</Button>}</Alert>;
  return <p className="muted" role="status">{label}</p>;
}

export function Toast({ error, children, action }: { error?: boolean; children: ReactNode; action?: ReactNode }) {
  return <div role={error ? "alert" : "status"} className={classes("toast", error && "err")}>
    {children}{action && <span className="toast-action">{action}</span>}
  </div>;
}
