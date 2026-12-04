import { memo } from "react";
import { Handle, Position, type NodeProps } from "@xyflow/react";
import { Badge } from "../../ui";
import { expressionText, fieldColumn } from "../../model";
import { datasetState, NodeStatus, useCanvas } from "./shared";

/** A dataset card: its name, status and row meaning, its fields and its metrics. */
export const DatasetNode = memo(function DatasetNode({ id }: NodeProps) {
  const { model, domain, failing, picked, metrics } = useCanvas();
  const d = model.elements.dataset?.[id];
  if (!d) return null;
  const ref = `dataset:${id}`;
  const state = datasetState(model, failing, id);
  const parts = model.certifications?.[ref]?.parts;
  const drafted = (model.drafted || []).some((r: string) => r === ref || r.startsWith(`${ref}/`));
  const foreign = d.domain !== domain ? model.elements.domain?.[d.domain]?.label || d.domain : null;
  const selected = picked?.kind === "dataset" && picked.id === id;
  const own = metrics[id] || [];
  return (
    <div className={`ds-node ${drafted ? "drafted" : ""} ${foreign ? "foreign" : ""} ${selected ? "selected" : ""} ${state}`}>
      <div className="ds-node-head" title={`${d.label} · ${state}${parts ? ` · ${parts.certified}/${parts.total} fields certified` : ""}${foreign ? ` · belongs to domain ${foreign}` : ""}`}>
        <span className="ds-node-label">{d.label}</span>
        <NodeStatus state={state} />
      </div>
      <div className="ds-node-meaning">
        {foreign && <Badge>{foreign}</Badge>}
        <span className="ds-node-meaning-text" title={d.row_meaning || undefined}>{d.row_meaning || "row meaning not set"}</span>
      </div>
      {d.fields.map((f: any) => (
        <div key={f.name} className="ds-node-field">
          <Handle type="target" position={Position.Left} id={f.name} />
          <span>
            <span className="ds-node-label" title={f.description ? `${f.label}: ${f.description}` : f.label}>{f.label}</span>
            {d.primary_key.includes(f.name) && <Badge>ID</Badge>}
            {f.value_mapping && <Badge>values</Badge>}
            {fieldColumn(f) === null && <Badge>ƒ</Badge>}
          </span>
          <Handle type="source" position={Position.Right} id={f.name} />
        </div>
      ))}
      {own.length > 0 && <div className="ds-node-metrics">
        {own.map((m: any) => <div key={m.name} className="ds-node-metric" title={expressionText(m.expression)}>Σ {m.label}</div>)}
      </div>}
    </div>
  );
});
