import { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button, IconButton, Link, PageNavigation } from "../ui";
import { ArrowDown, ArrowUp, CircleAlert, PanelLeftClose, PanelLeftOpen, Search, Sparkles, Square, SquarePen } from "../ui/icons";

export { RichText } from "./RichText";

const classes = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(" ");
const NEAR_END = 80;

type Rail = { id: string; shown: boolean; toggle: () => void; close: () => void };
const RailContext = createContext<Rail | null>(null);
/** The history beside the conversation this is drawn in, or null where the page has none. */
export const useChatRail = () => useContext(RailContext);

/** The width of the page itself, in pixels, under which the history is a drawer over the conversation. It is the
 * page's width and not the window's, so a page narrowed by the side panel folds its history the same way. */
const NARROW = 880;
const STOPS = 'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';
const kept = (key?: string) => { try { return key ? localStorage.getItem(key) : null; } catch { return null; } };
const keep = (key: string | undefined, value: string) => { try { if (key) localStorage.setItem(key, value); } catch { /* For this visit only. */ } };

/** A conversation page: the conversation, with the list of earlier ones in a rail beside it. `ChatHeader`
 * holds the button that folds the rail, and a wide page remembers that under `remember`. On a narrow page the
 * rail is a drawer: it starts closed, takes the keyboard while it is open, and Escape or a click beside it
 * closes it. Without `rail` this is the conversation alone. */
