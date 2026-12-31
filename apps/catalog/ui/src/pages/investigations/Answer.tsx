// One of a person's own investigations: the answer with a link for everything it cites, what is still open and who can
// settle it, and what the run used. It is read from the server each time, so it shows what holds now.
import { useEffect, useRef, useState } from "react";
import { Activity, type ActivityRun } from "../../activity";
import { api } from "../../api";
import { ROLE_LABEL } from "../../components";
import { useApp } from "../../state";
import { Alert, Badge, Button, Card, Disclosure, EmptyState, Link, LoadState, Page, PageHeader, Toolbar } from "../../ui";
import { useDialogs } from "../../ui/Dialog";
import { SearchCheck, Trash } from "../../ui/icons";
import { Menu } from "../../ui/Menu";
import { duration, money, number } from "../../usage";
import { Outside, shortName, when } from "../assets/shared";
import { InspectRun } from "../runs/InspectRun";
import { Facts } from "../runs/parts";
import { Definitions, FilesTable, Part } from "./Context";
import { CONTEXT_ONLY, DefinitionLink, STATUS, Status, definition, several, startPath, time, whoseModel,
  type Investigation, type Point, type Statement } from "./shared";

const LOOKED_EVERY = 2500, NOTE = 500;

export function Answer({ id }: { id: string }) {
  const { bump } = useApp();
  const [state, setState] = useState<{ found?: Investigation; error?: any }>({});
  const [n, setN] = useState(0);
  const again = () => setN(n => n + 1);
  useEffect(() => {
    let live = true;
    // What is on the page stays when a later look fails, unless the investigation is gone.
    api.get(`/api/investigations/${encodeURIComponent(id)}`).then(found => live && setState({ found }),
      error => live && setState(before => ({ found: error.status === 404 ? undefined : before.found, error })));
    return () => { live = false; };
  }, [id, n, bump]);
  const { found, error } = state;
  // One that is running, here or in another window, is looked at again until it has ended.
  useEffect(() => {
    if (found?.status !== "running") return;
    const timer = setTimeout(again, LOOKED_EVERY);
    return () => clearTimeout(timer);
  }, [state]);
  const heading = useRef<HTMLDivElement>(null);
  const loaded = !!found;
  // The button that led here is gone, so the page takes the focus.
  useEffect(() => { if (loaded && document.activeElement === document.body) heading.current?.focus({ preventScroll: true }); }, [loaded]);

  const back = <Link path="investigations">Investigations</Link>;
  if (error?.status === 404) return <Page><PageHeader title="Investigation" back={back} />
    <EmptyState icon={SearchCheck} title="This investigation is not here">It was deleted, or it is older than investigations are kept for, or it is not one of yours.</EmptyState></Page>;
  if (!found) return <Page><PageHeader title="Investigation" back={back} /><LoadState label="Reading the investigation…" error={error?.message} retry={again} /></Page>;
  return <Page className="investigation">
    <div ref={heading} tabIndex={-1} className="investigation-head">
      <PageHeader title={<>Investigation of <DefinitionLink id={found.ref} label={found.label} /></>} back={back} meta={<span className="meta-line">
        <span><time dateTime={found.asked_at}>{when(found.asked_at)}</time></span>
        {!found.withheld && <span>{found.agent.name}{found.skills.length > 0 && ` with ${found.skills.map(skill => skill.name).join(", ")}`}</span>}
        {found.runtime && <span>{found.runtime}</span>}
        {found.tools?.length === 0 && <span>{CONTEXT_ONLY}</span>}
      </span>} actions={<Actions found={found} />} />
    </div>
    {error && <Alert role="status">This may be out of date. {error.message}
      {found.status !== "running" && <Toolbar><Button size="small" onClick={again}>Look again</Button></Toolbar>}</Alert>}
    <blockquote>{found.question}</blockquote>
    {found.withheld ? <Alert tone="neutral">{found.withheld}</Alert> : <Outcome found={found} onAsked={again} />}
  </Page>;
}

function Actions({ found }: { found: Investigation }) {
  const { go, toast } = useApp();
  const { confirm } = useDialogs();
  const remove = async () => {
    if (!await confirm({ title: "Delete this investigation?", action: "Delete", destructive: true,
      message: "Its question and answer are deleted from your list. The record this deployment keeps of the run stays until it expires." })) return;
    try {
      await api.delete(`/api/investigations/${encodeURIComponent(found.id)}`);
    } catch (e: any) {
      if (e?.status !== 404) return toast(e.message, "err"); // one that is already gone is what was asked for
    }
    toast("Investigation deleted");
    go("investigations", true);
  };
  return <>
    <Status status={found.status} />
    {found.status !== "running" && !found.withheld && <Link variant="default" size="small" path={startPath({ from: found.id })}>Change and run again</Link>}
    <InspectRun runId={found.id} />
    <Menu label="Investigation actions" items={[{ label: "Delete", icon: Trash, danger: true, onSelect: remove }]} />
  </>;
}

