import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button, IconButton } from "../ui";
import { ArrowDown, ArrowUp, CircleAlert, Sparkles, Square } from "../ui/icons";

export { RichText } from "./RichText";

const classes = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(" ");
const NEAR_END = 80;

/** A scrolling conversation. It follows new content only while the reader is at the end; otherwise it offers
 * "Jump to latest". Change `sent` when the person sends something: their own message always comes into view. */
export function Thread({ role = "log", label, busy, compact, sent, children }: {
  role?: "log" | "region"; label: string; busy?: boolean; compact?: boolean; sent?: number; children: ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const column = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [atEnd, setAtEnd] = useState(true);
  const toEnd = () => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  };
  const measure = () => {
    const el = scroller.current;
    if (!el || !el.clientHeight) return; // hidden: keep the last known position
    pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_END;
    setAtEnd(pinned.current);
  };

  useLayoutEffect(() => {
    pinned.current = true;
    toEnd();
  }, [sent]);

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
export function Composer({ id, className, value, onChange, onSubmit, onStop, busy, disabled, label, placeholder, sendLabel = "Send", options }: {
  id?: string; className?: string; value: string; onChange: (value: string) => void; onSubmit: () => void; onStop?: () => void;
  busy?: boolean; disabled?: boolean; label: string; placeholder?: string; sendLabel?: string; options?: ReactNode;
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
    onSubmit={event => { event.preventDefault(); submit(); }}
    onClick={event => { if (event.target === event.currentTarget) input.current?.focus(); }}>
    <textarea ref={input} id={id} className="chat-input" rows={1} value={value} aria-label={label} placeholder={placeholder}
      onChange={event => onChange(event.target.value)}
      onKeyDown={event => {
        if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
        event.preventDefault();
        submit();
      }} />
    <div className="chat-composer-bar">
      {options && <div className="chat-options">{options}</div>}
      <IconButton className="chat-send" variant="primary" label={busy ? "Stop" : sendLabel} type={busy ? "button" : "submit"}
        disabled={!busy && !ready} onClick={busy ? onStop : undefined}>
        {busy ? <Square aria-hidden="true" /> : <ArrowUp aria-hidden="true" />}
      </IconButton>
    </div>
  </form>;
}
