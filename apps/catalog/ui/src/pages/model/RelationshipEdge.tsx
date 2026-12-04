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
