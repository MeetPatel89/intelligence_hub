import { useState, type ReactNode } from "react";
import { Badge, Button, Tabs, Toolbar } from "../../ui";
import { DENSITIES, NodeStatus, type ViewPrefs } from "./shared";

/** The controls above the canvas: find, focus, how much each card shows and the legend. */
export function ModelToolbar({ prefs, setPrefs, children }: {
  prefs: ViewPrefs; setPrefs: (patch: Partial<ViewPrefs>) => void; children?: ReactNode;
}) {
  const active = Object.keys(DENSITIES).find((label) => DENSITIES[label] === prefs.density) || "Keys";
  return <>
    <Toolbar className="model-toolbar">
      {children}
      <span className="model-toolbar-label">Card detail</span>
      <Tabs label="Card detail" tabs={Object.keys(DENSITIES)} active={active} onChange={(tab) => setPrefs({ density: DENSITIES[tab] })} />
      <Button size="small" variant="text" aria-pressed={prefs.legend} aria-controls="model-legend"
        onClick={() => setPrefs({ legend: !prefs.legend })}>Legend</Button>
    </Toolbar>
    {prefs.legend && <div id="model-legend" className="cluster model-legend" aria-label="Model legend" role="group">
      <NodeStatus state="certified" /><NodeStatus state="uncertified" /><NodeStatus state="unreviewed" /><NodeStatus state="stale" /><NodeStatus state="failing" />
      <Badge tone="draft" className="legend-draft">Changed in change set</Badge>
      <Badge className="legend-shared">Shared from another domain</Badge>
      <span>Fork = many · bar = one · circle = unmatched rows kept</span>
      <span>Keys shows each dataset’s ID fields and the fields its relationships match.</span>
      <span>Drag from a field to another dataset’s field to relate them. Double-click a dataset to open it.</span>
    </div>}
  </>;
}

/** Finds datasets and fields on the diagram: Enter goes to the next match, Shift+Enter to the previous one. */
export function FindBox({ count, more, onFind, onStep }: {
  count: number | null; more?: boolean; onFind: (text: string) => void; onStep: (step: 1 | -1) => number | null;
}) {
  const [text, setText] = useState("");
  const [at, setAt] = useState<number | null>(null);
  return <span className="model-find">
    <input type="search" aria-label="Find in diagram" placeholder="Find a dataset or field" value={text}
      onChange={(e) => { setText(e.target.value); setAt(null); onFind(e.target.value); }}
      onKeyDown={(e) => {
        if (e.key === "Enter") { e.preventDefault(); setAt(onStep(e.shiftKey ? -1 : 1)); }
        if (e.key === "Escape" && text) { e.stopPropagation(); setText(""); setAt(null); onFind(""); }
      }} />
    <span className="model-find-count" role="status">
      {count === null ? "" : count === 0 ? "No match" : at === null ? `${count}${more ? "+" : ""} found · Enter to go` : `${at + 1} of ${count}${more ? "+" : ""}`}
    </span>
  </span>;
}

/** Which datasets the diagram shows: one and its neighbours, or everything. */
export function FocusControl({ focusLabel, shown, total, canFocus, onFocus, onShowAll }: {
  focusLabel: string | null; shown: number; total: number; canFocus: boolean; onFocus: () => void; onShowAll: () => void;
}) {
  // While focused, selecting a neighbour and focusing on it walks through the model one step at a time.
  const focusButton = <Button size="small" variant="text" disabled={!canFocus} onClick={onFocus}
    title={canFocus ? "Show only this dataset and the datasets it relates to" : "Select a dataset to focus on it"}>Focus on selection</Button>;
  if (!focusLabel) return focusButton;
  return <>
    <span className="model-focus" role="status">
      Focused on <strong>{focusLabel}</strong> · {shown} of {total}
      <Button size="small" variant="text" onClick={onShowAll}>Show all</Button>
    </span>
    {canFocus && focusButton}
  </>;
}
