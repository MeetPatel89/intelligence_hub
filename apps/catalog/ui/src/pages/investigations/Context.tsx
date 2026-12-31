// What an investigation uses: the files of a team, the definitions and the reads, for a run that is about to start and
// for one that ended. Each table says why something is there, and links to it in Git or in the catalog.
import type { ReactNode } from "react";
import { Badge, DataTable, Field } from "../../ui";
import { Tools, type Granted } from "../assets/AssetPanel";
import { KINDS, Outside, Said, shortName, when } from "../assets/shared";
import { Facts } from "../runs/parts";
import { ROLE_LABEL } from "../../components";
import { DefinitionLink, kindOf, several, time, whoseModel, type Commit, type Definition, type FileUsed, type Investigation, type Limits, type ModelUsed } from "./shared";

export type Gap = { about: string; label: string; text: string; kind: string; role: string; seen_at: string | null };
/** What a run would use, as POST /api/investigations/preview answers. */
export type Plan = {
  ref: string; label: string; catalog_version: number | null; repository: Commit & { read_at: string };
  agent: { id: string; name: string; path: string } | null; skills: { name: string; path: string }[]; directory: string; targets: string[];
  files: (FileUsed & { copies: string[] })[]; excluded: { path: string; link: string; reason: string }[]; excluded_total: number;
  servers: { path: string; link: string; name: string; transport: string }[]; tools: Granted; context_only: boolean;
  evidence: Definition[]; links: { id: string; label: string; how: string }[]; links_total: number; gaps: Gap[]; gaps_total: number;
  notes: string[]; blocking: { code: string; message: string }[]; model: ModelUsed; runtime: string;
  profile: { label: string; read_on: string }; limits: Limits; size: { tokens: number; capacity: number }; fingerprint: string;
};

const REVIEW: Record<string, string> = { certified: "Certified", uncertified: "Uncertified", stale: "Changed since it was certified", unreviewed: "Unreviewed" };
const NOW = { same: "", changed: "Changed since", gone: "No longer published" };

export function Part({ title, children }: { title: string; children: ReactNode }) {
  return <section className="stack context-part"><h3>{title}</h3>{children}</section>;
}
const First = ({ shown, total }: { shown: number; total: number }) => total > shown
  ? <p className="muted small">The first {shown.toLocaleString()} of {total.toLocaleString()}.</p> : null;

export function FilesTable({ files }: { files: FileUsed[] }) {
  return <DataTable dense tall aria-label="Files the agent is given">
    <thead><tr><th scope="col">File</th><th scope="col">Why</th></tr></thead>
    <tbody>{files.map(file => <tr key={file.path}>
      <td><Outside href={file.link}>{file.path}</Outside> <span className="muted small">{KINDS[file.kind]?.one}</span></td>
      <td><Said text={file.reason} /></td></tr>)}</tbody>
  </DataTable>;
}

/** The definitions of a run, each as a link. One that ended also says how it came by each and what became of it since. */
export function Definitions({ items }: { items: Definition[] | Investigation["evidence"] }) {
  const ended = items.some(item => "how" in item);
  return <DataTable dense tall aria-label="Definitions of the run">
    <thead><tr><th scope="col">Definition</th><th scope="col">Reviewed</th>{ended && <th scope="col">How it had it</th>}</tr></thead>
    <tbody>{items.map(item => <tr key={item.id}>
      <td><DefinitionLink id={item.id} label={item.label} /> <span className="muted small">{kindOf(item.id)}{item.partly && `, ${item.partly}`}</span>
        {"now" in item && item.now !== "same" && <> <Badge tone="warning">{NOW[item.now]}</Badge></>}</td>
      <td>{REVIEW[item.state] || <span className="muted">Made by the app</span>}</td>
      {"how" in item && <td>{item.how === "read" ? "The agent read it" : "Given at the start"}</td>}
    </tr>)}</tbody>
  </DataTable>;
}

