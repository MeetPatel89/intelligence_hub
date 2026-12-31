// The repositories the deployment lists: what was read of each and when, and a sync of one.
import { useEffect, useRef, useState } from "react";
import { Activity, useActivity } from "../../activity";
import { api } from "../../api";
import { Alert, Badge, Button, Card, Disclosure } from "../../ui";
import { FolderGit2, RefreshCw } from "../../ui/icons";
import { KINDS, Outside, STATES, Said, StateBadge, counted, shortName, when, type Listing, type RepositoryRow, type Snapshot } from "./shared";

const CHANGE: Record<string, string> = { added: "Added", changed: "Changed", removed: "Removed" };

function changesText({ added, changed, removed }: Snapshot["changes"]) {
  const said = ([["added", added], ["changed", changed], ["removed", removed]] as const).filter(([, n]) => n).map(([word, n]) => `${n.toLocaleString()} ${word}`);
  return said.length ? said.join(", ") : "nothing changed";
}

/** What a run may use of a repository, in a few words, and how much of it cannot be used. */
function holds(counts: RepositoryRow["counts"]) {
  const of = (test: (row: RepositoryRow["counts"][number]) => boolean) => counts.filter(test).reduce((sum, row) => sum + row.count, 0);
  const kinds = Object.keys(KINDS).map(kind => [kind, of(row => row.kind === kind)] as const).filter(([, n]) => n);
  const unusable = (["incompatible", "invalid"] as const).map(state => [state, of(row => row.state === state)] as const).filter(([, n]) => n);
  return { text: kinds.map(([kind, n]) => counted(n, kind)).join(", "), unusable };
}

/** What stands behind a repository's row: the tools it may ask for, what the last sync changed, and what it left out. */
function Details({ row, reads }: { row: RepositoryRow; reads: Record<string, string> }) {
  const names = Object.entries(row.tools), snapshot = row.usable ? row.snapshot : null;
  const all = snapshot ? snapshot.changes.added + snapshot.changes.changed + snapshot.changes.removed : 0;
  return <Disclosure title={<>Details<span className="sr-only"> of {shortName(row.id)}</span></>} className="asset-repository-details">
    <h4>Tools</h4>
    {names.length ? <dl className="facts">{names.map(([name, read]) => <div key={name}><dt className="mono">{name}</dt><dd>{reads[read]}</dd></div>)}</dl>
      : <p>No tool name of this repository stands for a read of the catalog, so its agents read nothing beyond what they are given.</p>}
    {snapshot && <>
      <h4>Changed by the last sync</h4>
      {!all && <p>Nothing.</p>}
      <ul className="asset-changes">{snapshot.changed.map(one => <li key={one.change + one.kind + one.path + one.item}>
        <span className="muted">{CHANGE[one.change]}</span> {KINDS[one.kind].one} {one.name}
        {one.change !== "removed" && (one.state === "incompatible" || one.state === "invalid") && <> <StateBadge state={one.state} /></>}
        <small className="mono">{one.path}</small></li>)}</ul>
      {all > snapshot.changed.length && <p className="muted">The first {snapshot.changed.length} of {all.toLocaleString()}.</p>}
    </>}
    {snapshot && snapshot.problems.length > 0 && <>
      <h4>Not read</h4>
      <ul className="asset-changes">{snapshot.problems.map((problem, i) => <li key={i}><Said text={problem.message} /></li>)}</ul></>}
  </Disclosure>;
}