export function ChatLayout({ rail, label = "Conversations", remember, children }: {
  rail?: ReactNode; label?: string; remember?: string; children: ReactNode;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const side = useRef<HTMLElement>(null);
  const id = useId();
  const [narrow, setNarrow] = useState(false);
  const [folded, setFolded] = useState(() => kept(remember) === "folded");
  const [drawer, setDrawer] = useState(false);
  useLayoutEffect(() => {
    const el = frame.current!;
    const measure = () => { if (el.clientWidth) setNarrow(el.clientWidth < NARROW); }; // zero while hidden
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  // A drawer always starts closed, and never changes what a wide page remembers.
  useEffect(() => setDrawer(false), [narrow]);
  const open = narrow && drawer;
  useEffect(() => {
    if (open) side.current?.querySelector<HTMLElement>(STOPS)?.focus();
  }, [open]);
  const shown = !!rail && (narrow ? drawer : !folded);
  const toggle = () => {
    if (narrow) return setDrawer(now => !now);
    keep(remember, folded ? "shown" : "folded");
    setFolded(!folded);
  };
  const close = () => {
    if (!open) return;
    setDrawer(false);
    frame.current?.querySelector<HTMLElement>(".chat-rail-toggle")?.focus();
  };

  return <RailContext.Provider value={rail ? { id, shown, toggle, close } : null}>
    <div ref={frame} className={classes("chat-layout", narrow && "drawer")}>
      {rail && open && <div className="chat-scrim" onClick={close} />}
      {rail && <nav ref={side} id={id} className="chat-rail" aria-label={label} hidden={!shown} onKeyDown={event => {
        if (!open) return;
        if (event.key === "Escape") return close();
        if (event.key !== "Tab") return;
        const stops = [...event.currentTarget.querySelectorAll<HTMLElement>(STOPS)];
        const first = stops[0], last = stops[stops.length - 1];
        if (event.shiftKey && event.target === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && event.target === last) {
          event.preventDefault();
          first.focus();
        }
      }}>{rail}</nav>}
      <div className="chat-main">{children}</div>
    </div>
  </RailContext.Provider>;
}

/** The line above a conversation: the button that folds the history, what the conversation is called, and its
 * actions. `alone` is drawn only while the history is out of sight, for what the rail otherwise offers. A page
 * opened from another keeps that page's trail above the line, as a page header does. */
export function ChatHeader({ title, actions, alone }: { title: string; actions?: ReactNode; alone?: ReactNode }) {
  const rail = useChatRail();
  const { breadcrumbs } = useContext(PageNavigation);
  const Icon = rail?.shown ? PanelLeftClose : PanelLeftOpen;
  return <header className="chat-header">
    {breadcrumbs?.(title)}
    <div className="chat-header-line">
      {rail && <IconButton className="chat-rail-toggle" variant="text" label={rail.shown ? "Hide conversations" : "Show conversations"}
        aria-controls={rail.id} aria-expanded={rail.shown} onClick={rail.toggle}><Icon aria-hidden="true" /></IconButton>}
      <h1 className="chat-title" title={title}>{title}</h1>
      {(actions || alone) && <div className="chat-header-actions">{!rail?.shown && alone}{actions}</div>}
    </div>
  </header>;
}

export type ConversationEntry = { id: string; title: string; updated_at: string };
const DAY = 86_400_000;
const WHEN = ["Today", "Yesterday", "Previous 7 days", "Older"] as const;

/** The heading a conversation is listed under, from when it was last added to. */
export function recency(at: string, now = new Date()): (typeof WHEN)[number] {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const time = new Date(at).getTime();
  return time >= today ? "Today" : time >= today - DAY ? "Yesterday" : time >= today - 7 * DAY ? "Previous 7 days" : "Older";
}

/** What the rail of a conversation page holds: a new chat, a search of the earlier ones, and those as links, the
 * latest first under the day they were last added to. `items` come in that order. `actions` draws a
 * conversation's own controls beside its link, `more` offers the page after the ones listed, and `note` is a
 * line under them all, such as how long a conversation is kept. */
export function ConversationList({ items, current, path, query, onQuery, onNew, actions, loading, more, onMore, note }: {
  items: ConversationEntry[]; current?: string; path: (id: string) => string; query: string; onQuery: (text: string) => void;
  onNew: () => void; actions?: (item: ConversationEntry) => ReactNode; loading?: boolean; more?: boolean; onMore?: () => void;
  note?: ReactNode;
}) {
  const rail = useChatRail();
  const id = useId();
  const now = new Date();
  const groups = WHEN.map(name => ({ name, items: items.filter(item => recency(item.updated_at, now) === name) })).filter(group => group.items.length);
  return <>
    <Button className="chat-new" onClick={() => { rail?.close(); onNew(); }}><SquarePen aria-hidden="true" />New chat</Button>
    <label className="chat-search"><Search aria-hidden="true" />
      <input type="search" value={query} aria-label="Search conversations" placeholder="Search conversations" onChange={event => onQuery(event.target.value)} />
    </label>
    <div className="chat-history">
      {groups.map((group, index) => <div key={group.name} className="chat-group">
        <p id={`${id}-${index}`}>{group.name}</p>
        <ul aria-labelledby={`${id}-${index}`}>
          {group.items.map(item => <li key={item.id} className={classes("chat-item", item.id === current && "current")}>
            <Link path={path(item.id)} title={item.title} aria-current={item.id === current ? "page" : undefined}
              onClick={() => rail?.close()}>{item.title || "Untitled conversation"}</Link>
            {actions?.(item)}
          </li>)}
        </ul>
      </div>)}
      {!items.length && <p className="chat-history-empty muted small" role="status">{loading ? "Loading…"
        : query.trim() ? "No conversation has a question with this text." : "The questions you ask are kept here, so you can come back to them."}</p>}
      {more && <Button className="chat-history-more" variant="text" size="small" disabled={loading} onClick={onMore}>Show more</Button>}
      {note && <p className="chat-history-note muted">{note}</p>}
    </div>
  </>;
}

/** A scrolling conversation. It follows new content only while the reader is at the end; otherwise it offers
 * "Jump to latest". Change `sent` when the person sends something: their own message always comes into view.
 * Change `earlier` when turns are added before the ones shown: the reader stays at the turn they were reading. */
export function Thread({ role = "log", label, busy, compact, sent, earlier, children }: {
  role?: "log" | "region"; label: string; busy?: boolean; compact?: boolean; sent?: number; earlier?: number; children: ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const column = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const fromEnd = useRef(0);
  const added = useRef(earlier);
  const [atEnd, setAtEnd] = useState(true);
  const toEnd = () => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  const measure = () => {
    const el = scroller.current;
    if (!el || !el.clientHeight) return; // hidden: keep the last known position
    fromEnd.current = el.scrollHeight - el.scrollTop;
    pinned.current = fromEnd.current - el.clientHeight < NEAR_END;
    setAtEnd(pinned.current);
  };

  useLayoutEffect(() => {
    pinned.current = true;
    toEnd();
  }, [sent]);
  // What was added is above the view: keeping the distance to the end keeps the same turn in view.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && added.current !== earlier && !pinned.current) el.scrollTop = el.scrollHeight - fromEnd.current;
    added.current = earlier;
  }, [earlier]);

  useEffect(() => {
    const el = scroller.current, content = column.current;
    if (!el || !content) return;
    let height = el.scrollHeight;
    const follow = () => {
      const grew = el.scrollHeight - height;
      height = el.scrollHeight;
      if (pinned.current) {
        // A reply that arrives taller than the view starts at the message it answers; anything else keeps the end in view.
        const last = content.lastElementChild as HTMLElement | null;
        const asked = last?.previousElementSibling as HTMLElement | null;
        const from = asked?.classList.contains("user") ? asked : last;
        if (last && from && grew > el.clientHeight / 2 && last.offsetHeight > el.clientHeight)
          el.scrollTop = from.offsetTop - (content.firstElementChild as HTMLElement).offsetTop;
        else toEnd();
      }
      measure();
    };
    const observer = new ResizeObserver(follow);
    observer.observe(content);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  return <div className={classes("chat-thread-wrap", compact && "compact")}>
    <div ref={scroller} className="chat-thread" role={role} aria-label={label} aria-busy={busy} tabIndex={0} onScroll={measure}>
      <div ref={column} className="chat-column">{children}</div>
    </div>
    {!atEnd && <IconButton className="chat-jump" label="Jump to latest" onClick={() => { pinned.current = true; toEnd(); }}>
      <ArrowDown aria-hidden="true" />
    </IconButton>}
  </div>;
}

export function UserTurn({ children }: { children: ReactNode }) {
  return <div className="chat-turn user"><div className="chat-bubble">{children}</div></div>;
}

/** An agent's turn: a name line, then its content straight on the page. `actions` show on hover or focus
 * unless `pinned`. */
export function AssistantTurn({ label, meta, actions, pinned, busy, children }: {
  label: string; meta?: ReactNode; actions?: ReactNode; pinned?: boolean; busy?: boolean; children: ReactNode;
}) {
  return <div className="chat-turn assistant" aria-busy={busy || undefined}>
    <div className="chat-head">
      <span className="chat-avatar" aria-hidden="true"><Sparkles /></span>
      <b>{label}</b>{meta && <span className="muted">{meta}</span>}
    </div>
    <div className="chat-body">{children}</div>
    {actions && <div className={classes("chat-actions", pinned && "pinned")}>{actions}</div>}
  </div>;
}

/** A failed or stopped run, shown where the reply would have been. */
export function ChatError({ children, onRetry, alert = true }: { children: ReactNode; onRetry?: () => void; alert?: boolean }) {
  return <div className="chat-error" role={alert ? "alert" : undefined}>
    <CircleAlert aria-hidden="true" />
    <span className="grow">{children}</span>
    {onRetry && <Button variant="text" onClick={onRetry}>Retry</Button>}
  </div>;
}

/** What an empty conversation shows: who answers here and how to begin. */
export function Welcome({ title, heading: Heading = "h2", children }: { title: ReactNode; heading?: "h2" | "p"; children?: ReactNode }) {
  return <div className="chat-welcome">
    <span className="chat-avatar large" aria-hidden="true"><Sparkles /></span>
    <Heading className="chat-welcome-title">{title}</Heading>
    {children}
  </div>;
}

/** The message box: grows with its text, Enter sends, Shift+Enter starts a new line. The one round button sends,
 * and stops the run while `busy`. `options` sit beside it. */
export function Composer({ id, className, value, onChange, onSubmit, onStop, busy, disabled, label, describedBy, placeholder, sendLabel = "Send", options }: {
  id?: string; className?: string; value: string; onChange: (value: string) => void; onSubmit: () => void; onStop?: () => void;
  busy?: boolean; disabled?: boolean; label: string; describedBy?: string; placeholder?: string; sendLabel?: string; options?: ReactNode;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const fit = () => {
    const el = input.current;
    if (!el) return;
    el.style.height = "auto";
    if (el.scrollHeight) el.style.height = el.scrollHeight + "px"; // zero while the panel is hidden
  };
  useLayoutEffect(fit, [value]);
  useEffect(() => {
    const el = input.current;
    if (!el) return;
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fit();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const ready = !busy && !disabled && !!value.trim();
  const submit = () => { if (ready) onSubmit(); };

  return <form className={classes("chat-composer", !options && "inline", className)}
    onSubmit={event => { event.preventDefault(); if (busy) onStop?.(); else submit(); }}
    onClick={event => { if (event.target === event.currentTarget) input.current?.focus(); }}>
    <textarea ref={input} id={id} className="chat-input" rows={1} value={value} aria-label={label} aria-describedby={describedBy} placeholder={placeholder}
      onChange={event => onChange(event.target.value)}
      onKeyDown={event => {
        if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
        event.preventDefault();
        submit();
      }} />
    <div className="chat-composer-bar">
      {options && <div className="chat-options">{options}</div>}
      {/* Stop submits too. A button that became the one that sends under its own click would send what is written. */}
      <IconButton className="chat-send" variant="primary" label={busy ? "Stop" : sendLabel} type="submit" disabled={!busy && !ready}>
        {busy ? <Square aria-hidden="true" /> : <ArrowUp aria-hidden="true" />}
      </IconButton>
    </div>
  </form>;
}
