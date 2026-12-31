// Starting an investigation: what it is about, the question, and the agent and skills to answer with. What the run would
// use is worked out as soon as an agent is picked, and shown before anything is sent to a chat model.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Activity, useActivity } from "../../activity";
import { api, canMaintain, qs } from "../../api";
import { refLabel } from "../../components";
import { ModelPicker } from "../../ModelPicker";
import { KIND_TITLES, ObjectFacts } from "../../ObjectPanel";
import { ChatModelDialog } from "../../shell/ChatModel";
import { useApp, useLoad, usePaged } from "../../state";
import { Alert, Button, Card, Disclosure, EmptyState, Field, Link, LoadState, Page, PageHeader, Toolbar } from "../../ui";
import { Bot, Search } from "../../ui/icons";
import { Said, shortName, when } from "../assets/shared";
import { Choice } from "../dictionary/Check";
import { conversationId } from "../runs/InspectRun";
import { ReviewContext, type Plan } from "./Context";
import { CONTEXT_ONLY, DefinitionLink, Status, several, time, whoseModel, type Investigation, type Listed, type ModelUsed } from "./shared";

type Offered = { repository: string; path: string; name: string; description: string; id?: string };
type Choices = {
  label: string; state: "off" | "broken" | "empty" | "ready"; agents: Offered[]; agents_total: number; skills: Offered[]; skills_total: number;
  model: ModelUsed; runtime: string;
};
/** What a form starts filled in with: from the address, or from an earlier investigation. */
type Begin = { about: string; question: string; repository: string; agent: string; skills: string[]; directory: string; targets: string[] };

const SKILLS = 5, QUESTION = 2000;
// Up to this many can be looked through. Beyond them a search is offered.
const LOOKED_THROUGH = 6;

export function Start() {
  const { route } = useApp();
  const from = route.query.get("from");
  const [earlier, , , error] = useLoad<Investigation | null>(
    () => from ? api.get(`/api/investigations/${encodeURIComponent(from)}`) : Promise.resolve(null), [from]);
  if (from && !error && earlier?.id !== from) return <Page><LoadState label="Reading what you asked before…" /></Page>;
  const said = (name: string) => route.query.get(name) || "";
  const begin: Begin = from && earlier && !earlier.withheld
    ? { about: earlier.ref, question: earlier.question, repository: earlier.repository.id, agent: earlier.agent.path,
      skills: earlier.skills.map(skill => skill.path), directory: earlier.directory, targets: earlier.targets }
    : { about: said("about") || earlier?.ref || "", question: earlier?.question || "", repository: said("repository"), agent: said("agent"),
      skills: said("skill") ? [said("skill")] : [], directory: "", targets: [] };
  return <Form key={route.query.toString()} begin={begin} />;
}

/** The agents and skills this person can pick for `about`, a moment after typing stops. The last ones stay while the
 * next are read. */
function useChoices(about: string, text: string, repository: string) {
  const [q, setQ] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setQ(text.trim()), 250);
    return () => clearTimeout(timer);
  }, [text]);
  return useLoad<Choices | null>(() => about ? api.get("/api/investigations/choices" + qs({ ref: about, q, repository })) : Promise.resolve(null),
    [about, q, repository]);
}

