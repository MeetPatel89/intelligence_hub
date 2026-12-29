// A model's work on what definitions lack: what it would take, how far it is, and the controls to stop and continue.
import { useEffect, useRef, useState } from "react";
import { api, canObserve } from "../../api";
import { useApp, useLoad } from "../../state";
import { Badge, Button, Card, Link, LoadState, Toolbar, type Tone } from "../../ui";
import { Dialog } from "../../ui/Dialog";
import { Sparkles } from "../../ui/icons";
import { Meter } from "../../trust";
import { money } from "../../usage";
import { count } from "../dataset/shared";
import { importPath, WORKING } from "./shared";

/** What having a model write the missing text would take (`gapfill.estimate`), or why it cannot. */
export function EstimateText({ estimate }: { estimate: any }) {
  if (!estimate.available) return <span className="choice-note">{estimate.reason}</span>;
  if (!estimate.definitions) return <span className="choice-note">Nothing is missing: every definition already has its label and description.</span>;
  const tokens = (estimate.input_tokens || 0) + (estimate.output_tokens || 0);
  return <>
    <span className="choice-note">
      <b>{count(estimate.attributes, "text")}</b> for {count(estimate.definitions, "definition")} in {count(estimate.datasets, "dataset")}:
      the labels, descriptions, row meanings and synonyms that are missing. About {count(estimate.calls, "model call")} and{" "}
      {tokens.toLocaleString()} tokens to {estimate.model}{estimate.cost_micro_usd != null ? `, about ${money(estimate.cost_micro_usd)}` : " (no price is configured for it)"}.
      {estimate.goes > 1 && <> One go makes at most {estimate.budget.max_model_calls.toLocaleString()} calls, so this takes
        about {estimate.goes} goes: continue it from this page.</>}
    </span>
    <ul className="choice-points">
      <li>The model is sent names, data types, keys and the text already there. It is never sent rows of data.</li>
      <li>What it writes can be wrong. It is marked “AI-written” until a person reviews it.</li>
      <li>It never changes text that came from a file or from a person.</li>
    </ul>
  </>;
}

/** One import's record, read again every two seconds while a model is at work on it. The catalog on screen
 *  is read again whenever that work publishes a batch or ends. */
