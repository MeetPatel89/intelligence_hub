import type { Positions } from "./shared";

/** Layered default layout: the one side of a relationship sits one column right of its many side,
 *  and datasets in the same column are stacked, so edges do not run behind cards. */
export function layeredLayout(datasets: any[], relationships: any[], metrics: Record<string, any[]>): Positions {
  const depth: Record<string, number> = Object.fromEntries(datasets.map((d) => [d.name, 0]));
  for (let pass = 0; pass < datasets.length; pass++)
    for (const r of relationships)
      if (r.to in depth && r.from in depth && r.to !== r.from && depth[r.to] < depth[r.from] + 1 && depth[r.from] + 1 < datasets.length)
        depth[r.to] = depth[r.from] + 1;
  const nextY: Record<number, number> = {};
  const out: Positions = {};
  for (const d of datasets) {
    const col = depth[d.name];
    const count = (metrics[d.name] || []).length;
    out[d.name] = { x: 40 + col * 520, y: nextY[col] ?? 40 };
    nextY[col] = out[d.name].y + 90 + (d.fields.length + count) * 26 + 50;
  }
  return out;
}
