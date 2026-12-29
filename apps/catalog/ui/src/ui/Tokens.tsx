import { useState, type KeyboardEvent, type ReactNode } from "react";
import { IconButton } from "./index";
import { X } from "./icons";

type Option = { value: string; label: string };

/** A short list picked as chips: key fields, answer columns, synonyms.
 *
 * Add from a native select (`options`) or by typing (`free`: Enter or comma adds). With `orderable`, drag a chip or
 * focus it and press Alt+←/→ to move it; the order is the value's order. */
export function Tokens({ label, values, onChange, options, free, orderable, placeholder, renderLabel, disabled }: {
  label: string; values: string[]; onChange: (values: string[]) => void; options?: Option[]; free?: boolean;
  orderable?: boolean; placeholder?: string; renderLabel?: (value: string) => ReactNode; disabled?: boolean;
}) {
  const [text, setText] = useState("");
  const [dragged, setDragged] = useState<number | null>(null);
  const name = (value: string) => renderLabel?.(value) ?? options?.find(o => o.value === value)?.label ?? value;
  const plain = (value: string) => options?.find(o => o.value === value)?.label ?? value;
  const add = (...added: string[]) => {
    const next = [...values];
    for (const v of added.map(a => a.trim())) if (v && !next.includes(v)) next.push(v);
    if (next.length !== values.length) onChange(next);
  };
  const move = (from: number, to: number) => {
    if (to < 0 || to >= values.length || from === to) return;
    const next = [...values];
    next.splice(to, 0, next.splice(from, 1)[0]);
    onChange(next);
  };
  const onChipKey = (event: KeyboardEvent<HTMLSpanElement>, i: number) => {
    if (!orderable || !event.altKey || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    const to = i + (event.key === "ArrowLeft" ? -1 : 1);
    move(i, to);
    requestAnimationFrame(() => (event.currentTarget.parentElement?.parentElement?.children[to] as HTMLElement | undefined)
      ?.querySelector<HTMLElement>(".token-label")?.focus());
  };
  const remaining = (options || []).filter(o => !values.includes(o.value));
  return <div className="tokens" role="group" aria-label={label}>
    <ul className="token-list">
      {values.map((value, i) => <li key={value} className={dragged === i ? "token dragging" : "token"} draggable={orderable && !disabled}
        onDragStart={event => { setDragged(i); event.dataTransfer.effectAllowed = "move"; }}
        onDragOver={event => { if (dragged !== null) event.preventDefault(); }}
        onDrop={event => { event.preventDefault(); if (dragged !== null) move(dragged, i); setDragged(null); }}
        onDragEnd={() => setDragged(null)}>
        {orderable && <span className="token-position" aria-hidden="true">{i + 1}</span>}
        <span className="token-label" tabIndex={orderable ? 0 : undefined} onKeyDown={event => onChipKey(event, i)}
          aria-label={orderable ? `${plain(value)}, ${i + 1} of ${values.length}. Alt and arrow keys move it.` : undefined}>{name(value)}</span>
        {!disabled && <IconButton variant="text" size="small" label={`Remove ${plain(value)}`}
          onClick={() => onChange(values.filter(v => v !== value))}><X aria-hidden="true" /></IconButton>}
      </li>)}
    </ul>
    {!disabled && options && remaining.length > 0 && <select className="token-add" aria-label={`Add to ${label.toLowerCase()}`} value=""
      onChange={event => add(event.target.value)}>
      <option value="">{placeholder || "Add…"}</option>
      {remaining.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>}
    {!disabled && free && <input className="token-add" aria-label={`Add to ${label.toLowerCase()}`} value={text} placeholder={placeholder || "Add…"}
      onChange={event => {
        const parts = event.target.value.split(",");
        if (parts.length > 1) { add(...parts.slice(0, -1)); setText(parts[parts.length - 1]); } else setText(event.target.value);
      }}
      onKeyDown={event => {
        if (event.key === "Enter") { event.preventDefault(); add(text); setText(""); }
        else if (event.key === "Backspace" && !text && values.length) onChange(values.slice(0, -1));
      }}
      onBlur={() => { add(text); setText(""); }} />}
  </div>;
}