function Repository({ row, reads, onSynced }: { row: RepositoryRow; reads: Record<string, string>; onSynced: () => void }) {
  const activity = useActivity();
  const [busy, setBusy] = useState(false);
  // How the sync that was just asked for ended, said beside the button until the next one.
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const here = useRef(true);
  useEffect(() => { here.current = true; return () => { here.current = false; }; }, []);
  // Someone who leaves the page leaves the sync running: the row shows how it stands when they come back.
  const sync = async () => {
    setBusy(true); setSaid(null); activity.start();
    try {
      const done = await api.stream("/api/repositories/sync", { repository: row.id }, { onEvent: e => { if (here.current) activity.onEvent(e); } });
      if (here.current) setSaid({ ok: true, text: done.made ? `Synced to commit ${done.commit.slice(0, 10)}: ${changesText(done.changes)}.`
        : `Nothing to sync: the branch is still at commit ${done.commit.slice(0, 10)}.` });
    } catch (e: any) {
      if (here.current) setSaid({ ok: false, text: e.message });
    } finally {
      if (here.current) { activity.finish(); setBusy(false); onSynced(); }
    }
  };
  const { snapshot } = row;
  const held = holds(row.counts);
  const moved = snapshot && !row.usable;
  const waiting = row.syncing && !busy;
  // How the last sync failed, until this page starts one of its own.
  const failed = !said && !busy && row.error;
  const stays = snapshot && !moved && " What was read before stays in use.";
  return <li className="asset-repository">
    <span className="stat-icon"><FolderGit2 aria-hidden="true" /></span>
    <div className="asset-repository-text">
      <div className="cluster">
        <h3><Outside href={row.address}>{shortName(row.id)}</Outside></h3>
        {row.access === "developers" && <Badge title="Listed for developers and reviewers alone">Developers only</Badge>}
        {!snapshot && <Badge tone="draft">Not read yet</Badge>}
        {moved && <Badge tone="warning">Out of use</Badge>}
        {failed && <Badge tone="danger">Last sync failed</Badge>}
      </div>
      <p className="muted">{row.id.split("/")[0]} · branch <span className="mono">{row.branch}</span>{snapshot && !moved && <> · commit{" "}
        <Outside href={snapshot.link}>{snapshot.commit.slice(0, 10)}</Outside> · read {when(snapshot.read_at)}{snapshot.read_by && ` by ${snapshot.read_by}`}</>}</p>
      {snapshot && !moved && <p>{held.text || "Nothing where Copilot looks for agents, skills or instructions"}
        {held.unusable.map(([state, n]) => <span key={state}> · {n.toLocaleString()} {STATES[state].label.toLowerCase()}</span>)}</p>}
      {moved && <Alert>{snapshot.branch === row.branch ? "It was read by the rules of an earlier version of the app."
        : <>It was read from branch <span className="mono">{snapshot.branch}</span>, and the file now names <span className="mono">{row.branch}</span>.</>}
        {" "}Nothing of it is used until you sync.</Alert>}
      {failed && <Alert tone="danger" role="status"><Said text={failed.message} />{row.tried_at && ` Tried ${when(row.tried_at)}${row.tried_by ? ` by ${row.tried_by}` : ""}.`}{stays}</Alert>}
      {busy && <Activity run={activity.run} live />}
      {waiting && <p role="status">{row.tried_by || "Someone"} is syncing it now.</p>}
      {said && <Alert tone={said.ok ? "success" : "danger"} role={said.ok ? "status" : "alert"}><Said text={said.text} />{!said.ok && stays}</Alert>}
      <Details row={row} reads={reads} />
    </div>
    <Button size="small" disabled={busy || waiting} onClick={sync}>
      <RefreshCw aria-hidden="true" />{busy ? "Syncing…" : "Sync now"}<span className="sr-only"> {shortName(row.id)}</span></Button>
  </li>;
}

export function Repositories({ listing, onSynced }: { listing: Listing; onSynced: () => void }) {
  // A sync that someone else runs ends without this page hearing of it: ask again shortly.
  const running = listing.items.some(row => row.syncing);
  useEffect(() => {
    if (!running) return;
    const timer = setTimeout(onSynced, 4000);
    return () => clearTimeout(timer);
  }, [running, listing]);
  return <Card aria-label="Repositories" className="asset-repositories">
    <h2>Repositories</h2>
    <ul tabIndex={listing.items.length > 4 ? 0 : undefined}>{listing.items.map(row => <Repository key={row.id} row={row} reads={listing.reads} onSynced={onSynced} />)}</ul>
  </Card>;
}