export function useImport(id: string | null | undefined): { record: any | null; error: string | null; set: (record: any) => void } {
  const { refreshAll } = useApp();
  const [record, setRecord] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const seen = useRef<string | null>(null);
  useEffect(() => {
    if (!id) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = () => api.get(`/api/dictionary/imports/${encodeURIComponent(id)}`).then(found => {
      if (!live) return;
      setRecord(found);
      setError(null);
      const state = `${found.fill_state}:${found.fill?.versions?.length ?? 0}`;
      if (seen.current !== null && seen.current !== state) refreshAll();
      seen.current = state;
      if (WORKING.includes(found.fill_state)) timer = setTimeout(read, 2000);
    }, e => { if (live) setError(e.message); });
    read();
    return () => { live = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, round]);
  return { record: record?.id === id ? record : null, error, set: found => { setRecord(found); setRound(n => n + 1); } };
}

const STATES: Record<string, [string, Tone]> = {
  queued: ["Starting", "draft"], running: ["At work", "draft"], stopping: ["Stopping", "draft"], done: ["Finished", "success"],
  stopped: ["Stopped", "neutral"], budget: ["Budget reached", "warning"], failed: ["Failed", "danger"], interrupted: ["Interrupted", "danger"],
};

/** How far a model's work on an import is, what it wrote, and Stop or Continue. `compact` is the line Home shows. */
export function FillProgress({ record, onChange, compact }: { record: any; onChange: (record: any) => void; compact?: boolean }) {
  const { toast, user } = useApp();
  const [busy, setBusy] = useState(false);
  const state: string | null = record.fill_state;
  if (!state) return null;
  const fill = record.fill || {};
  const working = WORKING.includes(state);
  const [label, tone] = STATES[state] || [state, "neutral" as Tone];
  const left: number = fill.left ?? Math.max(0, (fill.total || 0) - (fill.done || 0));
  const act = async (action: "stop" | "continue") => {
    setBusy(true);
    try {
      onChange(await api.post(`/api/dictionary/imports/${encodeURIComponent(record.id)}/${action}`));
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  const controls = <>
    {working && <Button size="small" disabled={busy || state === "stopping"} onClick={() => act("stop")}>{state === "stopping" ? "Stopping…" : "Stop"}</Button>}
    {!working && state !== "done" && <Button size="small" variant="primary" disabled={busy} onClick={() => act("continue")}>Continue</Button>}
    {/* Its worker is gone: leaving it ends it where it is, and it can still be continued from its page. */}
    {state === "interrupted" && <Button size="small" disabled={busy} onClick={() => act("stop")}>Leave it stopped</Button>}
  </>;
  const progress = <div className="review-progress" role="status">
    <Meter value={fill.done || 0} max={fill.total || 0} label="Datasets a model has described" />
    <span>{(fill.done || 0).toLocaleString()} of {count(fill.total || 0, "dataset")} described</span>
  </div>;
  if (compact) {
    return <Card as="div" className="fill-line">
      <span className="fill-title"><Sparkles aria-hidden="true" /><Link path={importPath(record)}>AI fill-in: {record.title || "the catalog"}</Link>
        <Badge tone={tone}>{label}</Badge></span>
      {progress}
      <span className="row gap">{controls}</span>
    </Card>;
  }
  const facts = [
    `${count(fill.written || 0, "text")} written`,
    fill.waiting ? `${count(fill.waiting, "text")} waiting for review` : "",
    fill.unknown ? `${count(fill.unknown, "text")} the model left empty` : "",
    fill.discarded ? `${count(fill.discarded, "text")} that did not pass the checks` : "",
    fill.superseded ? `${count(fill.superseded, "text")} a person wrote first` : "",
    fill.failed ? `${count(fill.failed, "dataset")} failed` : "",
  ].filter(Boolean);
  const spent = [count(fill.calls || 0, "model call"), `${(fill.tokens || 0).toLocaleString()} tokens`,
    fill.cost_micro_usd != null ? money(fill.cost_micro_usd) : "", fill.model || ""].filter(Boolean);
  return <Card className="stack fill-card" aria-label="AI fill-in">
    <div className="section-heading">
      <h2 className="fill-title"><Sparkles aria-hidden="true" />AI fill-in <Badge tone={tone}>{label}</Badge></h2>
      <span className="row gap">{controls}</span>
    </div>
    {progress}
    <p className="small">{facts.join(" · ")}<br /><span className="muted">{spent.join(" · ")}</span></p>
    {!working && fill.reason && <p className="small">{fill.reason}</p>}
    {!working && state !== "done" && left > 0 && <p className="small">{count(left, "dataset")} {left === 1 ? "is" : "are"} left.
      Continue goes on with {left === 1 ? "it" : "them"}; nothing written so far is lost.</p>}
    {!working && (fill.unknown || 0) > 0 && <p className="small">The model leaves a text empty rather than guess, and is not asked for
      it again here. Write it yourself, or use “Describe with AI” on a dataset to ask once more.</p>}
    {state === "interrupted" && <p className="small">The server stopped while the model was at work. What it had written is kept.</p>}
    <p className="small muted">What a model writes is published marked “AI-written” until a person reviews it. Text for a definition someone
      already reviewed waits as a proposal instead.</p>
    <Toolbar>
      {fill.held_change_set && <Link variant="default" size="small" path={`changesets/${fill.held_change_set}`}>Review what is waiting</Link>}
      {canObserve(user) && (fill.calls || 0) > 0 && <Link variant="default" size="small" path="runs?agent=describing">See each model call</Link>}
    </Toolbar>
  </Card>;
}

/** One import's fill-in as a line, for Home: how far it is, with Stop and Continue. */
export function FillLine({ id }: { id: string }) {
  const { record, set } = useImport(id);
  return record?.fill_state ? <FillProgress record={record} onChange={set} compact /> : null;
}

type Scope = { domains?: string[]; datasets?: string[] };

/** Start a model on the text that definitions lack, after showing what that takes. */
export function DescribeButton({ scope, where }: { scope: Scope; where: string }) {
  const { user, go } = useApp();
  const [open, setOpen] = useState(false);
  if (user.role === "viewer") return null;
  return <>
    <Button size="small" onClick={() => setOpen(true)} title="Have a model write the labels, descriptions, row meanings and synonyms that are missing">
      <Sparkles aria-hidden="true" />Describe with AI</Button>
    {open && <FillDialog title={`Describe ${where} with AI`} onClose={() => setOpen(false)}
      estimate={() => api.post("/api/dictionary/describe/estimate", scope)} start={() => api.post("/api/dictionary/describe", scope)}
      onStarted={record => go(importPath(record))} />}
  </>;
}

/** Offer a model's work on an import that was published without it. */
export function FillStart({ record, onChange }: { record: any; onChange: (record: any) => void }) {
  const [open, setOpen] = useState(false);
  const path = `/api/dictionary/imports/${encodeURIComponent(record.id)}/fill`;
  return <Card className="stack fill-card" aria-label="Fill gaps with AI">
    <div className="section-heading">
      <h2 className="fill-title"><Sparkles aria-hidden="true" />Fill gaps with AI</h2>
      <Button size="small" onClick={() => setOpen(true)}>See what it takes…</Button>
    </div>
    <p className="small">A model can write the labels, descriptions, row meanings and synonyms that this import's definitions still lack. It
      is sent names, data types, keys and the text already there, never rows of data, and what it writes is marked “AI-written” until a
      person reviews it.</p>
    {open && <FillDialog title="Fill gaps with AI" onClose={() => setOpen(false)} estimate={() => api.get(path)} start={() => api.post(path)}
      onStarted={onChange} />}
  </Card>;
}

function FillDialog({ title, estimate: read, start: begin, onStarted, onClose }: {
  title: string; estimate: () => Promise<any>; start: () => Promise<any>; onStarted: (record: any) => void; onClose: () => void;
}) {
  const { toast } = useApp();
  const [estimate, , , error] = useLoad<any>(read, []);
  const [busy, setBusy] = useState(false);
  const start = async () => {
    setBusy(true);
    try {
      const record = await begin();
      onClose();
      onStarted(record);
    } catch (e: any) {
      toast(e.message, "err");
      setBusy(false);
    }
  };
  return <Dialog title={title} onClose={onClose}>
    <div className="stack">
      {!estimate ? <LoadState error={error} label="Working out what is missing…" /> : <>
        <div className="estimate"><EstimateText estimate={estimate} /></div>
        {estimate.available && estimate.definitions > 0 && <p className="small">{estimate.publish
          ? "What it writes is published as it arrives, in batches."
          : "What it writes waits as proposals in a change set, for a developer or a reviewer to accept."}</p>}
      </>}
      <Toolbar className="dialog-actions">
        <Button data-dialog-focus="" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || !estimate?.available || !estimate?.definitions} onClick={start}>Start</Button>
      </Toolbar>
    </div>
  </Dialog>;
}
