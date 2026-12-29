// What the data dictionary pages share: the choices of an import, and how its counts are said.
import { count, listOf } from "../dataset/shared";

/** What the person importing chooses, sent beside the file (`Choices` of /api/dictionary). */
export type Choices = {
  scope: "dictionary" | "everything"; domains: string[] | null; rest_domain: string; publish: "now" | "review";
  restore: boolean; fill: boolean; mapping: Record<string, Record<string, string>>; default_domain: string;
};

/** The states of a model's work on an import in which it is still at work (`imports.WORKING`). */
export const WORKING = ["queued", "running", "stopping"];

const KINDS: [string, string, string][] = [
  ["domain", "domain", "domains"], ["dataset", "dataset", "datasets"], ["field", "field", "fields"],
  ["relationship", "relationship", "relationships"], ["verified_query", "query example", "query examples"],
];

/** "1 domain, 3 datasets, 10 fields and 2 relationships", every kind, in that order whatever order the counts came in. */
export function kindsText(counts: Record<string, number> | undefined): string {
  const known = KINDS.filter(([kind]) => counts?.[kind]).map(([kind, one, many]) => count(counts![kind], one, many));
  const other = Object.entries(counts || {}).filter(([kind, n]) => n && !KINDS.some(([known]) => known === kind))
    .map(([kind, n]) => count(n, kind.replaceAll("_", " ")));
  // Every kind is said: there are five, and a count left out is one nobody can check against the file.
  const all = [...known, ...other];
  return all.length > 4 ? `${all.slice(0, -1).join(", ")} and ${all[all.length - 1]}` : listOf(all);
}

export const megabytes = (bytes: number) => `${Math.round(bytes / 2 ** 20).toLocaleString()} MB`;
export const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** The page of one import: tables published together belong to the Technical catalog, where they were picked. */
export const importPath = (record: { id: string; kind?: string }) =>
  record.kind === "tables" ? `technical/published/${record.id}` : `dictionary/${record.id}`;

/** What an import made, in a few words, from its record. */
export function madeText(record: any): string {
  if (record.kind === "describe") return "Describe with AI";
  if (record.version) return `Published as v${record.version}`;
  if (record.change_set_id) return `For review in ${record.change_set_id}`;
  return record.kind === "tables" ? "Nothing to publish" : "Nothing to import";
}

/** How far a model's work on an import is, in a few words. */
export function fillText(record: any): string {
  const fill = record.fill || {};
  const of = fill.total ? `${(fill.done || 0).toLocaleString()} of ${count(fill.total, "dataset")}` : "";
  switch (record.fill_state) {
    case "queued": return "AI fill-in is about to start";
    case "running": return `AI fill-in at work: ${of}`;
    case "stopping": return `AI fill-in is stopping: ${of}`;
    case "done": return `AI fill-in finished: ${count(fill.written || 0, "text")} written`;
    case "stopped": return `AI fill-in stopped at ${of}`;
    case "budget": return `AI fill-in reached its budget at ${of}`;
    case "failed": return `AI fill-in failed at ${of}`;
    case "interrupted": return `AI fill-in was interrupted at ${of}`;
    default: return "";
  }
}
