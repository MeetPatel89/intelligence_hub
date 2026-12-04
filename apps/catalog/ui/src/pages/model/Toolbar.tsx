import type { ReactNode } from "react";
import { Badge, Button, Tabs, Toolbar } from "../../ui";
import { DENSITIES, NodeStatus, type ViewPrefs } from "./shared";

/** The controls above the canvas: how much each card shows and the legend. */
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
      <NodeStatus state="certified" /><NodeStatus state="uncertified" /><NodeStatus state="stale" /><NodeStatus state="failing" />
      <Badge tone="draft" className="legend-draft">Changed in change set</Badge>
      <Badge className="legend-shared">Shared from another domain</Badge>
      <span>Fork = many · bar = one · circle = unmatched rows kept</span>
      <span>Keys shows each dataset’s ID fields and the fields its relationships match.</span>
      <span>Drag from a field to another dataset’s field to relate them. Double-click a dataset to open it.</span>
    </div>}
  </>;
}
