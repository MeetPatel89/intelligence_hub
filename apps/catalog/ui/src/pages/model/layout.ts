import { Graph, layout } from "@dagrejs/dagre";
import type { Point, Positions } from "./shared";

export type Size = { width: number; height: number };
export type Box = Size & { id: string };
type Rect = Point & Size;

// Card geometry. These mirror --card-width, --card-head-h, --card-line-h and --card-row-h in tokens.css,
// which fix the card's parts to these sizes so that the layout can be computed before anything is drawn.
export const CARD = { width: 260, border: 2, head: 36, line: 24, row: 26, metricsPad: 9 };
const RANK_GAP = 140;     // between columns of a component: room for edges and their crow's feet
const STACK_GAP = 36;     // between cards in one column
const COMPONENT_GAP = 96; // between unrelated groups
const MIN_COLUMN = 1000;  // a column wraps only when it is taller than this and than a balanced group would be

/** The height of a card with `rows` field rows (including any footer rows) and `metrics` metric rows. */
export function cardSize(rows: number, metrics: number): Size {
  return { width: CARD.width, height: CARD.border + CARD.head + CARD.line + rows * CARD.row + (metrics ? CARD.metricsPad + metrics * CARD.line : 0) };
}

const overlaps = (a: Rect, b: Rect, gap: number) =>
  a.x < b.x + b.width + gap && b.x < a.x + a.width + gap && a.y < b.y + b.height + gap && b.y < a.y + a.height + gap;

/** Groups of datasets connected by relationships, each sorted by id, largest first, then by first id. */
function components(nodes: Box[], edges: { source: string; target: string }[]): Box[][] {
  const parent = new Map(nodes.map((n) => [n.id, n.id]));
  const find = (id: string): string => {
    while (parent.get(id) !== id) id = parent.get(id)!;
    return id;
  };
  for (const e of edges) if (parent.has(e.source) && parent.has(e.target)) parent.set(find(e.source), find(e.target));
  const groups = new Map<string, Box[]>();
  for (const n of nodes) {
    const root = find(n.id);
    groups.set(root, [...(groups.get(root) || []), n]);
  }
  return [...groups.values()].sort((a, b) => b.length - a.length || (a[0].id < b[0].id ? -1 : 1));
}

/**
 * One connected group laid out left to right, the many side of each relationship left of the one side.
 * Dagre chooses the columns and the order within them to keep crossings down. A column taller than the
 * group should be wraps into several, so a fact with forty dimensions does not become one tall strip.
 */
function layoutComponent(nodes: Box[], edges: { source: string; target: string }[]): Positions {
  if (nodes.length === 1) return { [nodes[0].id]: { x: 0, y: 0 } };
  const g = new Graph();
  g.setGraph({ rankdir: "LR", nodesep: STACK_GAP, ranksep: RANK_GAP });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: n.width, height: n.height });
  for (const e of edges) if (e.source !== e.target && g.hasNode(e.source) && g.hasNode(e.target)) g.setEdge(e.source, e.target);
  layout(g);

  const ranks = new Map<number, Box[]>();
  for (const n of nodes) {
    const x = Math.round(g.node(n.id).x);
    ranks.set(x, [...(ranks.get(x) || []), n]);
  }
  const area = nodes.reduce((sum, n) => sum + (n.width + RANK_GAP) * (n.height + STACK_GAP), 0);
  const tallest = Math.max(...nodes.map((n) => n.height));
  const limit = Math.max(tallest, MIN_COLUMN, Math.sqrt(area * 10 / 16));

  const columns: { boxes: Box[]; height: number; width: number }[][] = [];
  for (const x of [...ranks.keys()].sort((a, b) => a - b)) {
    const ordered = ranks.get(x)!.sort((a, b) => g.node(a.id).y - g.node(b.id).y);
    const rank: { boxes: Box[]; height: number; width: number }[] = [];
    let current = { boxes: [] as Box[], height: 0, width: 0 };
    for (const n of ordered) {
      const height = current.boxes.length ? current.height + STACK_GAP + n.height : n.height;
      if (current.boxes.length && height > limit) {
        rank.push(current);
        current = { boxes: [], height: 0, width: 0 };
      }
      current.height = current.boxes.length ? current.height + STACK_GAP + n.height : n.height;
      current.width = Math.max(current.width, n.width);
      current.boxes.push(n);
    }
    rank.push(current);
    columns.push(rank);
  }
  const height = Math.max(...columns.flat().map((c) => c.height));
  const out: Positions = {};
  let x = 0;
  for (const rank of columns) {
    for (const column of rank) {
      // Each column is centred on the group, so a fact sits level with the middle of its dimensions.
      let y = Math.round((height - column.height) / 2);
      for (const n of column.boxes) {
        out[n.id] = { x, y };
        y += n.height + STACK_GAP;
      }
      x += column.width + STACK_GAP * 2;
    }
    x += RANK_GAP - STACK_GAP * 2;
  }
  return out;
}

/** Packs groups into rows towards a 16:10 block, largest first, so unrelated datasets form a grid. */
function pack(groups: { positions: Positions; size: Size }[]): Positions[] {
  const area = groups.reduce((sum, g) => sum + (g.size.width + COMPONENT_GAP) * (g.size.height + COMPONENT_GAP), 0);
  const width = Math.max(...groups.map((g) => g.size.width), Math.sqrt(area * 16 / 10));
  const out: Positions[] = [];
  let x = 0, y = 0, rowHeight = 0;
  for (const g of groups) {
    if (x > 0 && x + g.size.width > width) {
      x = 0;
      y += rowHeight + COMPONENT_GAP;
      rowHeight = 0;
    }
    const shifted: Positions = {};
    for (const [id, p] of Object.entries(g.positions)) shifted[id] = { x: p.x + x, y: p.y + y };
    out.push(shifted);
    x += g.size.width + COMPONENT_GAP;
    rowHeight = Math.max(rowHeight, g.size.height);
  }
  return out;
}

