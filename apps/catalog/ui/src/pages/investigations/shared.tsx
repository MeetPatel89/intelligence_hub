// What the pages of an investigation share: the shapes the server sends (catalog_api.investigations), the words for
// how one ended, and the link that starts one from a metric or a dataset.
import { RefLink } from "../../components";
import { useApp } from "../../state";
import { Badge, Link, type Tone } from "../../ui";
import { Bot } from "../../ui/icons";
import { qs } from "../../api";

export type Head = { id: string; ref: string; label: string; question: string; status: string; asked_at: string };
/** An investigation in the person's list. `withheld` says why the rest of it is not told: its repository closed. */
export type Listed = Head & { agent?: string; repository?: string; withheld?: string };
export type Asset = { name: string; path: string };
export type FileUsed = { path: string; link: string; kind: string; name: string; reason: string };
export type Definition = { id: string; kind: string; label: string; state: string; partly: string };
export type Limits = { reads: number; seconds: number };
export type ModelUsed = { id: string | null; whose: "deployment" | "own" };
export type Commit = { id: string; branch: string; commit: string; link: string };
export type Point = {
  text: string; about: string; label: string; kind: string; role: string;
  question: { id: string; status: string; answer: string | null } | null;
};
/** What an answer says, and the ids it cites. `missing` are those the run did not have. */
export type Statement = { text: string; cites: string[]; missing: string[]; verified: boolean };
export type Investigation = Head & {
  withheld?: string; reason: string; repository: Commit; agent: Asset & { id: string }; skills: Asset[]; directory: string; targets: string[];
  files: (FileUsed & { commit: string })[]; evidence: (Definition & { how: "given" | "read"; now: "same" | "changed" | "gone" })[];
  statements: Statement[]; names: Record<string, string>; open_points: Point[];
  reads: { tool: string; id: string; label: string; status: "read" | "refused"; reason: string; ms: number }[];
  tools: string[]; model: ModelUsed; runtime: string; limits: Limits; catalog_version: number | null;
  usage: { model_calls: number; tokens: number; cost_micro_usd: number | null; ms: number } | null;
};

/** How an investigation stands, in words, and what a person can do about it where it has no answer. */
export const STATUS: Record<string, { label: string; tone: Tone; means?: string }> = {
  ok: { label: "Answered", tone: "success" },
  unanswered: { label: "Not answered", tone: "warning" },
  running: { label: "Running", tone: "draft" },
  limit: { label: "Reached a limit", tone: "warning" },
  stopped: { label: "Stopped", tone: "neutral" },
  error: { label: "Failed", tone: "danger" },
  interrupted: { label: "Interrupted", tone: "danger", means: "The server stopped before this run ended, so there is no answer." },
};
export function Status({ status }: { status: string }) {
  const { label, tone } = STATUS[status] || { label: status, tone: "neutral" as Tone };
  return <Badge tone={tone}>{label}</Badge>;
}

const LINEAGE = "lineage:";
const KIND: Record<string, string> = { metric: "Metric", dataset: "Dataset", field: "Field", relationship: "Relationship", value_mapping: "Value mapping",
  verified_query: "Verified query", concept: "Concept", lineage: "What it rests on and what uses it" };
export const kindOf = (ref: string) => KIND[ref.startsWith(LINEAGE) ? "lineage" : ref.includes("/fields/") ? "field" : ref.split(":")[0]] || "";
/** What an id stands for, by the name people use. */
export const definition = (id: string, label: string) => id.startsWith(LINEAGE) ? `Lineage of ${label}` : label;
/** The same as a link to where the catalog shows it. */
export function DefinitionLink({ id, label, className }: { id: string; label: string; className?: string }) {
  return <RefLink targetRef={id.startsWith(LINEAGE) ? id.slice(LINEAGE.length) : id} className={className} title={kindOf(id)}>{definition(id, label)}</RefLink>;
}
/** Said of a run that has no tool: it answers from what it is given at the start. */
export const CONTEXT_ONLY = "Context only";

export const several = (n: number, one: string, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
export const time = (seconds: number) => seconds % 60 ? several(seconds, "second") : several(seconds / 60, "minute");
/** The chat model that receives everything, and whose account it runs on. */
export const whoseModel = (model: ModelUsed) => `${model.id}, ${model.whose === "own" ? "on your own GitHub Copilot" : "this deployment's chat model"}`;

/** The address that starts an investigation: about a definition, with these files picked, or as an earlier one was. */
export const startPath = (from: { about?: string; repository?: string; agent?: string; skill?: string; from?: string } = {}) => "investigations/new" + qs(from);

/** Starts an investigation of a published metric or dataset. Nothing where the app lists no repositories. */
export function InvestigateLink({ about }: { about: string }) {
  const { status, model } = useApp();
  // Only what is published has a state of certification, and only that can be investigated.
  if (!status?.repositories || !/^(metric|dataset):/.test(about) || !model.certifications?.[about]) return null;
  return <Link variant="default" size="small" path={startPath({ about })}><Bot aria-hidden="true" />Investigate</Link>;
}
