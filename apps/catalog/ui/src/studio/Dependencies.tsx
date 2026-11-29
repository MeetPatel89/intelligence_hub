import { useState } from "react";
import { Background, Controls, MarkerType, Position, ReactFlow, type Edge, type Node } from "@xyflow/react";
import { api, qs } from "../api";
import { useLoad } from "../state";

type Item = { ref: string; label: string };
type Direction = "upstream" | "downstream";
type Neighborhood = { ref: string; upstream: Item[]; downstream: Item[] };
type Props = { focus: Item; upstream: Item[]; downstream: Item[]; session?: string; cs?: string | null; url: (ref: string) => string };
const pageSize = 8;

function kind(ref: string) {
  if (ref.includes("/fields/")) return "field";
  if (ref.includes("/relationships/")) return "relationship";
  return ref.split(":", 1)[0];
}

function layer(ref: string) {
  const type = kind(ref);
  if (type === "technical") return "technical";
  return ["concept", "domain"].includes(type) ? "business" : "logical";
}

function Diagram({ focus, direct, direction, session, cs, url }: Pick<Props, "focus" | "session" | "cs" | "url"> &
    { direct: Item[]; direction: Direction }) {
  const [expanded, expand] = useState<string | null>(null);
  const [extra, retry, loading, error] = useLoad<Neighborhood | null>(() => expanded
    ? api.get("/api/studio/object" + qs({ref: expanded, session_id: session, cs_id: cs})) : Promise.resolve(null), [expanded, session, cs]);
  const next = extra?.ref === expanded ? extra?.[direction] || [] : [];
  const nodes: Node[] = [], edges: Edge[] = [];
  const upstream = direction === "upstream";
  const addNode = (item: Item, depth: number, y: number) => {
    const isOpen = expanded === item.ref;
    nodes.push({ id: item.ref, position: { x: depth * (upstream ? -255 : 255), y },
      sourcePosition: Position.Right, targetPosition: Position.Left, style: {pointerEvents: "auto"},
      className: depth === 0 ? "studio-graph-focus" : undefined,
      data: { label: <>
        {depth === 0 ? <strong>{item.label}</strong> : <a className="nodrag nopan" href={url(item.ref)}>{item.label}</a>}
        {depth === 1 && <button type="button" className="link nodrag nopan" aria-expanded={isOpen}
          aria-label={(isOpen ? "Collapse" : "Expand") + " dependencies of " + item.label}
          onClick={() => expand(isOpen ? null : item.ref)}>{isOpen ? "Collapse" : "Expand"}</button>}
      </> } });
  };
  const connect = (parent: string, item: Item) => {
    const [source, target] = upstream ? [item.ref, parent] : [parent, item.ref];
    if (source !== target) edges.push({ id: source + ">" + target, source, target, markerEnd: { type: MarkerType.ArrowClosed } });
  };
  addNode(focus, 0, 0);
  direct.forEach((item, i) => {
    addNode(item, 1, (i - (direct.length - 1) / 2) * 82);
    connect(focus.ref, item);
  });
  const shown = next.slice(0, pageSize);
  if (expanded) shown.forEach((item, i) => {
    if (!nodes.some(n => n.id === item.ref)) addNode(item, 2, (i - (shown.length - 1) / 2) * 82);
    connect(expanded, item);
  });
  return <>
    <div className="studio-dependency-graph" role="region" aria-label="Dependency diagram">
      <ReactFlow key={nodes.map(n => n.id).join("|")} nodes={nodes} edges={edges} nodesDraggable={false}
        nodesConnectable={false} elementsSelectable={false} nodesFocusable={false} edgesFocusable={false}
        fitView fitViewOptions={{padding:0.15,maxZoom:1}} minZoom={0.2} preventScrolling={false}>
        <Background/><Controls showInteractive={false}/>
      </ReactFlow>
    </div>
    {expanded && (error ? <p role="alert">{error} <button className="link" onClick={retry}>Retry</button></p> :
      <small role="status">{loading || extra?.ref !== expanded ? "Loading dependencies…" :
        next.length === 0 ? "This definition has no further dependencies in this direction." :
        `Showing ${shown.length} of ${next.length} related definitions at the next level.`}</small>)}
  </>;
}

export function Dependencies(props: Props) {
  const [direction, setDirection] = useState<Direction>("upstream"), [diagram, setDiagram] = useState(false);
  const [search, setSearch] = useState(""), [type, setType] = useState(""), [scope, setScope] = useState("");
  const [offset, setOffset] = useState(0);
  const all = props[direction];
  const matching = all.filter(d => (!type || kind(d.ref) === type) && (!scope || layer(d.ref) === scope) &&
    (d.label + " " + d.ref).toLowerCase().includes(search.trim().toLowerCase()));
  const direct = matching.slice(offset, offset + pageSize);
  return <div className="studio-dependencies"><div className="studio-toolbar">
    <select aria-label="Dependency direction" value={direction} onChange={e => {
      setDirection(e.target.value as Direction); setType(""); setOffset(0);
    }}><option value="upstream">Depends on</option><option value="downstream">Used by</option></select>
    <select aria-label="Dependency type" value={type} onChange={e => {setType(e.target.value); setOffset(0);}}>
      <option value="">All types</option>{[...new Set(all.map(d => kind(d.ref)))].sort().map(k =>
        <option key={k} value={k}>{k.replaceAll("_", " ")}</option>)}</select>
    <select aria-label="Dependency layer" value={scope} onChange={e => {setScope(e.target.value); setOffset(0);}}>
      <option value="">All layers</option><option value="business">Business</option><option value="logical">Logical</option><option value="technical">Technical</option></select>
    <input aria-label="Filter dependencies" placeholder="Search dependencies…" value={search} onChange={e => {setSearch(e.target.value); setOffset(0);}}/>
    <button type="button" className="btn small" aria-pressed={diagram} onClick={() => setDiagram(!diagram)}>{diagram ? "Show list" : "Show diagram"}</button>
  </div>
    {!matching.length ? <p>No matching dependencies.</p> : diagram ?
      <Diagram key={direction + direct.map(d => d.ref).join("|")} focus={props.focus} direct={direct} direction={direction} session={props.session} cs={props.cs} url={props.url}/> :
      <ul className="studio-tree">{direct.map(d => <li key={d.ref}><a href={props.url(d.ref)}>{d.label}</a></li>)}</ul>}
    {matching.length > pageSize && <div className="studio-toolbar"><button className="btn small" disabled={!offset}
      onClick={() => setOffset(offset - pageSize)}>Previous</button><span>{offset + 1}–{offset + direct.length} of {matching.length}</span>
      <button className="btn small" disabled={offset + direct.length >= matching.length} onClick={() => setOffset(offset + pageSize)}>Next</button></div>}
  </div>;
}