function bounds(positions: Positions, size: (id: string) => Size): Rect {
  const ids = Object.keys(positions);
  const left = Math.min(...ids.map((id) => positions[id].x)), top = Math.min(...ids.map((id) => positions[id].y));
  const right = Math.max(...ids.map((id) => positions[id].x + size(id).width));
  const bottom = Math.max(...ids.map((id) => positions[id].y + size(id).height));
  return { x: left, y: top, width: right - left, height: bottom - top };
}

/**
 * Positions for every dataset not in `fixed`. Fixed positions (the saved layout) never move. A new dataset
 * related to a placed one goes beside it, right of it when it is the one side, and slides down until it
 * overlaps nothing; groups with no placed dataset are laid out and packed below what is already placed.
 * The result depends only on the inputs, so everyone sees the same default layout.
 */
export function layoutModel({ nodes, edges, fixed }: {
  nodes: Box[];
  edges: { source: string; target: string }[]; // from (many side) -> to
  fixed: Positions;
}): Positions {
  const sorted = [...nodes].sort((a, b) => (a.id < b.id ? -1 : 1));
  const byId = new Map(sorted.map((n) => [n.id, n]));
  const links = edges.filter((e) => e.source !== e.target && byId.has(e.source) && byId.has(e.target))
    .sort((a, b) => (a.source + "\0" + a.target < b.source + "\0" + b.target ? -1 : 1));
  const placed: Positions = {};
  for (const n of sorted) if (fixed[n.id]) placed[n.id] = fixed[n.id];
  const occupied: Rect[] = Object.entries(placed).map(([id, p]) => ({ ...p, ...byId.get(id)! }));
  const out: Positions = {};

  const groups = components(sorted, links);
  const fresh: Box[][] = [];
  for (const group of groups) {
    if (!group.some((n) => placed[n.id])) {
      fresh.push(group);
      continue;
    }
    // Grow outward from the placed datasets, one relationship at a time.
    const waiting = new Set(group.filter((n) => !placed[n.id]).map((n) => n.id));
    while (waiting.size) {
      const link = links.find((e) => (placed[e.source] && waiting.has(e.target)) || (placed[e.target] && waiting.has(e.source)));
      if (!link) break; // not reachable from a placed dataset through this group's relationships
      const toRight = !!placed[link.source];
      const anchorId = toRight ? link.source : link.target, id = toRight ? link.target : link.source;
      const anchor = { ...placed[anchorId], ...byId.get(anchorId)! }, box = byId.get(id)!;
      const spot: Rect = { x: toRight ? anchor.x + anchor.width + RANK_GAP : anchor.x - box.width - RANK_GAP, y: anchor.y, ...box };
      while (occupied.some((r) => overlaps(spot, r, STACK_GAP / 2))) spot.y += CARD.row;
      placed[id] = out[id] = { x: spot.x, y: spot.y };
      occupied.push(spot);
      waiting.delete(id);
    }
    if (waiting.size) fresh.push(group.filter((n) => waiting.has(n.id)));
  }
  if (!fresh.length) return out;

  const laid = fresh.map((group) => {
    const names = new Set(group.map((n) => n.id));
    const positions = layoutComponent(group, links.filter((e) => names.has(e.source) && names.has(e.target)));
    const box = bounds(positions, (id) => byId.get(id)!);
    return { positions, size: { width: box.width, height: box.height } };
  });
  const origin = occupied.length ? (() => {
    const all = bounds(Object.fromEntries(occupied.map((r, i) => [String(i), r])), (i) => occupied[Number(i)]);
    return { x: all.x, y: all.y + all.height + COMPONENT_GAP * 2 };
  })() : { x: 0, y: 0 };
  for (const block of pack(laid))
    for (const [id, p] of Object.entries(block)) out[id] = { x: Math.round(origin.x + p.x), y: Math.round(origin.y + p.y) };
  return out;
}

/**
 * Display positions for cards shown larger than the layout assumed (more detail, or a card expanded): a card
 * that now overlaps one above it, which it did not at the layout's sizes, moves down below it. Overlaps a
 * person arranged on purpose are left alone. Only the display changes; the saved layout does not.
 */
export function resolveOverlaps(positions: Positions, laidOut: Record<string, Size>, shown: Record<string, Size>): Positions {
  const ids = Object.keys(positions).filter((id) => laidOut[id] && shown[id])
    .sort((a, b) => positions[a].y - positions[b].y || positions[a].x - positions[b].x || (a < b ? -1 : 1));
  if (ids.every((id) => shown[id].height <= laidOut[id].height)) return positions;
  const out: Positions = { ...positions };
  const done: string[] = [];
  for (const id of ids) {
    const p = { ...positions[id] };
    for (let moved = true; moved;) {
      moved = false;
      for (const other of done) {
        const above = { ...out[other], ...shown[other] };
        if (!overlaps(above, { ...p, ...shown[id] }, 0)) continue;
        if (overlaps({ ...positions[other], ...laidOut[other] }, { ...positions[id], ...laidOut[id] }, 0)) continue;
        p.y = above.y + above.height + STACK_GAP;
        moved = true;
      }
    }
    out[id] = p;
    done.push(id);
  }
  return out;
}
