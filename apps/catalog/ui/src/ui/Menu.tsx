import { useEffect, useId, useLayoutEffect, useRef, useState, type ComponentType, type ReactNode, type SVGProps } from "react";
import { createPortal } from "react-dom";
import { Ellipsis } from "./icons";

export type MenuItem = { label: string; onSelect: () => void; icon?: ComponentType<SVGProps<SVGSVGElement>>; danger?: boolean };

const EDGE = 4;

/** A button that opens a short list of actions. The list is drawn over the page at the button, so a scrolling
 * container does not clip it. Choosing an action, Escape, Tab, a click elsewhere or the button scrolling away
 * closes it, and the keyboard returns to the button. Arrow keys, Home and End move through the actions. */
export function Menu({ label, items, className, children }: { label: string; items: MenuItem[]; className?: string; children?: ReactNode }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();
  const close = () => {
    setOpen(false);
    button.current?.focus();
  };

  useLayoutEffect(() => {
    if (!open) return;
    const menu = list.current!, at = button.current!.getBoundingClientRect();
    // Below the button and ending at its right edge; above it where there is no room below.
    const below = at.bottom + EDGE + menu.offsetHeight <= window.innerHeight;
    menu.style.top = (below ? at.bottom + EDGE : Math.max(EDGE, at.top - EDGE - menu.offsetHeight)) + "px";
    menu.style.left = Math.max(EDGE, Math.min(at.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - EDGE)) + "px";
    menu.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const elsewhere = (event: Event) => {
      const target = event.target as Node;
      if (!list.current?.contains(target) && !button.current?.contains(target)) setOpen(false);
    };
    // The list stays where it was drawn: once its button moves, it no longer belongs there.
    const moved = (event: Event) => {
      if (event.target instanceof Node && event.target.contains(button.current)) setOpen(false);
    };
    const resized = () => setOpen(false);
    document.addEventListener("pointerdown", elsewhere, true);
    document.addEventListener("scroll", moved, true);
    window.addEventListener("resize", resized);
    return () => {
      document.removeEventListener("pointerdown", elsewhere, true);
      document.removeEventListener("scroll", moved, true);
      window.removeEventListener("resize", resized);
    };
  }, [open]);

  return <>
    <button ref={button} type="button" className={["button text icon-button small menu-button", className].filter(Boolean).join(" ")}
      aria-label={label} title={label} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => setOpen(!open)}
      onKeyDown={event => {
        if (event.key !== "ArrowDown" || open) return;
        event.preventDefault();
        setOpen(true);
      }}>
      {children ?? <Ellipsis aria-hidden="true" />}
    </button>
    {open && createPortal(<div ref={list} id={id} className="menu" role="menu" aria-label={label}
      onKeyDown={event => {
        const all = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]')];
        const at = all.indexOf(document.activeElement as HTMLElement);
        const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[event.key];
        if (to !== undefined) {
          event.preventDefault();
          all[(to + all.length) % all.length]?.focus();
        } else if (event.key === "Escape") {
          // Only the list closes: whatever it was opened in (a drawer, a dialog) stays.
          event.preventDefault();
          event.stopPropagation();
          close();
        } else if (event.key === "Tab") close();
      }}>
      {items.map(({ label: name, onSelect, icon: Icon, danger }) => <button key={name} type="button" role="menuitem" tabIndex={-1}
        className={danger ? "menu-item danger" : "menu-item"} onClick={() => { close(); onSelect(); }}>
        {Icon && <Icon aria-hidden="true" />}{name}
      </button>)}
    </div>, document.body)}
  </>;
}