function Form({ begin }: { begin: Begin }) {
  const { go, model, csId, toast, bump } = useApp();
  const [about, setAbout] = useState(begin.about);
  const [question, setQuestion] = useState(begin.question);
  const [agent, setAgent] = useState<Offered | null>(begin.agent ? unnamed(begin.repository, begin.agent) : null);
  const [skills, setSkills] = useState<Offered[]>(begin.skills.map(path => unnamed(begin.repository, path)));
  const [directory, setDirectory] = useState(begin.directory);
  const [targets, setTargets] = useState(begin.targets.join("\n"));
  const [agentText, setAgentText] = useState(""), [skillText, setSkillText] = useState("");
  // Agents and skills of one repository go together. A skill that was picked first says which.
  const repository = agent?.repository || skills[0]?.repository || "";
  const [choices, reload, , error] = useChoices(about, agentText, agent ? "" : repository);
  const [beside] = useChoices(repository ? about : "", skillText, repository);
  const label = choices?.label || refLabel(model, about);

  const pick = (one: Offered) => {
    setAgent(one);
    if (one.repository !== repository) { setSkills([]); setSkillText(""); }
  };
  useEffect(() => {
    // Where there is one agent there is nothing to choose.
    if (!agent && !agentText && choices?.agents_total === 1) pick(choices.agents[0]);
  }, [choices]);

  // What a run would use, worked out again whenever something it depends on is changed here, or somewhere else (`again`,
  // `bump`). Until that is there, what is shown is of an earlier `wanted`, and cannot be run.
  const asked = agent && about ? { ref: about, repository: agent.repository, agent: agent.path, skills: skills.map(skill => skill.path), directory,
    targets: targets.split("\n").map(line => line.trim()).filter(Boolean) } : null;
  const [again, setAgain] = useState(0);
  const wanted = JSON.stringify([asked, again, bump]);
  const [shown, setShown] = useState<{ of: string; plan?: Plan; error?: string } | null>(null);
  useEffect(() => {
    if (!asked) return setShown(null);
    let live = true;
    const show = (found: { plan?: Plan; error?: string }) => live && setShown(before => ({ of: wanted, plan: found.plan ?? before?.plan, error: found.error }));
    const timer = setTimeout(() => api.post("/api/investigations/preview", asked).then(plan => show({ plan }), e => show({ error: e.message })), 250);
    return () => { live = false; clearTimeout(timer); };
  }, [wanted]);
  const plan = shown?.plan;
  const looked = shown?.of === wanted, settled = looked && !shown?.error;

  // One press of Run is one run: it is sent under a key of its own, and Retry sends the same press again.
  const activity = useActivity();
  const stopper = useRef<AbortController | null>(null);
  const mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{ message: string; tone: "neutral" | "warning" | "danger"; press?: object } | null>(null);
  // Retry would send what was asked then, so it goes once something else is asked.
  useEffect(() => setFailure(null), [question, JSON.stringify(asked)]);
  const send = async (press: any) => {
    if (stopper.current) return;
    const stop = stopper.current = new AbortController();
    setFailure(null);
    setBusy(true);
    activity.start();
    const open = (id: string) => go(`investigations/${id}`, true);
    try {
      const { id } = await api.stream("/api/investigations", press, { signal: stop.signal, onEvent: event => mounted.current && activity.onEvent(event) });
      // Somebody who has gone to another page is told there. The run went on without them.
      if (mounted.current) open(id);
      else toast(`The investigation of ${label} has ended.`, "ok", { label: "Open", run: () => go(`investigations/${id}`) });
    } catch (e: any) {
      if (!mounted.current) return toast(`The investigation of ${label}: ${e.message}`, "err");
      const kind = e.body?.kind;
      if (stop.signal.aborted) setFailure({ tone: "neutral", message: "Stopped. What you chose and wrote is still here." });
      else if (kind === "running") open(e.body.id);
      else if (kind === "changed" || kind === "blocked") {
        setFailure({ tone: "warning", message: e.message });
        setAgain(n => n + 1);
      } else setFailure({ tone: "danger", message: e.message, press });
    } finally {
      stopper.current = null;
      if (mounted.current) { activity.finish(); setBusy(false); }
    }
  };
  const ready = !!plan && settled && !plan.blocking.length && !!question.trim() && !busy;
  // Run and Stop are one button, so it keeps the focus. Both submit: a button that turned from Stop into Run while it was
  // being clicked would start the next run.
  const press = (event: FormEvent) => {
    event.preventDefault();
    if (busy) stopper.current?.abort();
    else if (ready) send({ ...asked, question: question.trim(), fingerprint: plan!.fingerprint, key: conversationId() });
  };

  const header = <PageHeader title={about ? `Investigate ${label}` : "New investigation"} meta={choices?.runtime}
    back={begin.about ? <DefinitionLink id={begin.about} label={label} /> : <Link path="investigations">Investigations</Link>} />;
  if (begin.about && (error || !choices)) return <Page>{header}<LoadState label="Reading your team's agents…" error={error} retry={reload} /></Page>;
  if (choices && (choices.state !== "ready" || (!choices.agents_total && !agentText && !agent)))
    return <Page>{header}<Unavailable state={choices.state} /></Page>;

  const repositories = new Set([...(choices?.agents || []), ...(agent ? [agent] : [])].map(one => one.repository)).size;
  const [kind, name] = [about.slice(0, about.indexOf(":")), about.slice(about.indexOf(":") + 1)];
  return <Page width="wide" className="investigate-page">
    {header}
    <div className="investigate">
      <form className="stack investigate-form" onSubmit={press}>
        {!begin.about && <Field label="What is it about?" hint="A published metric or dataset.">
          {hint => <ModelPicker label="What is it about?" describedBy={hint} value={about} onChange={setAbout} kinds="metric,dataset" cs={null}
            empty="Pick a metric or a dataset…" disabled={busy} chosenLabel={ref => refLabel(model, ref)}
            option={hit => ({ value: hit.ref, label: `${hit.label} (${KIND_TITLES[hit.kind].toLowerCase()})` })} />}
        </Field>}
        {about && error && <LoadState error={error} retry={reload} />}
        {about && choices && <>
          <Field label="Question">
            <textarea rows={3} maxLength={QUESTION} value={question} disabled={busy} onChange={event => setQuestion(event.target.value)}
              placeholder={kind === "metric" ? `What does ${label} count, and what does it leave out?` : `What is one row of ${label}, and what keeps it from being counted twice?`} />
          </Field>
          <Picker one="agent" legend="Agent" found={choices.agents} total={choices.agents_total} picked={agent ? [agent] : []} onPick={pick}
            text={agentText} onText={setAgentText} tagged={repositories > 1} disabled={busy} />
          {beside && (beside.skills_total > 0 || skillText || skills.length > 0) && <Picker one="skill" multiple
            legend={`Skills (optional${skills.length ? `, ${skills.length} of at most ${SKILLS}` : ""})`} found={beside.skills} total={beside.skills_total}
            picked={skills} text={skillText} onText={setSkillText} disabled={busy} full={skills.length >= SKILLS}
            onPick={one => setSkills(now => now.some(other => other.path === one.path) ? now.filter(other => other.path !== one.path) : [...now, one])} />}
          {agent && <Card className="stack investigate-plan" aria-busy={!settled}>
            <div className="row between gap"><h2>What the run would use</h2>
              <span className="small muted" role="status">{!looked ? "Working it out…" : plan?.agent && plan.context_only ? CONTEXT_ONLY : ""}</span></div>
            {looked && shown?.error && <LoadState error={shown.error} retry={() => setAgain(n => n + 1)} />}
            {plan && <>
              <Summary plan={plan} />
              {settled && plan.blocking.length > 0 && <Blocked plan={plan} />}
              <Disclosure title="Review context">
                <ReviewContext plan={plan} directory={directory} targets={targets} onDirectory={setDirectory} onTargets={setTargets} disabled={busy} />
              </Disclosure>
            </>}
          </Card>}
          {failure && !busy && <Alert tone={failure.tone} role={failure.tone === "danger" ? "alert" : "status"}><Said text={failure.message} />
            {failure.press && <Toolbar><Button size="small" onClick={() => send(failure.press)}>Retry</Button></Toolbar>}</Alert>}
          <Toolbar>
            <Button type="submit" variant={busy ? "default" : "primary"} disabled={!busy && !ready}>{busy ? "Stop" : "Run"}</Button>
            {!busy && !ready && <span className="small muted">{!agent ? "Pick an agent first." : !question.trim() ? "Write a question first." : ""}</span>}
            {busy && <span className="small muted">You can leave this page. The answer is kept in your investigations.</span>}
          </Toolbar>
          {busy && <Activity run={activity.run} live />}
        </>}
      </form>
      {about && model.elements[kind]?.[name] && <aside className="stack investigate-about" aria-label={`About ${label}`}>
        <Card className="stack"><h2>{label} <span className="muted small">{KIND_TITLES[kind]}</span></h2>
          {csId && model.drafted?.includes(about) && <Alert className="small">You have changed it in {csId}. An investigation reads what is published.</Alert>}
          <ObjectFacts kind={kind} id={name} /></Card>
        <Earlier about={about} />
      </aside>}
    </div>
    </Page>;
}

