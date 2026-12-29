import { memo } from "react";
import { BaseEdge, Position, getSmoothStepPath, useInternalNode, type EdgeProps, type InternalNode } from "@xyflow/react";

/** The handle id every card has in its header, whatever fields it shows, so that an edge always has an end. */
export const CARD_HANDLE = "*";

/** Crow's-foot ends: many (fork), exactly one (two bars), zero or one (circle and bar). Drawn in the text colour. */
export function Markers() {
  const common = { viewBox: "0 0 20 20", markerWidth: 20, markerHeight: 20, refX: 19, refY: 10, orient: "auto-start-reverse" as const, markerUnits: "userSpaceOnUse" as const };
  return <svg className="model-markers" aria-hidden="true" width="0" height="0">
    <defs>
      <marker id="card-many" {...common}><path d="M19 10 L5 10 M19 3 L9 10 L19 17" className="marker-line" /></marker>
      <marker id="card-one" {...common}><path d="M19 10 L3 10 M13 4 L13 16 M9 4 L9 16" className="marker-line" /></marker>
      <marker id="card-optional" {...common}><path d="M19 10 L13 10 M13 4 L13 16" className="marker-line" /><circle cx="7" cy="10" r="3.5" className="marker-line marker-fill" /></marker>
    </defs>
  </svg>;
}

export function ends(r: any) {
  // `from` is the many side in Apache Ossie; the one side is optional when unmatched rows are kept.
  const one = r.join_type === "left_outer" ? "card-optional" : "card-one";
  return {
    markerStart: r.cardinality === "one_to_one" ? "card-one" : "card-many",
    markerEnd: r.cardinality === "many_to_many" ? "card-many" : one,
  };
}

const TURN_NEAR_TARGET = 36; // half the gap between wrapped columns (layout.ts)

export type RelationshipEdgeData = { rel: string; from: string; to: string };

/** Where an edge meets a card: the field's row on that side when the row is shown, else the card's header. */
function anchor(node: InternalNode, field: string, side: Position) {
  const bounds = node.internals.handleBounds;
  // Each field row has a target handle on its left and a source handle on its right.
  const list = side === Position.Left ? bounds?.target : bounds?.source;
  const handle = list?.find((h) => h.id === field) || list?.find((h) => h.id === CARD_HANDLE);
  const { x, y } = node.internals.positionAbsolute;
  const width = node.measured?.width ?? 0;
  if (!handle) return { x: x + (side === Position.Left ? 0 : width), y: y + 18 };
  return { x: x + handle.x + (side === Position.Left ? 0 : handle.width), y: y + handle.y + handle.height / 2 };
}

/**
 * A relationship drawn between the facing sides of its two cards with right-angled segments, ending at the
 * first matched field's row when it is shown. The label stays hidden until the edge is hovered or selected.
 */
export const RelationshipEdge = memo(function RelationshipEdge({ source, target, data, markerStart, markerEnd, label, interactionWidth }: EdgeProps) {
  const s = useInternalNode(source), t = useInternalNode(target);
  if (!s || !t) return null;
  const { from, to } = data as RelationshipEdgeData;
  const sx = s.internals.positionAbsolute.x, sw = s.measured?.width ?? 0;
  const tx = t.internals.positionAbsolute.x, tw = t.measured?.width ?? 0;
  // Leave from the side that faces the other card; cards above one another are joined on their right.
  const [sourcePosition, targetPosition] = tx > sx + sw + 24 ? [Position.Right, Position.Left]
    : sx > tx + tw + 24 ? [Position.Left, Position.Right] : [Position.Right, Position.Right];
  const a = anchor(s, from, sourcePosition), b = anchor(t, to, targetPosition);
  // Turn in the gap just before the target card. The run along the target's row is then short and never
  // passes behind a card between the two, where it would look as if it ended at that card's handles.
  const facing = sourcePosition !== targetPosition && Math.abs(b.x - a.x) > TURN_NEAR_TARGET * 4;
  const centerX = facing ? b.x + (targetPosition === Position.Left ? -TURN_NEAR_TARGET : TURN_NEAR_TARGET) : undefined;
  const [path, labelX, labelY] = getSmoothStepPath({
    sourceX: a.x, sourceY: a.y, sourcePosition, targetX: b.x, targetY: b.y, targetPosition, borderRadius: 10, offset: 28, centerX,
  });
  return <BaseEdge path={path} markerStart={markerStart} markerEnd={markerEnd} label={label} labelX={labelX} labelY={labelY}
    labelBgPadding={[6, 3]} labelBgBorderRadius={4} interactionWidth={interactionWidth} />;
});
