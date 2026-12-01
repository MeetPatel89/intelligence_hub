import { Check, CircleAlert, RefreshCw, X } from "../ui/icons";
import { Badge, Button, IconButton, Link, Page, PageHeader } from "../ui";
import { useEffect, useMemo, useState } from "react";
import { Background, Controls, Handle, Position, ReactFlow, type Connection, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { api } from "../api";
import { useApp, useLoad } from "../state";
import { RelationshipDialog } from "../RelationshipDialog";
import { ObjectPanel, ObjectProperties } from "../ObjectPanel";
import { datasetsOf, expressionText, fieldColumn, relationshipJoining } from "../model";

function DatasetNode({ data }: NodeProps) {
  const d: any = (data as any).ds;
  const { cert, drafted, failing, foreign, metrics, selected } = data as any;
  const parts = cert?.parts;
  const state = failing ? "failing" : cert?.state === "stale" || parts?.stale ? "stale" : cert?.state === "certified" && (!parts || parts.certified === parts.total) ? "certified" : "uncertified";
  return (
    <div className={`ds-node ${drafted ? "drafted" : ""} ${foreign ? "foreign" : ""} ${selected ? "selected" : ""} ${state}`}>
      <div className="ds-node-head" title={`${state}${parts ? ` · ${parts.certified}/${parts.total} fields certified` : ""}${foreign ? ` · belongs to domain ${foreign}` : ""}`}>
        <span>{d.label}</span>
        <NodeStatus state={state} />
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
      {metrics.length > 0 && <div className="ds-node-metrics">
        {metrics.map((m: any) => <div key={m.name} className="ds-node-metric" title={expressionText(m.expression)}>Σ {m.label}</div>)}
      </div>}
    </div>
  );
}

const statusIcons = { certified: Check, uncertified: CircleAlert, stale: RefreshCw, failing: X };
function NodeStatus({ state }: { state: keyof typeof statusIcons }) {
  const Icon = statusIcons[state];
  return <Badge kind={state}><Icon aria-hidden="true" />{state}</Badge>;
}

const nodeTypes = { dataset: DatasetNode };

/** Crow's-foot ends: many (fork), exactly one (two bars), zero or one (circle and bar). Drawn in the text colour. */
function Markers() {
  const common = { viewBox: "0 0 20 20", markerWidth: 20, markerHeight: 20, refX: 19, refY: 10, orient: "auto-start-reverse" as const, markerUnits: "userSpaceOnUse" as const };
  return <svg className="model-markers" aria-hidden="true" width="0" height="0">
    <defs>
      <marker id="card-many" {...common}><path d="M19 10 L5 10 M19 3 L9 10 L19 17" className="marker-line" /></marker>
      <marker id="card-one" {...common}><path d="M19 10 L3 10 M13 4 L13 16 M9 4 L9 16" className="marker-line" /></marker>
      <marker id="card-optional" {...common}><path d="M19 10 L13 10 M13 4 L13 16" className="marker-line" /><circle cx="7" cy="10" r="3.5" className="marker-line marker-fill" /></marker>
    </defs>
  </svg>;
}

function ends(r: any) {
  // `from` is the many side in Apache Ossie; the one side is optional when unmatched rows are kept.
  const one = r.join_type === "left_outer" ? "card-optional" : "card-one";
  return {
    markerStart: r.cardinality === "one_to_one" ? "card-one" : "card-many",
    markerEnd: r.cardinality === "many_to_many" ? "card-many" : one,
  };
}

type Selected = { kind: string; id: string } | null;

export function ModelView() {
  const { model, setSelection, go, domain, failing, user, toast } = useApp();
  const [dialog, setDialog] = useState<any>(null);
  const [picked, setPicked] = useState<Selected>(null);
  const [saved, reloadLayout] = useLoad(() => domain ? api.get(`/api/layout/${encodeURIComponent(domain)}`) : Promise.resolve(null), [domain]);
  const [positions, setPositions] = useState<Record<string, { x: number; y: number }>>({});
  const [layoutKey, setLayoutKey] = useState(0);
  const canSave = user.role !== "viewer";
  useEffect(() => { setPositions(saved?.positions || {}); setLayoutKey(k => k + 1); }, [saved]);
  useEffect(() => setPicked(null), [domain]);

  // This domain's datasets, plus those of other domains they relate to (shown dimmed).
  const own = new Set(datasetsOf(model, domain).map((d) => d.name));
  const relationships: any[] = Object.values(model.elements.relationship || {}).filter((r: any) => own.has(r.from) || own.has(r.to));
  const linked = new Set(relationships.flatMap((r) => [r.from, r.to]));
  const datasets: any[] = datasetsOf(model).filter((d) => own.has(d.name) || linked.has(d.name));
  const metrics: any[] = Object.values(model.elements.metric || {});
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
      const count = metrics.filter(m => m.dataset === d.name).length;
      out[d.name] = { x: 40 + col * 520, y: nextY[col] ?? 40 };
      nextY[col] = out[d.name].y + 90 + (d.fields.length + count) * 26 + 50;
    }
    return out;
  }, [model, domain]);
  const nodes: Node[] = useMemo(
    () =>
      datasets.map((d) => {
        const ref = `dataset:${d.name}`;
        return {
          id: d.name,
          type: "dataset",
          position: positions[d.name] || auto[d.name],
          data: {
            ds: d, kind: "dataset", cert: model.certifications[ref],
            metrics: metrics.filter(m => m.dataset === d.name),
            selected: picked?.id === d.name,
            drafted: model.drafted.some((r: string) => r === ref || r.startsWith(`${ref}/`)),
            failing: Object.keys(failing).some((r) => r === ref || r.startsWith(`${ref}/`)),
            foreign: d.domain !== domain ? model.elements.domain[d.domain]?.label || d.domain : null,
          },
        };
      }),
    [model, positions, auto, domain, failing, picked],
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
        className: picked?.kind === "relationship" && picked.id === r.name ? "selected-edge" : undefined,
        style: { strokeWidth: 2 },
        labelBgPadding: [6, 3] as [number, number],
        ...ends(r),
        data: { rel: r.name },
      })),
    [model, domain, picked],
  );

  const persist = async (next: Record<string, { x: number; y: number }>) => {
    setPositions(next);
    if (!canSave || !domain) return;
    try { await api.put(`/api/layout/${encodeURIComponent(domain)}`, { positions: next }); }
    catch (e: any) { toast("Layout not saved. " + e.message, "err"); }
  };
  const onConnect = (c: Connection) => {
    // Fields that a relationship already matches open that relationship rather than starting a second one.
    const same = c.sourceHandle && c.targetHandle && relationshipJoining(model, c.source, c.target, [[c.sourceHandle, c.targetHandle]]);
    setDialog(same ? { relName: same.name } : { dsId: c.source, initial: { to: c.target, match: [[c.sourceHandle, c.targetHandle]] } });
  };
  const select = (next: Selected) => {
    setPicked(next);
    if (next) setSelection({ kind: next.kind, id: next.id });
  };

  return (
    <Page width="full">
      <div className="model-header stack">
        <PageHeader title="Model view" actions={<>
          <Link variant="default" size="small" path="technical" title="Publish a discovered table as a dataset">+ Dataset</Link>
          <Button size="small" onClick={async () => { await persist({}); reloadLayout(); }}>Auto-layout</Button>
        </>} meta={`Drag from a field to another dataset’s field to relate them. Select a dataset or relationship to see its properties, YAML and JSON.${canSave ? " The layout is saved for everyone in this domain." : ""}`} />
        <div className="cluster model-legend" aria-label="Model legend">
          <NodeStatus state="certified" /><NodeStatus state="uncertified" /><NodeStatus state="stale" /><NodeStatus state="failing" />
          <Badge tone="draft" className="legend-draft">Changed in change set</Badge>
          <Badge className="legend-shared">Shared from another domain</Badge>
          <span>Fork = many · bar = one · circle = unmatched rows kept</span>
        </div>
      </div>
      <Markers />
      <div className={`model-workspace ${picked ? "has-selection" : ""}`}>
        <div className="flow" aria-label="Dataset relationships diagram" role="region">
          <ReactFlow
            key={`${layoutKey}-${domain}`}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onConnect={onConnect}
            onNodeDragStop={(_, n) => persist({ ...positions, [n.id]: n.position })}
            onNodeClick={(_, n) => select({ kind: "dataset", id: n.id })}
            onNodeDoubleClick={(_, n) => go(`datasets/${n.id}`)}
            onEdgeClick={(_, e: any) => select({ kind: "relationship", id: e.data.rel })}
            onPaneClick={() => setPicked(null)}
            fitView
          >
            <Background />
            <Controls />
          </ReactFlow>
        </div>
        {picked && model.elements[picked.kind]?.[picked.id] && <aside className="model-panel" aria-label="Selected object">
          <IconButton className="model-panel-close" label="Close object panel" size="small" variant="text" onClick={() => setPicked(null)}><X aria-hidden="true" /></IconButton>
          <ObjectPanel key={picked.kind + picked.id} kind={picked.kind} id={picked.id} heading="h2"
            properties={<ObjectProperties kind={picked.kind} id={picked.id}
              onEditRelationship={picked.kind === "relationship" ? () => setDialog({ relName: picked.id }) : undefined} />} />
        </aside>}
      </div>
      {dialog && <RelationshipDialog {...dialog} onClose={() => setDialog(null)} />}
    </Page>
  );
}
