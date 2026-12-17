import { InspectRun, conversationId } from "./runs/InspectRun";
import { Fragment, useEffect, useRef, useState } from "react";
import { SquarePen } from "../ui/icons";
import { Button, Card, Field, Page, PageHeader } from "../ui";
import { Dialog } from "../ui/Dialog";
import { api } from "../api";
import { useApp } from "../state";
import { Activity, useActivity, type ActivityRun } from "../activity";
import { AssistantTurn, ChatError, Composer, Thread, UserTurn, Welcome } from "../chat";
import { Answer, type AskRequest } from "./verify/Answer";

const stored = (key: string, fallback: string) => { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } };
const store = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* Kept for this page only. */ } };

const CATEGORIES = [
  ["wrong_rows_included", "Wrong rows included"],
  ["wrong_rows_missing", "Rows missing"],
  ["wrong_value", "Wrong value / code / identifier"],
  ["wrong_columns", "Wrong columns"],
  ["should_have_asked", "Should have asked me"],
];

/** One question and its answer. `request` is what the answer on screen was asked with; a refinement (a suggested
 * query, inputs, grouping, a session override) asks again and replaces the answer in place. */
type Turn = {
  id: number; request: AskRequest; res: any | null; activity: ActivityRun | null;
  failure: { message: string; request: AskRequest; stopped: boolean } | null;
};

/** The answering agent as a conversation. The server keeps it: each question is sent alone with the conversation's
 * id and its own turn id, and is read with the earlier turns' questions, plans and outcomes, so a follow-up can
 * leave unsaid what an earlier answer settled. A refinement or Retry sends the same turn id, which replaces that
 * turn and reads only the turns before it. App keys this page by persona and domain, so either change starts it afresh. */
export function Verify() {
  const { model, csId, setCsId, status, toast, refreshAll, user, domain: domainId } = useApp();
  const domain: any = model.elements.domain[domainId];
  const examples: string[] = domain?.ai_context?.examples || [];
  const [question, setQuestion] = useState("");
  const [wanted, setTarget] = useState<"draft" | "published">(csId ? "draft" : "published");
  const target = wanted === "draft" && csId ? "draft" : "published"; // never claim "draft" without an active change set
  // Developers and reviewers choose the planner and can see the trace; everyone else gets the default.
  const developer = ["developer", "reviewer"].includes(user.role);
  const [planner, setPlanner] = useState<"auto" | "rules">(() => stored("verify.planner", "auto") === "rules" ? "rules" : "auto");
  const [tracing, setTracing] = useState(() => stored("verify.trace", "0") === "1");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [sent, setSent] = useState(0);
  const [report, setReport] = useState<{ turn: number; step: number | null } | null>(null);
  const activity = useActivity();
  const stopper = useRef<AbortController | null>(null);
  const nextId = useRef(1);
  // Names this conversation on the server and in the run record: the same on Retry and refinements, new with New conversation.
  const conversation = useRef(conversationId());
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stopper.current?.abort(); };
  }, []);
  const busy = busyId !== null;

  // One run at a time: the composer shows Stop and every refinement control is disabled while it works.
  const run = async (id: number, request: AskRequest) => {
    if (stopper.current) return;
    const stop = new AbortController();
    stopper.current = stop;
    const patch = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns(all => all.map(turn => turn.id === id ? { ...turn, ...change(turn) } : turn));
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
        session: conversation.current, turn: String(id), summary: true,
      }, { onEvent: activity.onEvent, signal: stop.signal, onPartial: shown => {
        answered = true;
        if (mounted.current) patch(() => ({ request, res: shown }));
      } });
      if (!mounted.current) return;
      patch(() => ({ request, res, activity: activity.finish() }));
    } catch (e: any) {
      if (!mounted.current) return;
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
      if (stopper.current === stop) stopper.current = null;
      if (mounted.current) setBusyId(null);
    }
  };
  const ask = (text: string) => {
    if (busy || !text.trim()) return;
    const request: AskRequest = { question: text.trim(), target, csId, parameters: {}, overrides: {}, pick: {} };
    const id = nextId.current++;
    setTurns(all => [...all, { id, request, res: null, activity: null, failure: null }]);
    setQuestion("");
    setSent(n => n + 1);
    run(id, request);
  };
  const restart = () => {
    stopper.current?.abort();
    setTurns([]);
    setReport(null);
    conversation.current = conversationId();
  };

  // The turn is named so the server can refuse a question that only makes sense after the turns before it.
  const save = async (res: any, id: number) => {
    try {
      const r = await api.post("/api/examples", {
        question: res.question, cs_id: csId, domain: domainId, session: conversation.current, turn: String(id),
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

  return (
    <Page className="chat-page">
      <PageHeader title="Verify / ask" actions={turns.length > 0 &&
        <Button size="small" onClick={restart}><SquarePen aria-hidden="true" /> New conversation</Button>} />
      <Thread role="region" label="Conversation" busy={busy} sent={sent}>
        {turns.length === 0 && <Welcome title="Ask a business question">
          <p className="muted">Questions are answered from the published model or the draft change set. Every step of the interpretation links to the
            element that produced it; report a problem on the step that is wrong.</p>
          {examples.length > 0 && <div className="chips">
            {examples.map(q => <Button key={q} className="chip" onClick={() => ask(q)}>{q}</Button>)}
          </div>}
        </Welcome>}
        {turns.map((turn, i) => {
          const live = busyId === turn.id;
          const { res, request, failure } = turn;
          return <Fragment key={turn.id}>
            <UserTurn>{request.question}</UserTurn>
            <AssistantTurn label="Answer" busy={live} meta={res && !res.error
              && `${res.planner} planner · ${request.target === "draft" ? `draft ${request.csId}` : `v${res.model_version}`}`}>
              {live ? <Activity key="live" run={activity.run} live /> : <Activity key="done" run={turn.activity} />}
              {res && <Answer n={i + 1} request={request} res={res} busy={busy} onRefine={change => run(turn.id, { ...request, ...change })} onAsk={ask}
                onSave={() => save(res, turn.id)} onReport={step => setReport({ turn: turn.id, step })} />}
              {failure && !live && <ChatError alert={!failure.stopped} onRetry={() => run(turn.id, failure.request)}>{failure.message}{" "}
                <InspectRun session={conversation.current} /></ChatError>}
            </AssistantTurn>
          </Fragment>;
        })}
      </Thread>
      <div className="chat-dock">
        <Composer className="question-bar" value={question} onChange={setQuestion} onSubmit={() => ask(question)}
          onStop={() => stopper.current?.abort()} busy={busy} label="Business question" placeholder="Ask a business question…" sendLabel="Ask"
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
