import type { CSSProperties, ReactNode } from "react";
import { Badge, type Tone } from "./ui";
import { duration } from "./usage";

export type Branch<T> = { index: number; item: T; parent?: Branch<T>; hasChildren: boolean; hasSibling: boolean };

/** Keep recording order. A later sibling extends its parent's guide through the preceding subtree. */
export function branches<T extends { depth: number }>(items: T[]): Branch<T>[] {
  const path: Branch<T>[] = [];
  return items.map((item, index) => {
    const parent = path[item.depth - 1];
    if (parent) parent.hasChildren = true;
    if (path[item.depth]) path[item.depth].hasSibling = true;
    const branch = { index, item, parent, hasChildren: false, hasSibling: false };
    path.length = item.depth;
    path.push(branch);
    return branch;
  });
}

export function ancestors<T>(branch: Branch<T> | undefined) {
  const path: Branch<T>[] = [];
  for (let node = branch?.parent; node; node = node.parent) path.push(node);
  return path.reverse();
}

/** Indent the label alone. Guides stretch from row to row, including across wrapped labels. */
export function StepLabel<T>({ branch, icon, children, parentName, as: Tag = "span" }: {
  branch: Branch<T>; icon?: ReactNode; children: ReactNode; parentName?: string; as?: "div" | "span";
}) {
  const guides: ReactNode[] = [];
  for (let node = branch; node.parent; node = node.parent) {
    guides.push(<span key={guides.length} className={`step-line${node === branch ? " elbow" : ""}${node.hasSibling ? " continued" : ""}`} />);
  }
  return <Tag className={`step-label${branch.hasChildren ? " group" : ""}`} style={{ "--level": guides.length } as CSSProperties}>
    <span className="step-guides" aria-hidden="true">
      {guides.reverse()}
      <span className="step-node">{icon || <span className="step-dot" />}</span>
    </span>
    {children}
    {parentName && <span className="sr-only"> Nested under {parentName}</span>}
  </Tag>;
}

const ENDED: Record<string, [string, Tone]> = {
  error: ["failed", "danger"], limit: ["limit reached", "warning"], stopped: ["stopped", "neutral"],
};

export function StepStatus({ status }: { status: string }) {
  const state = ENDED[status];
  return state ? <Badge tone={state[1]}>{state[0]}</Badge> : null;
}

export function TimeAxis({ total }: { total: number }) {
  return <span className="time-axis" aria-hidden="true">
    <span>0</span><span>{duration(total / 2)}</span><span>{duration(total)}</span>
  </span>;
}

export function TimeBar({ step, total, group }: {
  step: { start_ms: number; duration_ms: number | null; status: string }; total: number; group: boolean;
}) {
  return <span className={`time-track ${step.status}${group ? " group" : ""}`} aria-hidden="true">
    {step.duration_ms != null && <span className="time-bar" style={{
      "--offset": `${step.start_ms / total * 100}%`, "--share": `${step.duration_ms / total * 100}%`,
    } as CSSProperties} />}
  </span>;
}
