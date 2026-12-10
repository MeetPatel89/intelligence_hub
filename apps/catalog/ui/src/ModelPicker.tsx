import { useState } from "react";
import { useModelSearch, type SearchHit } from "./search";

export type PickerOption = { value: string; label: string };

/**
 * Choose model elements from a list the server searches, for lists that grow with the model (every field of a
 * domain). The list shows what is chosen, then the first matches of the text typed above it.
 */
export function ModelPicker({ label, value, onChange, kinds, domain, empty, option, chosenLabel, multiple = false, required, limit = 30, describedBy }: {
  label: string;
  value: string | string[];
  onChange: (next: any) => void;
  kinds: string;
  domain?: string | null;
  empty?: string;                                  // the label of "nothing chosen", for a single choice
  option?: (hit: SearchHit) => PickerOption;       // the value stored for a match; its reference by default
  chosenLabel?: (value: string) => string;         // the label of a chosen value that is not among the matches
  multiple?: boolean;
  required?: boolean;
  limit?: number;
  describedBy?: string;
}) {
  const [text, setText] = useState("");
  const { hits, more, loading } = useModelSearch(text, { kinds, domain, limit });
  const chosen = (Array.isArray(value) ? value : value ? [value] : []);
  const found = hits.map(option || ((hit) => ({ value: hit.ref, label: hit.label })));
  const options = [
    ...chosen.map((v) => found.find((o) => o.value === v) || { value: v, label: chosenLabel?.(v) || v }),
    ...found.filter((o) => !chosen.includes(o.value)),
  ];
  return <div className="picker">
    <input type="search" aria-label={`Find ${label.toLowerCase()}`} placeholder="Type to find…" value={text}
      onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && e.preventDefault()} />
    {multiple
      ? <select aria-label={label} aria-describedby={describedBy} multiple size={6} required={required} value={chosen}
          onChange={(e) => onChange(Array.from(e.target.selectedOptions, (o) => o.value))}>
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      : <select aria-label={label} aria-describedby={describedBy} required={required} value={chosen[0] || ""} onChange={(e) => onChange(e.target.value)}>
          {empty !== undefined && <option value="">{empty}</option>}
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>}
    <small className="muted" role="status">{loading ? "Searching…" : more ? `Showing the first ${found.length} matches. Type to narrow the list.` : ""}</small>
  </div>;
}
