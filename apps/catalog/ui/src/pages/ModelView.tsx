import { X } from "../ui/icons";
import { Button, IconButton, Link, Page, PageHeader } from "../ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background, Controls, MiniMap, ReactFlow, ReactFlowProvider, applyNodeChanges, useNodesInitialized, useReactFlow,
  type Connection, type Edge, type Node, type NodeChange,
} from "@xyflow/react";
import { api } from "../api";
import { selectionFromRef, useApp, useLoad } from "../state";
import { useModelSearch } from "../search";
import { useDialogs } from "../ui/Dialog";
import { RelationshipDialog } from "../RelationshipDialog";
import { ObjectPanel, ObjectProperties } from "../ObjectPanel";
import { relationshipJoining } from "../model";
import { DatasetNode } from "./model/DatasetNode";
import { CARD_HANDLE, Markers, RelationshipEdge, ends } from "./model/RelationshipEdge";
import { cardSize, layoutModel, resolveOverlaps, type Size } from "./model/layout";
import { FindBox, FocusControl, ModelToolbar } from "./model/Toolbar";
import {
  CanvasContext, FIND_LIMIT, FOCUS_OVER, cardContent, datasetState, emphasisOf, keyFields, modelScope, mostConnected,
  neighbourhood, plural, useViewPrefs, type Card, type Canvas, type Density, type Hit, type Positions, type Selected,
} from "./model/shared";

const CARDS_PER_REQUEST = 200;
const NO_CARDS: Record<string, Card> = {};

/** The cards of the datasets drawn, read again when the model changes. Null until every one of them is here;
 *  the cards read before stay while newer ones are read, so the diagram does not empty on each save. */
function useCards(names: string[]): Record<string, Card> | null {
  const { model, csId, toast } = useApp();
  const revision: string = model.draft_revision;
  const [held, setHeld] = useState<{ revision: string; cards: Record<string, Card> }>({ revision: "", cards: NO_CARDS });
  const latest = useRef(held);
  latest.current = held;
  const wanted = names.join("\u0000");
  useEffect(() => {
    const have = latest.current;
    const missing = names.filter((name) => have.revision !== revision || !have.cards[name]);
    if (!missing.length) return;
    let live = true;
    (async () => {
      const found: Record<string, Card> = {};
      for (let i = 0; i < missing.length; i += CARDS_PER_REQUEST)
        Object.assign(found, await api.post("/api/model/cards", { cs_id: csId, datasets: missing.slice(i, i + CARDS_PER_REQUEST) }));
      for (const name of missing) found[name] ||= { fields: [], field_count: 0 };
      if (live) setHeld((h) => ({ revision, cards: { ...(h.revision === revision ? h.cards : NO_CARDS), ...found } }));
    })().catch((e) => live && toast(e.message, "err"));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted, revision, csId]);
  return names.every((name) => held.cards[name]) ? held.cards : null;
}

const nodeTypes = { dataset: DatasetNode };
const edgeTypes = { relationship: RelationshipEdge };
const still = () => typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
// A small domain is shown at full size rather than enlarged to fill the canvas.
const firstFit = { maxZoom: 1 };
const fitAll = () => ({ ...firstFit, duration: still() ? 0 : 300 });

export function ModelView() {
  const { domain } = useApp();
  // Everything on the canvas (viewport, selection, local moves) belongs to one domain.
  return <ReactFlowProvider key={domain}><ModelCanvasPage /></ReactFlowProvider>;
}

