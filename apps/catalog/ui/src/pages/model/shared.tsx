import { createContext, useCallback, useContext, useState } from "react";
import { Badge } from "../../ui";
import { Check, CircleAlert, CircleDashed, RefreshCw, X } from "../../ui/icons";
import { datasetsOf } from "../../model";
import { useApp } from "../../state";

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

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

export type DatasetState = "certified" | "uncertified" | "unreviewed" | "stale" | "failing";

export function datasetState(model: any, failing: Record<string, string[]>, name: string): DatasetState {
  const ref = `dataset:${name}`;
  if (Object.keys(failing).some((r) => r === ref || r.startsWith(`${ref}/`))) return "failing";
  const cert = model.certifications?.[ref], parts = cert?.parts;
  if (cert?.state === "stale" || parts?.stale) return "stale";
  // Published by an import or written by a model, and no person has accepted it or one of its fields since.
  if (cert?.state === "unreviewed" || parts?.unreviewed) return "unreviewed";
  return cert?.state === "certified" && (!parts || parts.certified === parts.total) ? "certified" : "uncertified";
}

const statusIcons = { certified: Check, uncertified: CircleAlert, unreviewed: CircleDashed, stale: RefreshCw, failing: X };
export function NodeStatus({ state }: { state: DatasetState }) {
  const Icon = statusIcons[state];
  return <Badge kind={state}><Icon aria-hidden="true" />{state}</Badge>;
}

export type Density = "compact" | "keys" | "all";
export const DENSITIES: Record<string, Density> = { Compact: "compact", Keys: "keys", All: "all" };

/** The fields of each dataset that identify a row or that a relationship matches. */
export function keyFields(datasets: any[], relationships: any[]): Record<string, Set<string>> {
  const out: Record<string, Set<string>> = {};
  for (const d of datasets) out[d.name] = new Set([...d.primary_key, ...(d.unique_keys || []).flat()]);
  for (const r of relationships) {
    r.from_columns.forEach((c: string) => out[r.from]?.add(c));
    r.to_columns.forEach((c: string) => out[r.to]?.add(c));
  }
  return out;
}

const FALLBACK_ROWS = 5;     // fields shown for a dataset with no key or related field
const SHOW_ALL_UNDER = 3;    // hiding fewer fields than this saves too little to be worth a toggle
const METRICS_LISTED = 3;    // more metrics than this fold into one row

/** What a card draws before it is opened (POST /api/model/cards): a small dataset's fields, else its key,
 *  matched and first fields. */
export type Card = { fields: any[]; field_count: number };

export type CardContent = {
  compact: boolean;
  fields: any[];
  hidden: number;            // fields not shown
  hint: boolean;             // "no ID field set": rows were chosen without a key
  footer: "more" | "fewer" | null;
  metrics: "list" | "count" | null;
  rows: number;              // field, hint and footer rows, for the card's height
  metricRows: number;
};

/**
 * What a card shows. Compact: name and counts only. Keys: identifying and related fields, else the answer
 * columns or the first few fields, then a "+N more fields" row. All, or an expanded card: everything.
 * Cards from other domains are compact unless everything is shown. `whole` is every field of the dataset, once
 * an opened card has read it; until then the card shows the fields it has.
 */
export function cardContent(d: any, card: Card | undefined, whole: any[] | undefined, keys: Set<string> | undefined,
    metricCount: number, density: Density, expanded: boolean, foreign: boolean): CardContent {
  const total = whole ? whole.length : card?.field_count ?? 0, known: any[] = whole ?? card?.fields ?? [];
  const metrics = metricCount === 0 ? null : expanded || density === "all" || metricCount <= METRICS_LISTED ? "list" : "count";
  const metricRows = metrics === "list" ? metricCount : metrics === "count" ? 1 : 0;
  if (!expanded && (density === "compact" || (foreign && density !== "all")))
    return { compact: true, fields: [], hidden: total, hint: false, footer: null, metrics: null, rows: 0, metricRows: 0 };
  let fields = known, hint = false;
  if (!expanded && density === "keys") {
    fields = known.filter((f: any) => keys?.has(f.name));
    if (!fields.length) {
      const answer = new Set<string>(d.settings?.default_columns || []);
      const chosen = known.filter((f: any) => answer.has(f.name));
      fields = (chosen.length ? chosen : known).slice(0, FALLBACK_ROWS);
      hint = d.primary_key.length === 0;
    }
    if (known.length === total && total - fields.length < SHOW_ALL_UNDER) fields = known, hint = false;
  }
  const hidden = total - fields.length;
  const footer = hidden > 0 ? "more" : expanded && density !== "all" ? "fewer" : null;
  return { compact: false, fields, hidden, hint, footer, metrics, rows: fields.length + (hint ? 1 : 0) + (footer ? 1 : 0), metricRows };
}

