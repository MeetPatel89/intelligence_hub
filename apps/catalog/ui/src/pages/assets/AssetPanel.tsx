// One file a team keeps for its agents: where it is in Git, its text, what it asks for and what it would be given.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, qs } from "../../api";
import { RichText } from "../../chat/RichText";
import { useLoad } from "../../state";
import { Alert, Button, DataTable, Link, LoadState, Tabs } from "../../ui";
import { ArrowLeft } from "../../ui/icons";
import { startPath } from "../investigations/shared";
import { Facts } from "../runs/parts";
import { KINDS, Outside, STATES, Said, StateBadge, assetPath, shortName, when, type AssetRow } from "./shared";

export type Granted = {
  mode: string; allowed: { name: string; label: string; names: string[] }[]; denied: { selector: string; reason: string }[];
};
type Asset = AssetRow & {
  commit: string; branch: string; read_at: string; body: string; facts: any; tools: Granted | null;
  problems: { code: string; message: string; weight: string }[]; related: (AssetRow & { how: string })[]; related_total: number;
};

const FORMATS: Record<string, string> = { cli: "Copilot CLI", agent: "One agent", editor: "The editor" };
const TRANSPORTS: Record<string, string> = { stdio: "A program started on the machine (stdio)", http: "HTTP", sse: "Server-sent events (SSE)", unknown: "Not given" };
const names = (values?: string[]) => values?.length ? <span className="mono small">{values.join(", ")}</span> : null;
const kilobytes = (bytes: number) => bytes < 1024 ? `${bytes} B` : `${Math.round(bytes / 1024).toLocaleString()} KB`;

/** What the file declares, by the kind of asset it is. */
function declared(asset: Asset): [string, ReactNode][] {
  const { kind, facts } = asset;
  const unused: [string, ReactNode][] = [["Fields not used here",
    names([...(facts.unsupported || []), ...(facts.unknown || [])].filter(name => name !== "model" || !facts.model))]];
  if (kind === "agent") return [["ID", facts.id && <span className="mono small">{facts.id}</span>], ["Made for", facts.target],
    ["Model it names", facts.model && `${facts.model} (not used: the app's own model answers)`], ["Declares servers", names(facts.servers)], ...unused];
  if (kind === "instruction") return [["Applies to", facts.form === "matching" ? names(facts.patterns)
    : facts.directory ? <>Work in <span className="mono small">{facts.directory}</span></> : "The whole repository"],
    ["Belongs to folder", facts.form === "matching" && facts.directory && <span className="mono small">{facts.directory}</span>],
    ["Left out for", names(facts.excluded_agents)]];
  if (kind === "skill") return [["Folder", <span className="mono small">{facts.directory}</span>],
    ["Tools it names", facts.allowed_tools?.length > 0 && <>{names(facts.allowed_tools)} (this grants nothing)</>], ...unused];
  if (kind === "mcp_server") return [["Reached by", TRANSPORTS[facts.transport]], ["Written for", FORMATS[facts.format]],
    ["Belongs to folder", facts.directory && <span className="mono small">{facts.directory}</span>], ["Narrowed to tools", names(facts.tools)]];
  return unused;
}

export function Tools({ tools }: { tools: Granted }) {
  if (tools.mode === "none") return <p>It asks for no tools (<span className="mono">tools: []</span>), so a run gives it none.</p>;
  return <>
    {tools.mode !== "list" && <p className="small">{tools.mode === "omitted" ? "It does not say which tools it needs, which asks for every tool."
      : "It asks for every tool."}</p>}
    <DataTable dense aria-label="Tools asked for and given">
      <thead><tr><th scope="col">Asked for</th><th scope="col">What a run gives</th></tr></thead>
      <tbody>
        {tools.allowed.map(one => <tr key={one.name}><td className="mono small">{one.names.join(", ")}</td><td>{one.label}</td></tr>)}
        {tools.denied.map(one => <tr key={one.selector}><td className="mono small">{one.selector === "*" ? "every other tool" : one.selector}</td>
          <td><b>Nothing.</b> <Said text={one.reason} /></td></tr>)}
      </tbody>
    </DataTable>
  </>;
}

