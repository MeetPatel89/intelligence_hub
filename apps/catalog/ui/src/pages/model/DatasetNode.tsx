import { memo, useEffect, useRef } from "react";
import { Handle, Position, useUpdateNodeInternals, type NodeProps } from "@xyflow/react";
import { Badge } from "../../ui";
import { ChevronDown, ChevronRight } from "../../ui/icons";
import { expressionText, fieldColumn } from "../../model";
import { cardContent, datasetState, NodeStatus, plural, useCanvas } from "./shared";
import { CARD_HANDLE } from "./RelationshipEdge";

/** A dataset card: its name and status, then as many of its fields and metrics as the chosen detail shows. */
export const DatasetNode = memo(function DatasetNode({ id }: NodeProps) {
  const { model, domain, failing, picked, metrics, keys, cards, opened, density, expanded, toggle, emphasis, found } = useCanvas();
  const updateNodeInternals = useUpdateNodeInternals();
  const d = model.elements.dataset?.[id];
  const own = metrics[id] || [];
  const foreign = d && d.domain !== domain ? model.elements.domain?.[d.domain]?.label || d.domain : null;
  const content = d ? cardContent(d, cards[id], opened[id]?.fields, keys[id], own.length, density, expanded.has(id), !!foreign) : null;
  const shown = content?.fields.map((f: any) => f.name).join(",");
  // Field rows carry the handles that edges and new relationships attach to; re-measure them when rows change.
  // Not on mount: React Flow measures new cards itself, and an early call ends its first fit after one card.
  const rows = useRef(shown);
  useEffect(() => {
    if (rows.current === shown) return;
    rows.current = shown;
    updateNodeInternals(id);
  }, [id, shown, updateNodeInternals]);
  if (!d || !content) return null;
  const ref = `dataset:${id}`;
  const state = datasetState(model, failing, id);
  const parts = model.certifications?.[ref]?.parts;
  const drafted = (model.drafted || []).some((r: string) => r === ref || r.startsWith(`${ref}/`));
  const selected = picked?.kind === "dataset" && picked.id === id;
  // With something selected, cards it does not touch step back and the ones it relates to stand out.
  const emphasised = emphasis ? (emphasis.nodes.has(id) ? (selected ? "" : "related") : "dimmed") : "";
  // A selected relationship marks the fields it matches on both of its cards.
  const rel = picked?.kind === "relationship" ? model.elements.relationship?.[picked.id] : null;
  const matched = new Set<string>(rel ? [...(rel.from === id ? rel.from_columns : []), ...(rel.to === id ? rel.to_columns : [])] : []);
  const counts = `${plural(cards[id]?.field_count ?? 0, "field")}${own.length ? ` · Σ ${own.length}` : ""}`;
  const toggleButton = (label: string, more: boolean) =>
    <button type="button" className="ds-node-toggle nodrag nopan" aria-expanded={!more}
      aria-label={`${more ? "Show all fields of" : "Show fewer fields of"} ${d.label}`}
      onClick={(e) => { e.stopPropagation(); toggle(id); }}>
      {more ? <ChevronRight aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}{label}
    </button>;
  return (
    <div className={`ds-node ${drafted ? "drafted" : ""} ${foreign ? "foreign" : ""} ${selected ? "selected" : ""} ${content.compact ? "compact" : ""} ${emphasised} ${state}`}>
      <div className="ds-node-head" title={`${d.label} · ${state}${parts ? ` · ${parts.certified}/${parts.total} fields certified` : ""}${foreign ? ` · belongs to domain ${foreign}` : ""}`}>
        <Handle type="target" position={Position.Left} id={CARD_HANDLE} />
        <span className="ds-node-label">{d.label}</span>
        <NodeStatus state={state} />
        <Handle type="source" position={Position.Right} id={CARD_HANDLE} />
      </div>
      <div className="ds-node-meaning">
        {foreign && <Badge>{foreign}</Badge>}
        {content.compact ? toggleButton(counts, true)
          : <span className="ds-node-meaning-text" title={d.row_meaning || undefined}>{d.row_meaning || "row meaning not set"}</span>}
      </div>
      {content.hint && <div className="ds-node-hint">no ID field set</div>}
      {content.fields.map((f: any) => (
        <div key={f.name} className={`ds-node-field ${matched.has(f.name) ? "matched" : ""} ${found?.id === id && found.field === f.name ? "found" : ""}`}>
          <Handle type="target" position={Position.Left} id={f.name} />
          <span>
            <span className="ds-node-label" title={f.description ? `${f.label}: ${f.description}` : f.label}>{f.label}</span>
            {d.primary_key.includes(f.name) && <Badge>ID</Badge>}
            {f.value_mapping && <Badge>values</Badge>}
            {f.lookup ? <Badge title="Looked up from a related dataset">↗</Badge> : fieldColumn(f) === null && <Badge>ƒ</Badge>}
          </span>
          <Handle type="source" position={Position.Right} id={f.name} />
        </div>
      ))}
      {content.footer && <div className="ds-node-footer">
        {toggleButton(content.footer === "more" ? `+ ${plural(content.hidden, "more field")}` : "Show fewer", content.footer === "more")}
      </div>}
      {content.metrics && <div className="ds-node-metrics">
        {content.metrics === "list"
          ? own.map((m: any) => <div key={m.name} className="ds-node-metric" title={expressionText(m.expression)}>Σ {m.label}</div>)
          : <div className="ds-node-metric" title={own.map((m: any) => m.label).join(", ")}>Σ {plural(own.length, "metric")}</div>}
      </div>}
    </div>
  );
});