function Outcome({ found, onAsked }: { found: Investigation; onAsked: () => void }) {
  if (found.status === "running") return <Alert tone="neutral" role="status">This is still running. The answer appears here when it has ended, in at most {time(found.limits.seconds)}.</Alert>;
  const changed = found.evidence.filter(one => one.now !== "same");
  const why = found.reason || STATUS[found.status]?.means;
  return <>
    {found.status !== "ok" && why && <Alert tone={STATUS[found.status]?.tone === "danger" ? "danger" : "warning"} role="status">{why}</Alert>}
    {found.statements.length > 0 && <section className="stack" aria-labelledby="investigation-answer">
      <h2 id="investigation-answer">Answer</h2>
      <ol className="statements">{found.statements.map((one, i) => <li key={i}>
        <p>{one.text}</p>
        <Cited {...one} names={found.names} />
      </li>)}</ol>
      <p className="muted small">Each link is a definition the statement cites. It shows where the statement comes from, and not that it follows from there:
        read the definition before you rely on it.</p>
    </section>}
    {changed.length > 0 && <Alert role="note"><b>Since this was answered,</b> {changed.map((one, i) => <span key={one.id}>{i > 0 && ", "}
      <DefinitionLink id={one.id} label={one.label} /> {one.now === "gone" ? "is no longer published" : "has changed"}</span>)}. Run it again to use what is published now.</Alert>}
    {found.open_points.length > 0 && <section className="stack" aria-labelledby="investigation-open">
      <h2 id="investigation-open">Still open</h2>
      <ul className="open-points">{found.open_points.map((point, i) => <OpenPoint key={i} run={found.id} at={i} point={point} onAsked={onAsked} />)}</ul>
    </section>}
    <Card className="stack">
      <h2>How it was answered</h2>
      <Activity run={did(found)} />
      <Disclosure title="What it used"><Used found={found} /></Disclosure>
    </Card>
  </>;
}

/** What a statement cites, as links. One that rests on something the run did not have says on what. */
function Cited({ cites, missing, names, verified }: Statement & { names: Record<string, string> }) {
  return <div className="cluster cites">
    {!verified && <Badge tone="warning" title="The app compares what a statement cites with the definitions the run had.">Not verified</Badge>}
    {cites.map(id => names[id] ? <DefinitionLink key={id} id={id} label={names[id]} className="cite" />
      : <span key={id} className="mono tiny" title="The catalog publishes nothing under this id">{id}</span>)}
    {!verified && <span className="muted small">{cites.length ? `The run did not have ${missing.map(id => names[id] ? definition(id, names[id]) : id).join(" or ")}.`
      : "It cites nothing."}</span>}
  </div>;
}

function OpenPoint({ run, at, point, onAsked }: { run: string; at: number; point: Point; onAsked: () => void }) {
  const { toast, refreshAll } = useApp();
  const { prompt } = useDialogs();
  const [busy, setBusy] = useState(false);
  const who = ROLE_LABEL[point.role] || point.role;
  const ask = async () => {
    const note = await prompt({ title: `Ask the ${who}`, label: "Anything to add (optional)", multiline: true, maxLength: NOTE, action: "Send",
      message: `This goes to the open questions of the ${who}, with your name and what you were asking: ${point.text}` });
    if (note === null) return;
    setBusy(true);
    try {
      const sent = await api.post(`/api/investigations/${encodeURIComponent(run)}/questions`, { point: at, note });
      toast(sent.created ? `Sent to the ${who}. The answer will show here.` : "This was asked already. The answer will show here.");
      refreshAll();
      onAsked();
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  const { question } = point;
  return <li>
    <p>{point.text}</p>
    <div className="cluster small">
      {point.label && <DefinitionLink id={point.about} label={point.label} />}
      <span className="muted">{point.kind === "model" ? "The agent says this is open" : "Found by the app"}</span>
      {!question ? <Button size="small" disabled={busy} onClick={ask}>Ask the {who}</Button>
        : question.status === "open" ? <Badge tone="draft">Asked, no answer yet</Badge>
        : <Badge tone={question.answer ? "success" : "neutral"}>{question.answer ? "Answered" : "Closed without an answer"}</Badge>}
    </div>
    {question?.answer && <blockquote className="small">{question.answer}</blockquote>}
  </li>;
}

/** The reads of a run that ended, as the timeline of a run shows them. */
function did(found: Investigation): ActivityRun {
  const started = new Date(found.asked_at).getTime();
  return { started, finished: started + (found.usage?.ms || 0), stopped: found.status === "stopped", items: found.reads.map((read, id) => ({
    kind: "step", id, depth: 0, label: read.tool === "read_lineage" ? "Reading what a definition rests on" : "Reading a definition",
    detail: read.label || read.id, state: read.status === "read" ? "done" : "error", duration_ms: read.ms, error: read.reason || undefined })) };
}

function Used({ found }: { found: Investigation }) {
  const { repository, usage, limits } = found;
  return <div className="stack review-context">
    <Part title="Definitions"><Definitions items={found.evidence} /></Part>
    <Part title="Files"><FilesTable files={found.files} />
      <Facts items={[["Repository", <Outside href={repository.link}>{shortName(repository.id)}</Outside>], ["Branch", repository.branch],
        ["Commit", <span className="mono small">{repository.commit.slice(0, 10)}</span>], ["Folder worked in", found.directory],
        ["Files it was about", found.targets.join(", ")]]} /></Part>
    <Part title="Model and limits">
      <Facts items={[["Chat model", whoseModel(found.model)], ["Runs as", found.runtime],
        ["Reads", limits.reads ? `${found.reads.length} of at most ${limits.reads}` : "None allowed: it answered from the definitions it was given"],
        ["Took", usage && `${duration(usage.ms)} of at most ${time(limits.seconds)}`],
        ["Model calls", usage && several(usage.model_calls, "call")], ["Tokens", usage && number(usage.tokens)],
        ["Cost", usage?.cost_micro_usd != null && money(usage.cost_micro_usd)],
        ["Catalog", found.catalog_version != null && `Version ${found.catalog_version}`]]} />
    </Part>
  </div>;
}
