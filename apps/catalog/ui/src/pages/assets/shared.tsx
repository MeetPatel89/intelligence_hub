// What the Agent assets page says of a file a team keeps in Git: its kind, whether it can be used, and where it is.
import { qs } from "../../api";
import { Badge, type Tone } from "../../ui";
import { ExternalLink } from "../../ui/icons";

export type AssetRow = {
  key: string; repository: string; kind: string; name: string; path: string; item: string; description: string;
  state: string; reason: string | null; link: string;
};
export type Snapshot = {
  commit: string; branch: string; read_at: string; read_by: string | null; link: string;
  changes: { added: number; changed: number; removed: number };
  changed: { change: string; kind: string; path: string; item: string; name: string; state: string }[];
  problems: { code: string; message: string }[];
};
export type RepositoryRow = {
  id: string; address: string; branch: string; access: string; tools: Record<string, string>; snapshot: Snapshot | null;
  usable: boolean; syncing: boolean; counts: { kind: string; state: string; count: number }[];
  tried_at: string | null; tried_by: string | null; error: { kind: string; message: string } | null;
};
export type Listing = {
  on: boolean; problem: string | null; setting: string; reads: Record<string, string>; items: RepositoryRow[];
  profile: { id: string; label: string; read_on: string; coverage: [string, string][] };
};

export const KINDS: Record<string, { one: string; many: string }> = {
  agent: { one: "Agent", many: "Agents" }, instruction: { one: "Instruction", many: "Instructions" }, skill: { one: "Skill", many: "Skills" },
  mcp_server: { one: "MCP server", many: "MCP servers" }, prompt: { one: "Prompt file", many: "Prompt files" },
  file: { one: "Included file", many: "Included files" },
};
export const STATES: Record<string, { label: string; tone: Tone; means: string }> = {
  ready: { label: "Ready", tone: "success", means: "An investigation can use it." },
  listed: { label: "Listed only", tone: "neutral", means: "It is shown and takes no part in a run." },
  incompatible: { label: "Incompatible", tone: "warning", means: "It is well formed, and not for use here." },
  invalid: { label: "Invalid", tone: "danger", means: "It cannot be read as what it is." },
};

export const when = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
/** A repository's id without its server: data/agent-files. */
export const shortName = (repository: string) => repository.split("/").slice(1).join("/");
export const assetPath = (asset: { repository: string; key: string }, query: Record<string, string> = {}) =>
  `assets/${encodeURIComponent(asset.repository)}/${asset.key}${qs(query)}`;
export const counted = (n: number, kind: string) => `${n.toLocaleString()} ${(n === 1 ? KINDS[kind].one : KINDS[kind].many).replace(/^[A-Z](?=[a-z])/, c => c.toLowerCase())}`;

export function StateBadge({ state }: { state: string }) {
  const { label, tone, means } = STATES[state] || { label: state, tone: "neutral" as Tone, means: "" };
  return <Badge tone={tone} title={means}>{label}</Badge>;
}

/** A link that leaves the app, and says so. */
export function Outside({ href, children, button }: { href: string; children: string; button?: boolean }) {
  return <a href={href} target="_blank" rel="noopener noreferrer" className={button ? "button small" : "outside"}>
    {children}<ExternalLink aria-hidden="true" /><span className="sr-only"> (opens in a new tab)</span></a>;
}

/** A sentence of the server's, with the names it puts between backticks shown as code. */
export function Said({ text }: { text: string }) {
  return <>{text.split(/`([^`]+)`/).map((part, i) => i % 2 ? <code key={i} className="mono">{part}</code> : part)}</>;
}