function ModelCanvasPage() {
  const { model, setSelection, go, domain, failing, user, toast, loadWhole } = useApp();
  const { fitView, fitBounds, getInternalNode } = useReactFlow();
  const initialized = useNodesInitialized();
  const { confirm } = useDialogs();
  const [dialog, setDialog] = useState<any>(null);
  const [picked, setPicked] = useState<Selected>(null);
  const [saved, reloadLayout] = useLoad(() => domain ? api.get(`/api/layout/${encodeURIComponent(domain)}`) : Promise.resolve(null), [domain]);
  // Moves made here since the layout loaded: a viewer's stay local, an editor's are also saved.
  const [moved, setMoved] = useState<Positions>({});
  const canSave = user.role !== "viewer";

  const [prefs, setPrefs] = useViewPrefs();
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const toggle = useCallback((id: string) => setExpanded((current) => {
    const next = new Set(current);
    if (!next.delete(id)) next.add(id);
    return next;
  }), []);

  // Everything the domain's diagram holds, then what is shown: all of it, or one dataset and its neighbours.
  const scope = useMemo(() => modelScope(model, domain), [model, domain]);
  const metrics = scope.metrics;
  const keys = useMemo(() => keyFields(scope.datasets, scope.relationships), [scope]);
  const stored = prefs.focus?.[domain];
  const focus = stored === null ? null
    : stored && scope.datasets.some((d) => d.name === stored) ? stored
    : scope.datasets.length > FOCUS_OVER ? mostConnected(scope.datasets, scope.relationships, domain) : null;
  const { datasets, relationships } = useMemo(
    () => (focus ? neighbourhood(scope.datasets, scope.relationships, focus) : scope), [scope, focus]);
  // What to bring into view once the cards it needs are drawn and have settled: everything, a card or a field.
  const [fitRequest, setFitRequest] = useState<{ target: "all" | Hit } | null>(null);
  const fitTo = (target: "all" | Hit) => setFitRequest({ target });
  const setFocus = (name: string | null) => {
    setPrefs({ focus: { ...prefs.focus, [domain]: name } });
    setMoved({});
    fitTo("all");
  };

  // A card draws the few fields that identify and relate its dataset; an opened card reads the dataset whole.
  const names = useMemo(() => datasets.map((d) => d.name), [datasets]);
  const loaded = useCards(names);
  const cards = loaded || NO_CARDS;
  const ready = (!domain || saved?.domain === domain) && !!loaded;
  const [opened, setOpened] = useState<Canvas["opened"]>({});
  const wholes = useRef(opened);
  wholes.current = opened;
  const open = prefs.density === "all" ? names : names.filter((name) => expanded.has(name));
  const digests = model.summary?.dataset;
  useEffect(() => {
    let live = true;
    for (const name of open) {
      const digest = digests?.[name]?.digest;
      if (wholes.current[name]?.digest === digest) continue;
      loadWhole("dataset", name).then((whole) => live && setOpened((o) => ({ ...o, [name]: { digest, fields: whole.body.fields } })),
        (e) => live && toast(e.message, "err"));
    }
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open.join("\u0000"), digests]);
  const content = useCallback((d: any, density: Density, isOpen: boolean, whole = true) =>
    cardContent(d, cards[d.name], whole ? opened[d.name]?.fields : undefined, keys[d.name], (metrics[d.name] || []).length,
      density, isOpen, d.domain !== domain), [cards, opened, keys, metrics, domain]);

  // Card sizes at the default detail, which the shared layout uses whatever each person has chosen to see,
  // and at the detail this person sees, which only moves cards on their screen when they would overlap.
  const sizes = useCallback((density: Density, isOpen: Set<string>, whole: boolean) => {
    const out: Record<string, Size> = {};
    for (const d of datasets) {
      const c = content(d, density, isOpen.has(d.name), whole);
      out[d.name] = cardSize(c.rows, c.metricRows);
    }
    return out;
  }, [datasets, content]);
  const laidOut = useMemo(() => sizes("keys", new Set(), false), [sizes]);
  const shown = useMemo(() => sizes(prefs.density, expanded, true), [sizes, prefs.density, expanded]);
  const boxes = useMemo(() => datasets.map((d) => ({ id: d.name, ...laidOut[d.name] })), [datasets, laidOut]);
  const links = useMemo(() => relationships.map((r) => ({ source: r.from, target: r.to })), [relationships]);
  const savedKey = JSON.stringify(saved?.positions || {});
  const fixed = useMemo(() => {
    const out: Positions = {};
    // A focused diagram is arranged on its own for reading; the shared layout belongs to the whole domain.
    if (!focus) for (const d of datasets) if (saved?.positions?.[d.name]) out[d.name] = saved.positions[d.name];
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasets, savedKey, focus]);
  // Saved positions stay; datasets without one are placed beside their related datasets or below the rest.
  const base = useMemo(() => ({ ...layoutModel({ nodes: boxes, edges: links, fixed }), ...fixed }), [boxes, links, fixed]);
  const display = useMemo(() => resolveOverlaps({ ...base, ...moved }, laidOut, shown), [base, moved, laidOut, shown]);

  // React Flow owns the nodes between renders so that a drag moves the card and measured sizes survive.
  // A node object is replaced only when its position or label changes, so the rest are not measured again.
  // The canvas is drawn once the cards are placed from the saved layout and their loaded sizes, so that its
  // first fit frames them where they stay.
  const [nodes, setNodes] = useState<Node[]>([]);
  const [placed, setPlaced] = useState(false);
  useEffect(() => {
    if (!ready) return;
    setPlaced(true);
    setNodes((previous) => {
      const before = new Map(previous.map((n) => [n.id, n]));
      return datasets.map((d) => {
        const old = before.get(d.name), position = display[d.name], ariaLabel = `Dataset ${d.label}`;
        if (old && (old.dragging || (old.position.x === position.x && old.position.y === position.y && old.ariaLabel === ariaLabel))) return old;
        return { id: d.name, type: "dataset", position, ariaLabel, data: old?.data || {}, measured: old?.measured };
      });
    });
  }, [datasets, display, ready]);
  useEffect(() => {
    if (!fitRequest || !initialized || !nodes.length) return;
    const { target } = fitRequest;
    if (target !== "all" && !nodes.some((n) => n.id === target.id)) return;
    // A field of a card that is opening is framed once the card has its fields.
    if (target !== "all" && target.field && open.includes(target.id) && !opened[target.id]) return;
    // Wait until cards stop changing size (an expanded card, the panel opening) before framing them.
    const timer = setTimeout(() => {
      setFitRequest(null);
      if (target === "all") return void fitView(fitAll());
      const node = getInternalNode(target.id);
      const row = target.field ? node?.internals.handleBounds?.target?.find((h) => h.id === target.field) : null;
      if (!node || !row) return void fitView({ ...fitAll(), nodes: [{ id: target.id }] });
      const { x, y } = node.internals.positionAbsolute;
      fitBounds({ x: x - 200, y: y + row.y - 200, width: (node.measured.width ?? 0) + 400, height: 400 }, fitAll());
    }, 80);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fitRequest, nodes, initialized, fitView, fitBounds, getInternalNode, opened]);

  const select = useCallback((next: Selected) => {
    setPicked(next);
    if (next) setSelection({ kind: next.kind, id: next.id });
  }, [setSelection]);
  const onNodesChange = useCallback((changes: NodeChange[]) => {
    const applied = changes.filter((c) => c.type === "position" || c.type === "dimensions");
    if (applied.length) setNodes((ns) => applyNodeChanges(applied, ns));
    // Enter or Space on a focused card selects it, as a click does.
    const chosen = changes.find((c) => c.type === "select" && c.selected);
    if (chosen && "id" in chosen) select({ kind: "dataset", id: chosen.id });
  }, [select]);

  // Selecting brings the object, its relationships and the datasets at their ends forward.
  const emphasis = useMemo(() => emphasisOf(picked, relationships), [picked, relationships]);
  const edges: Edge[] = useMemo(
    () =>
      // Edges end at the cards' header handles, which always exist; the edge itself finds the field rows.
      relationships.map((r: any) => {
        const near = emphasis?.edges.has(r.name);
        return {
          id: r.name,
          type: "relationship",
          source: r.from,
          target: r.to,
          sourceHandle: CARD_HANDLE,
          targetHandle: CARD_HANDLE,
          label: `${r.label} · ${r.cardinality.replaceAll("_", " ")}${r.from_columns.length > 1 ? ` · ${r.from_columns.length} fields` : ""}`,
          className: picked?.kind === "relationship" && picked.id === r.name ? "selected-edge" : near ? "related" : emphasis ? "dimmed" : undefined,
          zIndex: near ? 1 : 0,
          ...ends(r),
          data: { rel: r.name, from: r.from_columns[0], to: r.to_columns[0] },
        };
      }),
    [relationships, picked, emphasis],
  );

  // Find looks through every dataset of the domain's diagram, focusing on a match that is not shown.
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<Hit | null>(null);
  const search = useModelSearch(query, { min: 1, domain, related: true, kinds: "dataset,field", limit: FIND_LIMIT });
  const hits = useMemo(() => {
    const drawn = new Set(scope.datasets.map((d) => d.name));
    return search.hits.map((h): Hit => {
      const at = selectionFromRef(h.ref)!;
      return { id: at.id, field: at.sub?.split("/")[1] };
    }).filter((h) => drawn.has(h.id));
  }, [search.hits, scope]);
  const step = useRef(-1);
  const onFind = (text: string) => {
    setQuery(text);
    setFound(null);
    step.current = -1;
  };
  const goTo = (by: 1 | -1) => {
    if (!hits.length) return null;
    step.current = (step.current + by + hits.length) % hits.length;
    const hit = hits[step.current];
    const d = scope.datasets.find((x) => x.name === hit.id);
    if (hit.field && d && !content(d, prefs.density, expanded.has(d.name)).fields.some((f: any) => f.name === hit.field))
      setExpanded((current) => new Set(current).add(hit.id));
    if (focus && !datasets.some((x) => x.name === hit.id)) {
      setPrefs({ focus: { ...prefs.focus, [domain]: hit.id } });
      setMoved({});
    }
    setFound(hit);
    select({ kind: "dataset", id: hit.id });
    fitTo(hit);
    return step.current;
  };

  const saveLayout = async (positions: Positions) => {
    if (!canSave || !domain) return false;
    try {
      await api.put(`/api/layout/${encodeURIComponent(domain)}`, { positions });
      return true;
    } catch (e: any) {
      toast("Layout not saved. " + e.message, "err");
      return false;
    }
  };
  const onNodeDragStop = (_: unknown, __: Node, dragged: Node[]) => {
    const next = { ...moved };
    for (const n of dragged) next[n.id] = n.position;
    setMoved(next);
    // Every card shown is saved with the move, so the cards nobody moved stay where everyone sees them.
    // Moves in a focused diagram stay on this screen.
    if (!focus) saveLayout({ ...(saved?.positions || {}), ...base, ...next }).then((ok) => ok && reloadLayout());
  };
  // Arranging replaces the layout everyone in the domain shares, so an editor confirms it and can undo it.
  // Positions of datasets not shown here (such as those only in other change sets) are kept.
  const autoLayout = async () => {
    const previous: Positions = saved?.positions || {};
    if (canSave && Object.keys(fixed).length) {
      const when = saved?.updated_at ? new Date(saved.updated_at).toLocaleString() : null;
      const ok = await confirm({
        title: "Arrange the diagram automatically?",
        message: `This moves all ${datasets.length} datasets for everyone in this domain.` +
          (saved?.updated_by ? ` The current layout was saved by ${saved.updated_by}${when ? ` on ${when}` : ""}.` : "") +
          " You can undo it from the message that follows.",
        action: "Arrange",
      });
      if (!ok) return;
    }
    const before = Object.fromEntries(nodes.map((n) => [n.id, n.position]));
    const arranged = layoutModel({ nodes: boxes, edges: links, fixed: {} });
    setMoved(arranged);
    fitTo("all");
    if (!(await saveLayout({ ...previous, ...arranged }))) return;
    reloadLayout();
    toast("Diagram arranged for everyone in this domain", "ok", { label: "Undo", run: async () => {
      setMoved(before);
      fitTo("all");
      if (await saveLayout(previous)) reloadLayout();
    } });
  };
  const onConnect = (c: Connection) => {
    // A drop on a card's header rather than a field opens the form with that field still to choose.
    const field = (handle: string | null) => (handle && handle !== CARD_HANDLE ? handle : "");
    const pair: [string, string] = [field(c.sourceHandle), field(c.targetHandle)];
    // Fields that a relationship already matches open that relationship rather than starting a second one.
    const same = pair[0] && pair[1] && relationshipJoining(model, c.source, c.target, [pair]);
    setDialog(same ? { relName: same.name } : { dsId: c.source, initial: { to: c.target, match: [pair] } });
  };
  const states = useMemo(() => Object.fromEntries(datasets.map((d) => [d.name, datasetState(model, failing, d.name)])), [datasets, model, failing]);
  const canvas = useMemo(() => ({ model, domain, failing, picked, metrics, keys, cards, opened, density: prefs.density, expanded, toggle, emphasis, found }),
    [model, domain, failing, picked, metrics, keys, cards, opened, prefs.density, expanded, toggle, emphasis, found]);
  const focusLabel = focus ? model.elements.dataset?.[focus]?.label || focus : null;

  return (
    <Page width="full">
      <div className="model-header stack">
        <PageHeader title="Model view" actions={<>
          <Link variant="default" size="small" path="technical" title="Publish a discovered table as a dataset">+ Dataset</Link>
          <Button size="small" onClick={autoLayout} disabled={!!focus}
            title={focus ? "Show all datasets to arrange the layout everyone shares" : undefined}>Auto-layout</Button>
        </>} meta={`${plural(scope.datasets.length, "dataset")} · ${plural(scope.relationships.length, "relationship")}. Select one to see its properties, YAML and JSON.${canSave ? " The layout is saved for everyone in this domain." : ""}`} />
        <ModelToolbar prefs={prefs} setPrefs={setPrefs}>
          <FindBox count={query.trim() && !search.loading ? hits.length : null} more={search.more} onFind={onFind} onStep={goTo} />
          <FocusControl focusLabel={focusLabel} shown={datasets.length} total={scope.datasets.length}
            canFocus={picked?.kind === "dataset" && picked.id !== focus} onFocus={() => picked && setFocus(picked.id)} onShowAll={() => setFocus(null)} />
        </ModelToolbar>
      </div>
      <Markers />
      <div className={`model-workspace ${picked ? "has-selection" : ""}`}>
        <div className="flow" aria-label="Dataset relationships diagram" role="region">
          {placed && <CanvasContext.Provider value={canvas}>
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              onNodesChange={onNodesChange}
              onConnect={onConnect}
              onNodeDragStop={onNodeDragStop}
              onNodeClick={(_, n) => select({ kind: "dataset", id: n.id })}
              onNodeDoubleClick={(_, n) => go(`datasets/${n.id}`)}
              onEdgeClick={(_, e: any) => select({ kind: "relationship", id: e.data.rel })}
              onPaneClick={() => { setPicked(null); setFound(null); }}
              selectNodesOnDrag={false}
              deleteKeyCode={null}
              edgesFocusable={false}
              fitView
              fitViewOptions={firstFit}
              minZoom={0.1}
            >
              <Background />
              <Controls />
              <MiniMap pannable zoomable ariaLabel="Overview of the diagram" nodeClassName={(n) => `minimap-${states[n.id] || "uncertified"}`} />
            </ReactFlow>
          </CanvasContext.Provider>}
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
