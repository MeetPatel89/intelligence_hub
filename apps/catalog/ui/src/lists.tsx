// Lists of model elements draw a window of their rows, however many the model has (docs/scale.md, D-10).
import { useState } from "react";
import { Button } from "./ui";

export const LIST_WINDOW = 50;

export type Windowed<T> = {
  visible: T[];              // the rows to draw
  total: number;             // every row there is
  matching: number;          // rows the filter text matches
  text: string;
  setText: (text: string) => void;
  more: boolean;
  showMore: () => void;
};

/**
 * The first rows of a list, more on request, narrowed by text typed into its filter. `words` gives what a row
 * is found by; a `pinned` row (the one selected) is drawn even when it lies beyond the window.
 */
export function useWindow<T>(items: T[], words: (item: T) => (string | null | undefined)[], pinned?: (item: T) => boolean): Windowed<T> {
  const [text, setFilter] = useState("");
  const [shown, setShown] = useState(LIST_WINDOW);
  const needle = text.trim().toLowerCase();
  const matching = needle ? items.filter((item) => words(item).some((word) => word?.toLowerCase().includes(needle))) : items;
  let visible = matching.slice(0, shown);
  const pin = pinned && matching.find(pinned);
  if (pin && !visible.includes(pin)) visible = [...visible, pin];
  return {
    visible, total: items.length, matching: matching.length, text, more: matching.length > visible.length,
    setText: (next) => { setFilter(next); setShown(LIST_WINDOW); },
    showMore: () => setShown((n) => n + LIST_WINDOW),
  };
}

/** The filter of a windowed list. A list that fits in one window has none. */
export function ListFilter({ list, label }: { list: Windowed<any>; label: string }) {
  if (list.total <= LIST_WINDOW) return null;
  return <input type="search" className="list-filter" aria-label={label} placeholder={`${label} among ${list.total.toLocaleString()}`}
    value={list.text} onChange={(e) => list.setText(e.target.value)} />;
}

/** How many of a windowed list's rows are drawn, and a button for the next window. */
export function ListMore({ list, noun }: { list: Windowed<any>; noun: string }) {
  if (list.text && !list.matching) return <p className="muted small" role="status">No {noun} match “{list.text.trim()}”.</p>;
  if (!list.more) return null;
  return <div className="row gap small list-more">
    <span className="muted" role="status">Showing {list.visible.length.toLocaleString()} of {list.matching.toLocaleString()} {noun}</span>
    <Button size="small" onClick={list.showMore}>Show more</Button>
  </div>;
}