/** A pick that is known by its place alone, until the list or the preview gives its name. */
const unnamed = (repository: string, path: string): Offered => ({ repository, path, name: path, description: "" });
const same = (a: Offered, b: Offered) => a.repository === b.repository && a.path === b.path;

/** Agents or skills to pick from, each with what it is for. One that was picked stays whatever is searched. */
function Picker({ one, legend, found, total, picked, onPick, text, onText, multiple, tagged, disabled, full }: {
  one: string; legend: string; found: Offered[]; total: number; picked: Offered[]; onPick: (one: Offered) => void;
  text: string; onText: (text: string) => void; multiple?: boolean; tagged?: boolean; disabled?: boolean; full?: boolean;
}) {
  const rows = [...picked.filter(pick => !found.some(other => same(other, pick))), ...found];
  // Two of one repository can have one name. Their ID or place tells them apart.
  const twice = (row: Offered) => rows.some(other => other.name === row.name && other.repository === row.repository && other.path !== row.path);
  return <fieldset className="choice-group" disabled={disabled}>
    <legend>{legend}</legend>
    {(total > LOOKED_THROUGH || text) && <label className="catalog-filter"><Search aria-hidden="true" />
      <input type="search" aria-label={`Search ${one}s`} placeholder={`Search ${one}s…`} value={text} onChange={event => onText(event.target.value)}
        onKeyDown={event => event.key === "Enter" && event.preventDefault()} /></label>}
    {rows.length > 0 && <div className="choice-cards pick-list">{rows.map(row => {
      const checked = picked.some(pick => same(pick, row));
      return <Choice key={row.repository + row.path} type={multiple ? "checkbox" : "radio"} name={`investigate-${one}`} checked={checked}
        disabled={disabled || (full && !checked)} onChange={() => onPick(row)} title={row.name} tag={tagged ? shortName(row.repository) : undefined}>
        {row.description && <span className="choice-note">{row.description}</span>}
        {twice(row) && <span className="mono tiny">{row.id || row.path}</span>}
      </Choice>;
    })}</div>}
    {text && !found.length && <p className="small muted" role="status">No {one} matches “{text.trim()}”.</p>}
    {total > found.length && <p className="small muted" role="status">The first {found.length} of {total.toLocaleString()}. Search to find the others.</p>}
  </fieldset>;
}