/** The dataset a domain's diagram is focused on: absent means the default, null means show everything. */
export type ViewPrefs = { density: Density; legend: boolean; focus: Record<string, string | null> };
const DEFAULT_PREFS: ViewPrefs = { density: "keys", legend: false, focus: {} };

/** This person's Model view preferences, kept in the browser: they never change the shared layout. */
export function useViewPrefs(): [ViewPrefs, (patch: Partial<ViewPrefs>) => void] {
  const { status } = useApp();
  const key = `${status.profile}.modelView`;
  const [prefs, setPrefs] = useState<ViewPrefs>(() => {
    try { return { ...DEFAULT_PREFS, ...JSON.parse(localStorage.getItem(key) || "{}") }; }
    catch { return DEFAULT_PREFS; }
  });
  const update = useCallback((patch: Partial<ViewPrefs>) => setPrefs((current) => {
    const next = { ...current, ...patch };
    try { localStorage.setItem(key, JSON.stringify(next)); }
    catch { /* Preferences last for the visit when storage is full or disabled. */ }
    return next;
  }), [key]);
  return [prefs, update];
}

/** A domain with more datasets than this opens focused on one dataset and its neighbours. */
export const FOCUS_OVER = 60;

/** The dataset most relationships touch, preferring the domain's own: where a large diagram opens. */
export function mostConnected(datasets: any[], relationships: any[], domain: string): string | null {
  const degree: Record<string, number> = {};
  for (const r of relationships) for (const end of new Set([r.from, r.to])) degree[end] = (degree[end] || 0) + 1;
  const ranked = [...datasets].sort((a, b) => Number(b.domain === domain) - Number(a.domain === domain)
    || (degree[b.name] || 0) - (degree[a.name] || 0) || (a.name < b.name ? -1 : 1));
  return ranked[0]?.name ?? null;
}

/** A dataset, the datasets it relates to, and the relationships among them. */
export function neighbourhood(datasets: any[], relationships: any[], focus: string) {
  const names = new Set([focus]);
  for (const r of relationships) if (r.from === focus || r.to === focus) names.add(r.from).add(r.to);
  return {
    datasets: datasets.filter((d) => names.has(d.name)),
    relationships: relationships.filter((r) => names.has(r.from) && names.has(r.to)),
  };
}

/** What the selection brings forward: the selected object, its relationships and the datasets at their ends. */
export type Emphasis = { nodes: Set<string>; edges: Set<string> } | null;

export function emphasisOf(picked: Selected, relationships: any[]): Emphasis {
  if (!picked) return null;
  const nodes = new Set<string>(), edges = new Set<string>();
  for (const r of relationships) {
    const hit = picked.kind === "relationship" ? r.name === picked.id : r.from === picked.id || r.to === picked.id;
    if (hit) edges.add(r.name), nodes.add(r.from), nodes.add(r.to);
  }
  if (picked.kind === "dataset") nodes.add(picked.id);
  return nodes.size ? { nodes, edges } : null;
}

export type Hit = { id: string; field?: string };

/** The most matches Find steps through; a longer list says so and asks for a narrower text. */
export const FIND_LIMIT = 50;

/** What every card on the canvas reads, so the nodes themselves stay small and stable. */
export type Canvas = {
  model: any;
  domain: string;
  failing: Record<string, string[]>;
  picked: Selected;
  metrics: Record<string, any[]>;
  keys: Record<string, Set<string>>;
  cards: Record<string, Card>;
  /** Every field of the datasets whose cards are open and have been read whole. */
  opened: Record<string, { digest?: string; fields: any[] }>;
  density: Density;
  expanded: Set<string>;
  toggle: (id: string) => void;
  emphasis: Emphasis;
  found: Hit | null;
};

export const CanvasContext = createContext<Canvas>(null as any);
export const useCanvas = () => useContext(CanvasContext);
