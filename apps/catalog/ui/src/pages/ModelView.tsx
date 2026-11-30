import { Check, CircleAlert, RefreshCw, X } from "../ui/icons";
import { Badge, Button, Link, Page, PageHeader } from "../ui";
import { useMemo, useState } from "react";
import { Background, Controls, Handle, Position, ReactFlow, type Connection, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useApp } from "../state";
import { RelationshipDialog } from "../RelationshipDialog";
import { datasetsOf, fieldColumn, kindOf } from "../model";

function DatasetNode({ data }: NodeProps) {
  const d: any = (data as any).ds;
  const { cert, drafted, failing, foreign, kind } = data as any;
  const parts = cert?.parts;
  const state = failing ? "failing" : cert?.state === "stale" || parts?.stale ? "stale" : cert?.state === "certified" && (!parts || parts.certified === parts.total) ? "certified" : "uncertified";
  return (
    <div className={`ds-node ${drafted ? "drafted" : ""} ${foreign ? "foreign" : ""} ${state}`}>
      <div className="ds-node-head" title={`${state}${parts ? ` · ${parts.certified}/${parts.total} fields certified` : ""}${foreign ? ` · belongs to domain ${foreign}` : ""}`}>
        <span>{d.label}</span>
        <NodeStatus state={state} />
        {kind === "base_query" && <Badge title="A reviewed SELECT queried like a dataset">base query</Badge>}
        {foreign && <Badge>{foreign}</Badge>}
      </div>
      <div className="ds-node-meaning">{d.row_meaning || "row meaning not set"}</div>
      {d.fields.map((f: any) => (
        <div key={f.name} className="ds-node-field">
          <Handle type="target" position={Position.Left} id={f.name} />
          <span>
            {f.label}
            {d.primary_key.includes(f.name) && <Badge>ID</Badge>}
            {f.value_mapping && <Badge>values</Badge>}
            {fieldColumn(f) === null && <Badge>ƒ</Badge>}
          </span>
          <Handle type="source" position={Position.Right} id={f.name} />
        </div>
      ))}
    </div>
  );
}

const statusIcons = { certified: Check, uncertified: CircleAlert, stale: RefreshCw, failing: X };
function NodeStatus({ state }: { state: keyof typeof statusIcons }) {
  const Icon = statusIcons[state];
  return <Badge kind={state}><Icon aria-hidden="true" />{state}</Badge>;
}

const nodeTypes = { dataset: DatasetNode };

export function ModelView() {
  const { model, setSelection, go, domain, failing } = useApp();
  const [dialog, setDialog] = useState<any>(null);
  const [positions, setPositions] = useState<Record<string, { x: number; y: number }>>(JSON.parse(localStorage.getItem("positions") || "{}"));

  const [layoutKey, setLayoutKey] = useState(0);
  // This domain's datasets and base queries, plus those of other domains they relate to (shown dimmed).
  const own = new Set(datasetsOf(model, domain).map((d) => d.name));
  const relationships: any[] = Object.values(model.elements.relationship || {}).filter((r: any) => own.has(r.from) || own.has(r.to));
  const linked = new Set(relationships.flatMap((r) => [r.from, r.to]));
  const datasets: any[] = datasetsOf(model).filter((d) => own.has(d.name) || linked.has(d.name));
  // Layered default layout: the one side of a relationship sits one column right of its many side,
  // and datasets in the same column are stacked, so edges do not run behind cards.
  const auto = useMemo(() => {
    const depth: Record<string, number> = Object.fromEntries(datasets.map((d) => [d.name, 0]));
    for (let pass = 0; pass < datasets.length; pass++)
      for (const r of relationships)
        if (r.to in depth && r.from in depth && r.to !== r.from && depth[r.to] < depth[r.from] + 1 && depth[r.from] + 1 < datasets.length)
          depth[r.to] = depth[r.from] + 1;
    const nextY: Record<number, number> = {};
    const out: Record<string, { x: number; y: number }> = {};
    for (const d of datasets) {
      const col = depth[d.name];
      out[d.name] = { x: 40 + col * 520, y: nextY[col] ?? 40 };
      nextY[col] = out[d.name].y + 90 + d.fields.length * 26 + 50;
    }
    return out;
  }, [model, domain]);
  const nodes: Node[] = useMemo(
    () =>
      datasets.map((d) => {
        const ref = `${kindOf(model, d.name)}:${d.name}`;
        return {
          id: d.name,
          type: "dataset",
          position: positions[d.name] || auto[d.name],
          data: {
            ds: d, kind: kindOf(model, d.name), cert: model.certifications[ref],
            drafted: model.drafted.some((r: string) => r === ref || r.startsWith(`${ref}/`)),
            failing: Object.keys(failing).some((r) => r === ref || r.startsWith(`${ref}/`)),
            foreign: d.domain !== domain ? model.elements.domain[d.domain]?.label || d.domain : null,
          },
        };
      }),
    [model, positions, auto, domain, failing],
  );
  const edges: Edge[] = useMemo(
    () =>
      relationships.map((r: any) => ({
        id: r.name,
        source: r.from,
        target: r.to,
        sourceHandle: r.from_columns[0],
        targetHandle: r.to_columns[0],
        label: `${r.label} · ${r.cardinality.replaceAll("_", " ")}`,
        style: { strokeWidth: 2 },
        labelBgPadding: [6, 3] as [number, number],
        data: { rel: r.name },
      })),
    [model, domain],
  );

  const onConnect = (c: Connection) => {
    setDialog({ dsId: c.source, initial: { to: c.target, match: [[c.sourceHandle, c.targetHandle]] } });
  };

  return (
    <Page width="full">
      <div className="model-header stack">
        <PageHeader title="Model view" actions={<>
          <Link variant="default" size="small" path="technical" title="Publish a discovered table as a dataset">+ Dataset</Link>
          <Button size="small" onClick={() => { setPositions({}); localStorage.removeItem("positions"); setLayoutKey(k => k + 1); }}>Auto-layout</Button>
        </>} meta="Drag from a field to another dataset’s field to relate them. Click an edge to edit, or double-click a dataset to open." />
        <div className="cluster model-legend" aria-label="Model legend">
          <NodeStatus state="certified" /><NodeStatus state="uncertified" /><NodeStatus state="stale" /><NodeStatus state="failing" />
          <Badge tone="draft" className="legend-draft">Changed in change set</Badge>
          <Badge className="legend-shared">Shared from another domain</Badge>
          <span>Edges run from the many side to the one side</span>
        </div>
      </div>
      <div className="flow" aria-label="Dataset relationships diagram" role="region">
        <ReactFlow
          key={`${layoutKey}-${domain}`}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onConnect={onConnect}
          onNodeDragStop={(_, n) => {
            const p = { ...positions, [n.id]: n.position };
            setPositions(p);
            localStorage.setItem("positions", JSON.stringify(p));
          }}
          onNodeClick={(_, n) => setSelection({ kind: kindOf(model, n.id), id: n.id })}
          onNodeDoubleClick={(_, n) => go(`datasets/${n.id}`)}
          onEdgeClick={(_, e: any) => {
            setSelection({ kind: "relationship", id: e.data.rel });
            setDialog({ relName: e.data.rel });
          }}
          fitView
        >
          <Background />
          <Controls />
        </ReactFlow>
      </div>
      {dialog && <RelationshipDialog {...dialog} onClose={() => setDialog(null)} />}
    </Page>
  );
}