function Package({ files }: { files: { path: string; size: number; used: boolean; reason: string }[] }) {
  return <DataTable dense aria-label="Files of this skill">
    <thead><tr><th scope="col">File</th><th scope="col">Size</th><th scope="col">Given to a run</th></tr></thead>
    <tbody>{files.map(file => <tr key={file.path}><td className="mono small">{file.path}</td><td className="nowrap">{kilobytes(file.size)}</td>
      <td>{file.used ? "Yes, the skill's text names it" : `No. ${file.reason}.`}</td></tr>)}</tbody>
  </DataTable>;
}

export function AssetPanel({ repository, id, version, query, list }: {
  repository: string; id: string; version: number;
  /** The filters of the list, kept in the links of this panel. */
  query: Record<string, string>;
  /** The address of the list, for the way back where the list is not beside this panel. */
  list: string;
}) {
  const [asset, reload, , error] = useLoad<Asset>(() => api.get(`/api/assets/${encodeURIComponent(id)}${qs({ repository })}`), [version]);
  const [view, setView] = useState("Rendered");
  const heading = useRef<HTMLHeadingElement>(null);
  // Where the list gives way to this panel, the link that was followed is gone: the heading takes the focus.
  const loaded = !!asset;
  useEffect(() => {
    if (loaded && document.activeElement === document.body) heading.current?.focus({ preventScroll: true });
  }, [loaded]);
  const back = <Link path={list} className="asset-back"><ArrowLeft aria-hidden="true" />All agent assets</Link>;
  if (error || !asset) return <div className="stack">{back}<LoadState label="Reading the file…" error={error} retry={reload} /></div>;
  const kind = KINDS[asset.kind].one;
  return <section className="object-panel stack asset-panel" aria-label={`${kind} ${asset.name}`}>
    {back}
    <div className="row between gap wrap">
      <div className="cluster"><h2 ref={heading} tabIndex={-1} className="object-panel-title">{asset.name}</h2><StateBadge state={asset.state} /></div>
      <div className="cluster">
        {asset.state === "ready" && (asset.kind === "agent" || asset.kind === "skill") &&
          <Link variant="default" size="small" path={startPath({ repository: asset.repository, [asset.kind]: asset.path })}>Preview context</Link>}
        <Outside href={asset.link} button>Open in GitHub</Outside>
      </div>
    </div>
    <p className="small muted">{kind} · <span className="mono">{asset.path}</span></p>
    {asset.description && <p>{asset.description}</p>}
    {asset.problems.map(problem => <Alert key={problem.code + problem.message} className="small"
      tone={problem.weight === "invalid" ? "danger" : problem.weight === "incompatible" ? "warning" : "neutral"} role="note"><Said text={problem.message} /></Alert>)}
    {asset.state === "listed" && <Alert tone="neutral" role="note" className="small">{asset.kind === "mcp_server"
      ? "Listed only. This app never contacts a server that a file names, and keeps none of its address, command or settings."
      : STATES.listed.means}</Alert>}
    <Facts items={[...declared(asset), ["Repository", shortName(asset.repository)],
      ["Read", <>{when(asset.read_at)}, branch {asset.branch}, commit <span className="mono small">{asset.commit.slice(0, 10)}</span></>]]} />
    {asset.tools && <section className="stack"><h3>Tools</h3><Tools tools={asset.tools} /></section>}
    {asset.body && <section className="stack">
      <div className="row between gap wrap"><h3>Text</h3><Tabs segmented label="Show the text" tabs={["Rendered", "As written"]} active={view} onChange={setView} /></div>
      {view === "Rendered" ? <div className="asset-text" tabIndex={0} role="region" aria-label="Rendered text"><RichText text={asset.body} /></div>
        : <pre className="code-block" tabIndex={0}>{asset.body}</pre>}
    </section>}
    {asset.kind === "skill" && asset.facts.resources.length > 0 && <section className="stack"><h3>Files of the skill</h3><Package files={asset.facts.resources} /></section>}
    {asset.related.length > 0 && <section className="stack"><h3>Goes with</h3>
      <ul className="asset-changes">{asset.related.map(one => <li key={one.key}>
        <Link path={assetPath(one, query)}>{one.name}</Link> <span className="muted small">{KINDS[one.kind].one}</span> {one.state !== "ready" && one.state !== "listed" && <StateBadge state={one.state} />}
        <small>{one.how}.</small></li>)}</ul>
      {asset.related_total > asset.related.length && <p className="muted small">The first {asset.related.length} of {asset.related_total.toLocaleString()}.</p>}
    </section>}
  </section>;
}
