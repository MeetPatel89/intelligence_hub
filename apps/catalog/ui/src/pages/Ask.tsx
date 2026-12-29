import { InspectRun, conversationId } from "./runs/InspectRun";
import { Fragment, useEffect, useRef, useState } from "react";
import { ListTree, MessageSquare, SquarePen, Trash } from "../ui/icons";
import { Button, Card, EmptyState, Field, IconButton, Page } from "../ui";
import { Dialog, useDialogs } from "../ui/Dialog";
import { Menu, type MenuItem } from "../ui/Menu";
import { api, canObserve, qs } from "../api";
import { useApp, usePaged } from "../state";
import { Activity, useActivity, type ActivityRun } from "../activity";
import { AssistantTurn, ChatError, ChatHeader, ChatLayout, Composer, ConversationList, Thread, UserTurn, Welcome, type ConversationEntry } from "../chat";
import { date } from "../studio/shared";
import { Answer, type AskRequest } from "./ask/Answer";
import { KeptTurn, type Kept, type Recorded } from "./ask/Kept";

const stored = (key: string, fallback: string) => { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } };
const store = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* Kept for this page only. */ } };

const CATEGORIES = [
  ["wrong_rows_included", "Wrong rows included"],
  ["wrong_rows_missing", "Rows missing"],
  ["wrong_value", "Wrong value / code / identifier"],
  ["wrong_columns", "Wrong columns"],
  ["should_have_asked", "Should have asked me"],
];

/** How many turns a conversation opens with, and how many of the latest show their answers by themselves. An
 * answer is one read of its run, so the earlier ones wait until someone asks for them. */
const PAGE = 20;
const SHOWN = 3;
/** A conversation is called by the start of its first question, as the server calls it. */
const TITLE = 200;
const brief = (text: string, most = 60) => text.length > most ? text.slice(0, most - 1).trimEnd() + "…" : text;
/** Whether the address still names this conversation. It is read from the window, which is ahead of the app's
 * route while a navigation someone else started is on its way. */
