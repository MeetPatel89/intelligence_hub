import { createContext, useContext } from "react";
import { Badge } from "../../ui";
import { Check, CircleAlert, RefreshCw, X } from "../../ui/icons";
import { datasetsOf } from "../../model";

export type Selected = { kind: string; id: string } | null;
export type Point = { x: number; y: number };
export type Positions = Record<string, Point>;

/** What the Model view draws for a domain: its datasets, the other domains' datasets they relate to, the
 *  relationships between them and each dataset's metrics. */
export function modelScope(model: any, domain: string) {
  const own = new Set(datasetsOf(model, domain).map((d) => d.name));
  const touching = Object.values<any>(model.elements.relationship || {}).filter((r) => own.has(r.from) || own.has(r.to));
  const linked = new Set(touching.flatMap((r) => [r.from, r.to]));
  const datasets: any[] = datasetsOf(model).filter((d) => own.has(d.name) || linked.has(d.name));
  const shown = new Set(datasets.map((d) => d.name));
  const relationships: any[] = touching.filter((r) => shown.has(r.from) && shown.has(r.to));
  const metrics: Record<string, any[]> = {};
  for (const m of Object.values<any>(model.elements.metric || {})) if (m.dataset && shown.has(m.dataset)) (metrics[m.dataset] ||= []).push(m);
  return { datasets, relationships, metrics };
}

export type DatasetState = "certified" | "uncertified" | "stale" | "failing";

export function datasetState(model: any, failing: Record<string, string[]>, name: string): DatasetState {
  const ref = `dataset:${name}`;
  if (Object.keys(failing).some((r) => r === ref || r.startsWith(`${ref}/`))) return "failing";
  const cert = model.certifications?.[ref], parts = cert?.parts;
  if (cert?.state === "stale" || parts?.stale) return "stale";
  return cert?.state === "certified" && (!parts || parts.certified === parts.total) ? "certified" : "uncertified";
}

const statusIcons = { certified: Check, uncertified: CircleAlert, stale: RefreshCw, failing: X };
export function NodeStatus({ state }: { state: DatasetState }) {
  const Icon = statusIcons[state];
  return <Badge kind={state}><Icon aria-hidden="true" />{state}</Badge>;
}

/** What every card on the canvas reads, so the nodes themselves stay small and stable. */
export type Canvas = {
  model: any;
  domain: string;
  failing: Record<string, string[]>;
  picked: Selected;
  metrics: Record<string, any[]>;
};

export const CanvasContext = createContext<Canvas>(null as any);
export const useCanvas = () => useContext(CanvasContext);
