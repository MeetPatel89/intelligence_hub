import { useEffect, useState } from "react";
import { useModelSearch, type SearchHit } from "./search";

export type PickerOption = { value: string; label: string };

/** A dataset or a value mapping is stored by its name. */
export const nameOption = (hit: SearchHit): PickerOption => ({ value: hit.ref.slice(hit.ref.indexOf(":") + 1), label: hit.label });

/**
 * Choose model elements from a list the server searches, for lists that grow with the model (the datasets or
 * fields of a domain). The list holds what is chosen, then the first matches. While everything fits it is a
 * plain select; once the server says there is more, a box above it narrows the list by name.
 */
export function ModelPicker({ label, value, onChange, kinds, domain, prefer, empty, option, chosenLabel, exclude, multiple = false,
    required, disabled, limit = 30, describedBy, focus, cs }: {
  label: string;
  value: string | string[];
  onChange: (next: any) => void;
  kinds: string;
  domain?: string | null;
  prefer?: string | null;                          // the domain whose elements are listed first
  empty?: string;                                  // the label of "nothing chosen", for a single choice
  option?: (hit: SearchHit) => PickerOption;       // the value stored for a match; its reference by default
  chosenLabel?: (value: string) => string;         // the label of a chosen value that is not among the matches
  exclude?: string[];                              // values never offered
  multiple?: boolean;
  required?: boolean;
  disabled?: boolean;
  limit?: number;
  describedBy?: string;
  focus?: boolean;                                 // the control a dialog focuses when it opens
  cs?: string | null;                              // the model searched, when it is not the one on screen: null is what is published
}) {
  const [text, setText] = useState("");
  const { hits, more, loading } = useModelSearch(text, { kinds, domain, prefer, limit, cs });
  const [long, setLong] = useState(false);
  useEffect(() => {
    if (more && !text) setLong(true);
  }, [more, text]);
  const chosen = (Array.isArray(value) ? value : value ? [value] : []);
  const found = hits.map(option || ((hit) => ({ value: hit.ref, label: hit.label }))).filter((o) => !exclude?.includes(o.value));
  const options = [
    ...chosen.map((v) => found.find((o) => o.value === v) || { value: v, label: chosenLabel?.(v) || v }),
    ...found.filter((o) => !chosen.includes(o.value)),
  ];
  const common = { "aria-label": label, "aria-describedby": describedBy, required, disabled, "data-dialog-focus": focus && !long ? true : undefined };
  return <div className="picker">
    {(long || text) && <input type="search" aria-label={`Find ${label.toLowerCase()}`} placeholder="Type to find…" value={text} disabled={disabled}
      data-dialog-focus={focus ? true : undefined}
      onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && e.preventDefault()} />}
    {multiple
      ? <select {...common} multiple size={6} value={chosen} onChange={(e) => onChange(Array.from(e.target.selectedOptions, (o) => o.value))}>
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      : <select {...common} value={chosen[0] || ""} onChange={(e) => onChange(e.target.value)}>
          {empty !== undefined && <option value="">{empty}</option>}
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>}
    {(long || text) && <small className="muted" role="status">
      {loading ? "Searching…" : more ? `Showing the first ${found.length} matches. Type to narrow the list.` : ""}</small>}
  </div>;
}