const addressed = (id: string) => window.location.hash.replace(/^#\/?/, "").split("?")[0] === `ask/${id}`;
const count = (n: number) => n.toLocaleString("en-US");

/** One question and its answer. `request` is what the answer on screen was asked with; a refinement (a suggested
 * query, inputs, grouping, a session override) asks again and replaces the answer in place. A turn read back from
 * the server has what the conversation keeps of it (`kept`), and its answer once that is read from its run. */
type Turn = {
  id: string; request: AskRequest; res: any | null; activity: ActivityRun | null;
  failure: { message: string; request: AskRequest; stopped: boolean } | null;
  kept?: Kept; recorded?: Recorded; answeredAt?: string;
};

/** What a recorded answer was asked with, as a request to ask it again. */
const requested = (question: string, asked: any): AskRequest => ({
  question, target: asked?.target === "draft" && asked.cs_id ? "draft" : "published", csId: asked?.cs_id ?? null,
  parameters: asked?.parameters || {}, dimension: asked?.dimension || undefined,
  overrides: Object.fromEntries((asked?.overrides || []).map(({ element, ...change }: any) => [element, change])),
  pick: asked?.verified_query ? { verified_query: asked.verified_query } : asked?.route === "catalog" ? { route: "catalog" } : {},
});

const fromKept = (kept: Kept, show: boolean): Turn => ({
  id: kept.key, kept, res: null, activity: null, failure: null,
  request: { question: kept.question, target: "published", csId: null, parameters: {}, overrides: {}, pick: {} },
  recorded: kept.status === "pending" ? "pending" : kept.status !== "ok" ? "unanswered" : show ? "reading" : "unread",
});

/** The answering agent as a conversation, with the person's earlier conversations beside it. The server keeps
 * each one: a question is sent alone with the conversation's id and its own turn id, and is read with the earlier
 * turns' questions, plans and outcomes, so a follow-up can leave unsaid what an earlier answer settled. A
 * refinement, Retry or Ask again sends the same turn id, which replaces that turn and reads only the turns before
 * it. The address names the conversation, so a reload, Back or a bookmark opens it again: its turns come from the
 * server without rows, and an answer is read from its run when it is shown. Another persona or domain starts a
 * new chat, and so does a deployment that keeps no conversations, which has no list either. */
export function Ask() {
  const { model, csId, setCsId, status, toast, refreshAll, user, domain: domainId, setDomain, route, go } = useApp();
  const { confirm } = useDialogs();
  const domain: any = model.elements.domain[domainId];
  const examples: string[] = domain?.ai_context?.examples || [];
  const history = !!status?.conversations?.answering;
  const routeId = history ? route.parts[1] : undefined;
  const [question, setQuestion] = useState("");
  const [wanted, setTarget] = useState<"draft" | "published">(csId ? "draft" : "published");
  const target = wanted === "draft" && csId ? "draft" : "published"; // never claim "draft" without an active change set
  // Developers and reviewers choose the planner and can see the trace; everyone else gets the default.
  const developer = ["developer", "reviewer"].includes(user.role);
  const [planner, setPlanner] = useState<"auto" | "rules">(() => stored("verify.planner", "auto") === "rules" ? "rules" : "auto");
  const [tracing, setTracing] = useState(() => stored("verify.trace", "0") === "1");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [sent, setSent] = useState(0);
  const [report, setReport] = useState<{ turn: string; step: number | null } | null>(null);
  const activity = useActivity();
  const stopper = useRef<AbortController | null>(null);
  // Names this conversation on the server, in the run record and in the address: the same on Retry and
  // refinements, new with New chat. `live` is the same id for work that outlives a render, and `named` says
  // whether the address carries it yet, which it does from the first question on.
  const [conversation, setConversation] = useState(conversationId);
  const live = useRef(conversation);
  const named = useRef(false);
  const [title, setTitle] = useState("");
  const [opening, setOpening] = useState<"reading" | "gone" | "failed" | null>(null);
  // Turns the server keeps before the ones on the page, and how often some of them were added to it.
  const [earlier, setEarlier] = useState(0);
  const [added, setAdded] = useState(0);
  const [readingEarlier, setReadingEarlier] = useState(false);
  // When this visit last added to the conversation: it leads the list from then on.
  const [touched, setTouched] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setQ(search.trim()), 250);
    return () => clearTimeout(timer);
  }, [search]);
  const list = usePaged<ConversationEntry>(history ? `/api/conversations${qs({ domain: domainId, q, limit: 30 })}` : null);
  const place = `${user.name}:${user.role}:${domainId}`;
  const placed = useRef(place);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stopper.current?.abort(); };
  }, []);
  const busy = busyId !== null;

  // One run at a time: the composer shows Stop and every refinement control is disabled while it works.
  const run = async (id: string, request: AskRequest) => {
    if (stopper.current) return;
    const stop = new AbortController();
    stopper.current = stop;
    // A run stopped by leaving its conversation changes nothing on the page it left.
    const here = () => mounted.current && stopper.current === stop;
    const patch = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns(all => all.map(turn => turn.id === id ? { ...turn, ...change(turn) } : turn));
    // A new answer is no longer the one read back from an earlier visit.
    const asked = { request, recorded: undefined, answeredAt: undefined };
    patch(() => ({ failure: null }));
    setBusyId(id);
    activity.start();
    // The answer arrives before its summary: the table is shown while the summary is still being written.
    let answered = false;
    try {
      const res = await api.stream("/api/ask", {
        question: request.question, cs_id: request.target === "draft" ? request.csId : null, domain: domainId,
        ...(developer ? { planner, trace: tracing } : {}),
        parameters: request.parameters, dimension: request.dimension,
        overrides: Object.entries(request.overrides).map(([element, o]) => ({ element, ...o })), ...request.pick,
        session: live.current, turn: id, summary: true,
      }, { onEvent: event => { if (here()) activity.onEvent(event); }, signal: stop.signal, onPartial: shown => {
        answered = true;
        if (here()) patch(() => ({ ...asked, res: shown }));
      } });
      if (!here()) return;
      patch(() => ({ ...asked, res, activity: activity.finish() }));
    } catch (e: any) {
      if (!here()) return;
      const stopped = stop.signal.aborted;
      if (answered) {
        // The answer is on the page and stays: only its summary was stopped, or lost with the connection.
        const summary = { status: stopped ? "stopped" : "failed", reason: stopped ? "Stopped." : e?.message || "The summary could not be written." };
        patch(turn => ({ res: turn.res && { ...turn.res, summary }, activity: activity.finish(stopped) }));
        return;
      }
      activity.finish(stopped);
      // A stopped refinement leaves the answer it was refining; anything else is shown in the turn with Retry.
      patch(turn => ({ failure: stopped && turn.res ? null
        : { message: stopped ? "Stopped." : e?.message || "The question could not be answered.", request, stopped } }));
    } finally {
      if (here()) {
        stopper.current = null;
        setBusyId(null);
        list.reload(); // the conversation is the one added to last
      }
    }
  };
  // Whatever is running belongs to the conversation being left: it stops, and its turn stays there to ask again.
  const leave = () => {
    stopper.current?.abort();
    stopper.current = null;
    activity.finish(true);
    setBusyId(null);
    setReport(null);
    setEarlier(0);
    setTouched(null);
    setTitle("");
    setTurns([]);
  };
  const fresh = () => {
    leave();
    live.current = conversationId();
    named.current = false;
    setConversation(live.current);
    setOpening(null);
  };
  const newChat = () => {
    if (named.current) go("ask"); // the address decides, as it does for Back
    else fresh();
    requestAnimationFrame(() => document.getElementById("ask-composer")?.focus());
  };

  // One turn's answer, read from its run. It lands only where it is still awaited: not on a turn asked again since.
  const readAnswer = async (id: string, key: string) => {
    const patch = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns(all => all.map(turn => turn.id === key && turn.recorded === "reading" ? { ...turn, ...change(turn) } : turn));
    setTurns(all => all.map(turn => turn.id === key && !turn.res ? { ...turn, recorded: "reading" } : turn));
    try {
      const found = await api.get(`/api/conversations/${encodeURIComponent(id)}/turns/${encodeURIComponent(key)}`);
      if (!mounted.current || live.current !== id) return;
      const state: Recorded = found.state === "pending" && found.turn.status !== "pending" ? "missing" : found.state;
      patch(turn => state === "recorded"
        ? { kept: found.turn, recorded: state, res: found.answer, request: requested(turn.request.question, found.asked), answeredAt: found.answered_at }
        : { kept: found.turn, recorded: found.turn.status === "unanswered" ? "unanswered" : state });
    } catch {
      if (mounted.current && live.current === id) patch(() => ({ recorded: "failed" }));
    }
  };
  // A conversation's latest turns, as the server keeps them.
  const read = async (id: string) => {
    setOpening("reading");
    try {
      const found = await api.get(`/api/conversations/${encodeURIComponent(id)}${qs({ limit: PAGE })}`);
      if (!mounted.current || live.current !== id) return;
      const kept: Kept[] = found.turns;
      setTitle(found.title);
      setEarlier(Math.max(0, found.total - kept.length));
      setTurns(kept.map((turn, i) => fromKept(turn, i >= kept.length - SHOWN)));
      setOpening(null);
      setSent(n => n + 1);
      // It is read where it was asked: a follow-up is a question of the same domain.
      const asked = kept[kept.length - 1]?.domain;
      if (asked && asked !== domainId && model.elements.domain[asked]) {
        placed.current = `${user.name}:${user.role}:${asked}`;
        setDomain(asked);
      }
      kept.slice(-SHOWN).filter(turn => turn.status === "ok").forEach(turn => readAnswer(id, turn.key));
    } catch (e: any) {
      if (mounted.current && live.current === id) setOpening(e?.status === 404 ? "gone" : "failed");
    }
  };
  const readEarlier = async () => {
    const id = live.current, first = turns[0]?.kept;
    if (!first || readingEarlier) return;
    setReadingEarlier(true);
    try {
      const found = await api.get(`/api/conversations/${encodeURIComponent(id)}${qs({ limit: PAGE, before: first.seq })}`);
      if (!mounted.current || live.current !== id) return;
      const kept: Kept[] = found.turns;
      setTurns(all => [...kept.filter(turn => !all.some(shown => shown.id === turn.key)).map(turn => fromKept(turn, false)), ...all]);
      setEarlier(n => kept.length ? Math.max(0, n - kept.length) : 0);
      setAdded(n => n + 1);
    } catch (e: any) {
      if (mounted.current && live.current === id) toast(e.message, "err");
    } finally {
      if (mounted.current) setReadingEarlier(false);
    }
  };
  const open = (id: string) => {
    leave();
    live.current = id;
    named.current = true;
    setConversation(id);
    read(id);
  };

  // The address decides which conversation is on the page: a link in the list, Back, a reload or a bookmark opens
  // the one it names, and an address that names none after one that did is a new chat.
  useEffect(() => {
    if (routeId === live.current) return; // the page wrote its own conversation into the address
    if (routeId) open(routeId);
    else if (named.current) fresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeId]);
  // Answers belong to who asked and where: another persona or domain starts a new chat, unless the page chose
  // the domain itself to read a conversation where it was asked. The header opens Home when it changes the
  // domain, so the address is changed here only while it still names the conversation being left.
  useEffect(() => {
    if (placed.current === place) return;
    placed.current = place;
    if (named.current && addressed(live.current)) go("ask");
    else fresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [place]);

  const ask = (text: string) => {
    if (busy || opening || !text.trim()) return;
    const request: AskRequest = { question: text.trim(), target, csId, parameters: {}, overrides: {}, pick: {} };
    const id = conversationId();
    setTurns(all => [...all, { id, request, res: null, activity: null, failure: null }]);
    if (!title) setTitle(request.question.slice(0, TITLE));
    setTouched(new Date().toISOString());
    setQuestion("");
    setSent(n => n + 1);
    if (history && !named.current) {
      named.current = true;
      go(`ask/${live.current}`, true);
    }
    run(id, request);
  };
  // A turn read back is asked again where the page stands now: the change set it was asked in may be long closed.
  const retarget = (request: AskRequest): AskRequest =>
    request.target === "draft" && request.csId === csId ? request : { ...request, target: "published", csId: null };

  // The turn is named so the server can refuse a question that only makes sense after the turns before it.
  const save = async (res: any, id: string) => {
    try {
      const r = await api.post("/api/examples", {
        question: res.question, cs_id: csId, domain: domainId, session: live.current, turn: id,
      });
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Test proposed in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const reported = report && turns.find(turn => turn.id === report.turn)?.res;
  const submitReport = async (e: any) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const body = {
      question: reported.question, trace: reported, step_index: report!.step,
      category: fd.get("category"), observed: fd.get("observed"), expected: fd.get("expected"),
    };
    const c = await api.post("/api/corrections", body);
    toast(`Reported as ${c.id}. A reviewer will triage it on the Issues page.`);
    setReport(null);
    refreshAll();
  };
  const remove = async (item: { id: string; title: string }) => {
    if (!await confirm({ title: "Delete this conversation?", action: "Delete", destructive: true,
      message: `“${brief(item.title, 120)}” and its questions are deleted. The record this deployment keeps of each answer stays until it expires.` })) return;
    try {
      await api.delete(`/api/conversations/${encodeURIComponent(item.id)}`);
    } catch (e: any) {
      if (e?.status !== 404) return toast(e.message, "err"); // one that is already gone is what was asked for
    }
    toast("Conversation deleted");
    if (!mounted.current) return; // the person has gone to another page, and stays there
    if (item.id === live.current) newChat();
    list.reload();
  };

  // The conversation on the page leads the list once this visit added to it, before the server says so.
  const mine = touched && !q ? { id: conversation, title, updated_at: touched } : null;
  const items = mine ? [mine, ...list.items.filter(item => item.id !== conversation)] : list.items;
  const days = status?.conversations?.retention_days;
  const deletable = history && routeId === conversation && turns.length > 0;
  const heading = title || list.items.find(item => item.id === conversation)?.title
    || (opening === "gone" ? "Conversation not found" : opening ? "Conversation" : "New chat");
  const actions: MenuItem[] = [
    ...(canObserve(user) && turns.length > 0 ? [{ label: "Find its runs", icon: ListTree, onSelect: () => go(`runs${qs({ session: conversation })}`) }] : []),
    ...(deletable ? [{ label: "Delete conversation", icon: Trash, danger: true, onSelect: () => remove({ id: conversation, title: heading }) }] : []),
  ];

  return (
    <Page className="chat-page">
      <ChatLayout remember="ask.rail" rail={history && <ConversationList items={items} current={conversation} path={id => `ask/${id}`}
        query={search} onQuery={setSearch} onNew={newChat} loading={list.loading} more={list.more} onMore={list.loadMore}
        actions={item => <Menu label={`Actions for “${brief(item.title)}”`}
          items={[{ label: "Delete", icon: Trash, danger: true, onSelect: () => remove(item) }]} />}
        note={days ? `A conversation is kept for ${count(days)} ${days === 1 ? "day" : "days"} after its last question.` : undefined} />}>
        <ChatHeader title={heading}
          alone={(turns.length > 0 || opening) && <IconButton variant="text" label="New chat" onClick={newChat}><SquarePen aria-hidden="true" /></IconButton>}
          actions={actions.length > 0 && <Menu label="Conversation actions" items={actions} />} />
        <Thread role="region" label="Conversation" busy={busy} sent={sent} earlier={added}>
          {opening === "reading" && <p className="muted" role="status">Opening the conversation…</p>}
          {opening === "gone" && <EmptyState icon={MessageSquare} title="This conversation is not here"
            action={<Button onClick={newChat}>Start a new chat</Button>}>
            It was deleted, or it is older than conversations are kept for, or it is not one of yours.</EmptyState>}
          {opening === "failed" && <ChatError onRetry={() => read(conversation)}>The conversation could not be read.</ChatError>}
          {turns.length === 0 && !opening && <Welcome title={domain?.label ? `Ask about ${domain.label}` : "Ask a business question"}>
            <p className="muted">Questions are answered from the published model or the draft change set. Every step of the interpretation links to the
              element that produced it; report a problem on the step that is wrong.</p>
            {examples.length > 0 && <div className="chips">
              {examples.map(q => <Button key={q} className="chip" onClick={() => ask(q)}>{q}</Button>)}
            </div>}
          </Welcome>}
          {earlier > 0 && !opening && <Button className="chat-earlier" variant="text" size="small" disabled={readingEarlier} onClick={readEarlier}>
            {readingEarlier ? "Reading…" : `Show earlier questions (${count(earlier)})`}</Button>}
          {turns.map((turn, i) => {
            const running = busyId === turn.id;
            const { res, request, failure } = turn;
            // The rows a run kept can be fewer than the answer returned.
            const rows = res?.rows_kept ?? res?.rows?.length ?? 0;
            const again = () => run(turn.id, retarget(request));
            return <Fragment key={turn.id}>
              <UserTurn>{request.question}</UserTurn>
              <AssistantTurn label="Answer" busy={running} meta={res && !res.error && [res.planner && `${res.planner} planner`,
                request.target === "draft" ? `draft ${request.csId}` : res.model_version != null && `v${res.model_version}`].filter(Boolean).join(" · ")}>
                {running ? <Activity key="live" run={activity.run} live /> : <Activity key="done" run={turn.activity} />}
                {res && turn.recorded === "recorded" && <p className="answer-then muted small">
                  Answered {date(turn.answeredAt!)}, and shown as it was then.
                  {!res.error && res.row_count > rows && (rows ? ` Its record kept the first ${count(rows)} of ${count(res.row_count)} rows.` : " Its record kept no rows.")}
                  {" "}<Button variant="text" size="small" className="inline" disabled={busy} onClick={again}>Ask again</Button>
                </p>}
                {res && <Answer n={i + 1} request={request} res={res} busy={busy} onAsk={ask}
                  onRefine={change => run(turn.id, { ...(turn.kept ? retarget(request) : request), ...change })}
                  onSave={() => save(res, turn.id)} onReport={step => setReport({ turn: turn.id, step })} />}
                {!res && turn.kept && !running && !failure && <KeptTurn kept={turn.kept} state={turn.recorded || "missing"} busy={busy}
                  onShow={() => readAnswer(conversation, turn.id)} onAgain={again}>
                  <InspectRun session={conversation} label="Find its run" />
                </KeptTurn>}
                {failure && !running && <ChatError alert={!failure.stopped} onRetry={() => run(turn.id, failure.request)}>{failure.message}{" "}
                  <InspectRun session={conversation} /></ChatError>}
              </AssistantTurn>
            </Fragment>;
          })}
        </Thread>
        <div className="chat-dock">
          <Composer id="ask-composer" className="question-bar" value={question} onChange={setQuestion} onSubmit={() => ask(question)}
            onStop={() => stopper.current?.abort()} busy={busy} disabled={!!opening} label="Business question"
            placeholder={turns.length ? "Ask a follow-up…" : "Ask a business question…"} sendLabel="Ask"
            options={<>
              <select aria-label="Model to verify" value={target} onChange={e => setTarget(e.target.value as any)} title="Which model answers the next question">
                <option value="published">Published v{model.published_version}</option>
                <option value="draft" disabled={!csId}>Draft {csId || "(no change set)"}</option>
              </select>
              {developer && <>
                <select aria-label="Planner" value={planner} title="Auto plans with the configured chat model when there is one"
                  onChange={e => { const v = e.target.value as "auto" | "rules"; setPlanner(v); store("verify.planner", v); }}>
                  <option value="auto">Planner: {status?.llm?.json_output ? "Auto (model)" : "Auto"}</option>
                  <option value="rules">Planner: Rules</option>
                </select>
                <label className="check"><input type="checkbox" checked={tracing}
                  onChange={e => { setTracing(e.target.checked); store("verify.trace", e.target.checked ? "1" : "0"); }} /> Trace</label>
              </>}
            </>} />
        </div>
      </ChatLayout>
      {report && reported && (
        <Dialog title={report.step === null ? "Report a problem with this answer" : `Report a problem with step ${report.step + 1}`} onClose={() => setReport(null)}>
          <form className="stack" onSubmit={submitReport}>
            {report.step !== null && <Card as="div" className="small">{reported.steps[report.step].text}</Card>}
            <Field>What is wrong?
              <select name="category">{CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
            </Field>
            <Field>What did you see?<textarea name="observed" rows={2} required placeholder={status.profile === "clinvar" ? "e.g. The same Variation ID appears several times." : "e.g. Licenses without accident and health coverage appear, with an empty product line."} /></Field>
            <Field>What did you expect?<textarea name="expected" rows={2} required placeholder={status.profile === "clinvar" ? "e.g. One row for each matching variant." : "e.g. Only licenses that actually cover accident and health."} /></Field>
            <div className="muted small">The full trace (typed query, SQL, model version, result) is attached automatically.</div>
            <Button type="submit" variant="primary">Submit report</Button>
          </form>
        </Dialog>
      )}
    </Page>
  );
}