/** A preview in two sentences. */
function Summary({ plan }: { plan: Plan }) {
  const { agent, skills, files, evidence, limits, gaps_total: open } = plan;
  if (!agent) return null;  // one that is gone or cannot be used: what stops the run says so
  return <p>
    <b>{agent.name}</b>{skills.length > 0 && <> with {skills.map((skill, i) => <span key={skill.path}>{i > 0 && ", "}<b>{skill.name}</b></span>)}</>}{" "}
      gets {several(files.length, "file")} of {shortName(plan.repository.id)} and {several(evidence.length, "definition")}.{" "}
    {plan.context_only ? "It reads no other definition" : `It may read up to ${several(limits.reads, "more definition")}`}, has {time(limits.seconds)}, and changes nothing.
    {plan.model.id && <> All of it goes to {whoseModel(plan.model)}.</>}
    {open > 0 && <> {open === 1 ? "One point is" : `${open.toLocaleString()} points are`} open already, and will be listed with the answer.</>}
  </p>;
}

/** Why nothing can run as it was asked, and what to do where no chat model is set up. */
function Blocked({ plan }: { plan: Plan }) {
  const { user, status } = useApp();
  const [choosing, setChoosing] = useState(false);
  const own = status.chat?.copilot?.offered;
  return <Alert role="status"><b>This cannot run yet.</b>
    <ul className="context-list">{plan.blocking.map(stop => <li key={stop.code + stop.message}><Said text={stop.message} />
      {stop.code === "no_model" && <> {canMaintain(user) ? <>Whoever runs this app names one in <span className="mono">IHUB_CHAT_MODEL</span>, as its guide shows.</>
        : "Ask whoever runs this app to set one up."}{own && " You can also run it on your own GitHub Copilot."}</>}</li>)}</ul>
    {own && plan.blocking.some(stop => stop.code === "no_model") && <Toolbar><Button size="small" onClick={() => setChoosing(true)}>Choose your model</Button></Toolbar>}
    {choosing && <ChatModelDialog onClose={() => setChoosing(false)} />}
  </Alert>;
}

/** Why there is no agent to pick, with what to do for those who can do something about it. */
function Unavailable({ state }: { state: Choices["state"] }) {
  const { user } = useApp();
  const maintains = canMaintain(user);
  const [title, does, others] = ({
    off: ["Investigations are not set up", "Whoever runs this app lists the repositories that hold your teams' agents. Agent assets shows how.",
      "Ask a developer to set them up."],
    broken: ["The list of repositories has a mistake", "Nothing from Git is used until it is corrected. Agent assets says what is wrong.",
      "A developer has to correct it before anybody can investigate."],
    empty: ["No agents have been read yet", "Sync a repository under Agent assets.", "Ask a developer to sync your team's repository."],
    ready: ["There is no agent to answer with", "The repositories hold none that can be used here. Agent assets says why for each file.",
      "The repositories open to you hold none. Ask a developer."],
  } as const)[state];
  return <EmptyState icon={Bot} title={title} action={maintains && <Link variant="default" size="small" path="assets">Open Agent assets</Link>}>
    {maintains ? does : others}</EmptyState>;
}

/** What this person asked about the same definition before. */
function Earlier({ about }: { about: string }) {
  const list = usePaged<Listed>("/api/investigations" + qs({ ref: about, limit: 5 }));
  if (!list.items.length) return null;
  return <Card className="stack"><h2>You asked before</h2>
    <ul className="investigate-earlier">{list.items.map(item => <li key={item.id}><Link path={`investigations/${item.id}`}>{item.question}</Link>
      <span className="cluster small muted">{when(item.asked_at)}{item.status !== "ok" && <Status status={item.status} />}</span></li>)}</ul>
    {list.more && <Link className="small" path={"investigations" + qs({ about })}>All {list.total.toLocaleString()}</Link>}
  </Card>;
}