/** Everything a preview says beyond its summary, with the two choices that decide which files apply. */
export function ReviewContext({ plan, directory, targets, onDirectory, onTargets, disabled }: {
  plan: Plan; directory: string; targets: string; onDirectory: (text: string) => void; onTargets: (text: string) => void; disabled?: boolean;
}) {
  const { repository, limits, size, servers } = plan;
  return <div className="stack review-context">
    <Part title="Where the files come from">
      <Facts items={[["Repository", <Outside href={repository.link}>{shortName(repository.id)}</Outside>], ["Branch", repository.branch],
        ["Commit", <span className="mono small">{repository.commit.slice(0, 10)}</span>], ["Read", when(repository.read_at)],
        ["Read as", `${plan.profile.label}, by GitHub's guides of ${plan.profile.read_on}`]]} />
      <div className="context-scope">
        <Field label="Folder worked in" hint="Instructions kept for this folder then apply too.">
          {hint => <input value={directory} aria-describedby={hint} maxLength={400} disabled={disabled} placeholder="The whole repository"
            onChange={event => onDirectory(event.target.value)} />}
        </Field>
        <Field label="Files the question is about" hint="One path a line, like reports/orders.sql. Instructions written for such files then apply too.">
          {hint => <textarea rows={2} value={targets} aria-describedby={hint} disabled={disabled} onChange={event => onTargets(event.target.value)} />}
        </Field>
      </div>
    </Part>
    <Part title="Files the agent is given">
      {plan.files.length > 0 ? <FilesTable files={plan.files} /> : <p className="small">None.</p>}
    </Part>
    {plan.excluded.length > 0 && <Part title={`Left out (${plan.excluded_total.toLocaleString()})`}>
      <DataTable dense tall aria-label="Files left out">
        <thead><tr><th scope="col">File</th><th scope="col">Why</th></tr></thead>
        <tbody>{plan.excluded.map(file => <tr key={file.path}><td><Outside href={file.link}>{file.path}</Outside></td><td><Said text={file.reason} /></td></tr>)}</tbody>
      </DataTable>
      <First shown={plan.excluded.length} total={plan.excluded_total} />
    </Part>}
    <Part title="Definitions it starts with">
      <Definitions items={plan.evidence} />
    </Part>
    {plan.gaps.length > 0 && <Part title={`Open already (${plan.gaps_total.toLocaleString()})`}>
      <ul className="context-list">{plan.gaps.map(gap => <li key={gap.about + gap.text}>{gap.text}{" "}
        <span className="muted small"><DefinitionLink id={gap.about} label={gap.label} />, for the {ROLE_LABEL[gap.role] || gap.role}{
          gap.seen_at && `, seen ${when(gap.seen_at)}`}</span></li>)}</ul>
      <First shown={plan.gaps.length} total={plan.gaps_total} />
    </Part>}
    {plan.agent && <Part title="What it may read">
      <Tools tools={plan.tools} />
      <p className="small">{plan.context_only ? "It answers from the definitions it starts with." : `At most ${several(limits.reads, "read")} of published definitions.`}{" "}
        It has {time(limits.seconds)}, changes nothing and sends no query to a source database.</p>
      {!plan.context_only && plan.links.length > 0 && <>
        <p className="small">Beside the definitions it starts with, it is told of these:</p>
        <ul className="context-list">{plan.links.map(link => <li key={link.id}><DefinitionLink id={link.id} label={link.label} />{" "}
          <span className="muted small">{link.how}</span></li>)}</ul>
        <First shown={plan.links.length} total={plan.links_total} />
      </>}
    </Part>}
    {servers.length > 0 && <Part title="Servers the files declare">
      <p className="small">{servers.map((server, i) => <span key={server.path + server.name}>{i > 0 && ", "}<span className="mono">{server.name}</span></span>)}</p>
      <p className="small">This app contacts none of them. What the agent may read comes from the catalog itself.</p>
    </Part>}
    <Part title="Who receives it">
      <Facts items={[["Chat model", plan.model.id ? whoseModel(plan.model) : "None is set up"], ["Runs as", plan.runtime],
        ["Size", `About ${size.tokens.toLocaleString()} tokens before the question. The model takes ${size.capacity.toLocaleString()}.`]]} />
    </Part>
    {plan.notes.length > 0 && <Part title="Good to know">
      <ul className="context-list">{plan.notes.map(note => <li key={note}><Said text={note} /></li>)}</ul>
    </Part>}
  </div>;
}
