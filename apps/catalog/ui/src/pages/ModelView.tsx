import { Check, CircleAlert, RefreshCw, X } from "../ui/icons";
import { Badge, Button, Link, Page, PageHeader } from "../ui";
import { useMemo, useState } from "react";
import { Background, Controls, Handle, Position, ReactFlow, type Connection, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useApp } from "../state";
import { USE_LABEL } from "../components";
import { RelationshipDialog } from "../RelationshipDialog";

function DatasetNode({ data }: NodeProps) {
  const d: any = (data as any).ds;
  const { cert, drafted, failing, foreign } = data as any;
  const parts = cert?.parts;
  const state = failing ? "failing" : cert?.state === "stale" || parts?.stale ? "stale" : cert?.state === "certified" && (!parts || parts.certified === parts.total) ? "certified" : "uncertified";
  return (
    <div className={`ds-node ${drafted ? "drafted" : ""} ${foreign ? "foreign" : ""} ${state}`}>
      <div className="ds-node-head" title={`${state}${parts ? ` · ${parts.certified}/${parts.total} fields and relationships certified` : ""}${foreign ? ` · belongs to domain ${foreign}` : ""}`}>
        <span>{d.label}</span>
        <NodeStatus state={state} />
        {foreign && <Badge>{foreign}</Badge>}
      </div>
      <div className="ds-node-meaning">{d.row_meaning || "row meaning not set"}</div>
      {d.fields.map((f: any) => (
        <div key={f.id} className="ds-node-field">
          <Handle type="target" position={Position.Left} id={f.id} />
          <span>
            {f.label}
            {d.identity.includes(f.id) && <Badge>ID</Badge>}
            {f.values && <Badge>values</Badge>}
            {f.calculated && <Badge>ƒ</Badge>}
          </span>
          <Handle type="source" position={Position.Right} id={f.id} />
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
  // This domain's datasets, plus datasets of other domains they point to (shared, shown dimmed).
  const own: any[] = Object.values(model.elements.dataset).filter((d: any) => d.domain === domain);
  const linked = new Set(own.flatMap((d) => d.relationships.map((r: any) => r.to)));
  const datasets: any[] = Object.values(model.elements.dataset).filter((d: any) => d.domain === domain || linked.has(d.id));
  // Layered default layout: a dataset sits one column to the right of the datasets that point to it,
  // and datasets in the same column are stacked, so edges do not run behind cards.
  const auto = useMemo(() => {
    const depth: Record<string, number> = Object.fromEntries(datasets.map((d) => [d.id, 0]));
    for (let pass = 0; pass < datasets.length; pass++)
      for (const d of datasets)
        for (const r of d.relationships)
          if (r.to in depth && r.to !== d.id && depth[r.to] < depth[d.id] + 1 && depth[d.id] + 1 < datasets.length) depth[r.to] = depth[d.id] + 1;
    const nextY: Record<number, number> = {};
    const out: Record<string, { x: number; y: number }> = {};
    for (const d of datasets) {
      const col = depth[d.id];
      out[d.id] = { x: 40 + col * 520, y: nextY[col] ?? 40 };
      nextY[col] = out[d.id].y + 90 + d.fields.length * 26 + 50;
    }
    return out;
  }, [model, domain]);
  const nodes: Node[] = useMemo(
    () =>
      datasets.map((d) => ({
        id: d.id,
        type: "dataset",
        position: positions[d.id] || auto[d.id],
        data: {
          ds: d, cert: model.certifications[`dataset:${d.id}`],
          drafted: model.drafted.some((r: string) => r === `dataset:${d.id}` || r.startsWith(`dataset:${d.id}/`)),
          failing: Object.keys(failing).some((r) => r === `dataset:${d.id}` || r.startsWith(`dataset:${d.id}/`)),
          foreign: d.domain !== domain ? model.elements.domain[d.domain]?.label || d.domain : null,
        },
      })),
    [model, positions, auto, domain, failing],
  );
  const edges: Edge[] = useMemo(
    () =>
      own.flatMap((d) =>
        d.relationships.map((r: any) => ({
          id: `${d.id}.${r.id}`,
          source: d.id,
          target: r.to,
          sourceHandle: r.match[0]?.[0],
          targetHandle: r.match[0]?.[1],
          label: `${r.label}: ${r.uses.map((u: string) => USE_LABEL[u]).join(" + ")} · ${r.cardinality.replaceAll("_", " ")}`,
          animated: r.uses.includes("expand") && !r.uses.includes("qualify"),
          style: { strokeWidth: 2 },
          labelBgPadding: [6, 3] as [number, number],
          data: { ds: d.id, rel: r.id },
        })),
      ),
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
          <span>Animated edge · Expand only</span>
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
          onNodeClick={(_, n) => setSelection({ kind: "dataset", id: n.id })}
          onNodeDoubleClick={(_, n) => go(`datasets/${n.id}`)}
          onEdgeClick={(_, e: any) => {
            setSelection({ kind: "dataset", id: e.data.ds, sub: `relationships/${e.data.rel}` });
            setDialog({ dsId: e.data.ds, relId: e.data.rel });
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
