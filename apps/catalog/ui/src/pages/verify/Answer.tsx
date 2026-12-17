import { api, canObserve } from "../../api";
import { InspectRun } from "../runs/InspectRun";
import { useState } from "react";
import { Info, X } from "../../ui/icons";
import { Alert, Badge, Button, CopyButton, Disclosure, Field, IconButton } from "../../ui";
import { useApp, useLoad } from "../../state";
import { ResultTable, USE_LABEL, USE_TECH, refLabel } from "../../components";
import { TracePanel } from "../../trace";
import { SqlBlock } from "../../studio/shared";

export type Overrides = Record<string, { use?: string; keep_unmatched?: boolean }>;
/** A suggested verified query the person chose, or "catalog" when they declined the suggestions. */
export type Choice = { verified_query?: string; route?: "catalog" };
/** Everything one answer was asked with. A refinement sends the same request with one part changed. */
export type AskRequest = {
  question: string; target: "draft" | "published"; csId: string | null;
  parameters: Record<string, string | number>; dimension?: string; overrides: Overrides; pick: Choice;
};

const OTHER_USES: Record<string, [string, string][]> = {
  qualify: [["exclude", "Keep rows with no match instead"], ["expand", "Show the related rows instead"]],
  exclude: [["qualify", "Keep rows that have a match instead"]],
  enrich: [["qualify", "Only keep rows that have a match"]],
  expand: [["qualify", "Only keep rows that have a match"]],
};

const cell = (value: unknown) => value === null || value === undefined ? "" : String(value).replace(/[\t\n]/g, " ");

function Inputs({ inputs, request, busy, onRun }: {
  inputs: { name: string; label: string; type: string }[]; request: AskRequest; busy: boolean;
  onRun: (parameters: AskRequest["parameters"]) => void;
}) {
  const [values, setValues] = useState(request.parameters);
  return <form className="answer-inputs row gap wrap" onSubmit={e => { e.preventDefault(); onRun(values); }}>
    {inputs.map(p => <Field key={p.name}>{p.label} <input required type={p.type === "integer" ? "number" : "text"}
      value={values[p.name] ?? ""} onChange={e => setValues({ ...values, [p.name]: p.type === "integer" ? Number(e.target.value) : e.target.value })} /></Field>)}
    <Button type="submit" variant="primary" disabled={busy}>Run {request.pick.verified_query ? "this" : "approved"} query</Button>
  </form>;
}

const count = (n: number) => n.toLocaleString("en-US");

/** What the model wrote about the result: a few sentences, findings with their figures, what the catalog says that
 * bears on them and questions to ask next. It arrives after the table, so it has a pending state, and it can fail
 * or be stopped without the answer changing. The model wrote it from figures of the result, and the note says so. */
function Summary({ summary, which, busy, onAsk }: { summary: any; which: string; busy: boolean; onAsk: (question: string) => void }) {
  // The rows it read are the first the answer returned: fewer than the answer has when it stopped at its limit,
  // and fewer than it returned when they were too many to read.
  const basis = summary.basis;
  const read = basis?.profiled_rows ?? basis?.rows;
  const all = basis?.total_rows ?? (basis?.complete || basis?.profiled_rows != null ? basis.rows : null);
  const partly = basis && (!basis.complete || basis.profiled_rows != null) && (all != null
    ? `It describes the first ${count(read)} of ${count(all)} rows.`
    : `It describes the first ${count(read)} rows; the answer has more.`);
  return <section className="answer-section answer-summary" aria-label={"Summary" + which}>
    <h2 className="answer-label">Summary</h2>
    {summary.status === "pending" && <p className="muted" role="status">Writing a summary of this result…</p>}
    {summary.status !== "pending" && summary.status !== "ok" && <p className="muted small" role="status">
      {summary.status === "stopped" ? "The summary was stopped before it was written." : `No summary was written. ${summary.reason || ""}`}</p>}
    {summary.status === "ok" && <>
      <p className="summary-text">{summary.text}</p>
      {summary.highlights?.length > 0 && <ul className="summary-points">
        {summary.highlights.map((point: string, i: number) => <li key={i}>{point}</li>)}</ul>}
      {summary.context?.length > 0 && <div className="summary-context">
        <h3 className="answer-label">Good to know</h3>
        <ul className="summary-points">{summary.context.map((note: string, i: number) => <li key={i}>{note}</li>)}</ul>
      </div>}
      <p className="summary-source muted small">{partly} Written by the model from figures of this result. Check them against the table.</p>
      {summary.follow_ups?.length > 0 && <>
        <h3 className="answer-label">Ask next</h3>
        <div className="chips">{summary.follow_ups.map((question: string) =>
          <Button key={question} className="chip" disabled={busy} onClick={() => onAsk(question)}>{question}</Button>)}</div>
      </>}
    </>}
  </section>;
}

/** One answer in the Verify conversation: the result first, then how the question was read and the SQL behind it.
 * Its controls ask again with the same question, so the answer changes in place. */
export function Answer({ n, request, res, busy, onRefine, onAsk, onSave, onReport }: {
  n: number; request: AskRequest; res: any; busy: boolean; onRefine: (change: Partial<AskRequest>) => void;
  onAsk: (question: string) => void; onSave: () => void; onReport: (step: number | null) => void;
}) {
  const { model, user, failing, setSelection, setRightTab } = useApp();
  // A conversation holds several answers: from the second on, each names its regions so they stay distinguishable.
  const which = n > 1 ? `, answer ${n}` : "";
  const inspect = <InspectRun runId={res.run_id} />;
  const trace = res.trace && <TracePanel trace={res.trace} label={"Developer trace" + which} inspect={inspect} />;
  const { overrides } = request;

  // Design 2.2: answers built on uncertified, stale or failing definitions say so — per field and relationship used.
  const used = [...new Set<string>((res.steps || []).map((s: any) => s.element).filter(Boolean))];
  // The index has each element's state; the fields an answer used are asked for by name.
  const nested = used.filter((ref) => ref.includes("/")).slice(0, 200);
  const [states] = useLoad<Record<string, any>>(() => nested.length ? api.post("/api/model/certifications", { refs: nested })
    : Promise.resolve({}), [nested.join(" "), model.published_version]);
  const caveats = used.flatMap((ref) => {
    const cert = model.certifications?.[ref] ?? states?.[ref];
    const aspects: [string, any][] = Object.entries(cert?.aspects || {});
    const missing = aspects.filter(([, v]) => !v).map(([a]) => a);
    const stale = aspects.filter(([, v]) => v?.stale?.length).map(([a]) => a);
    return [
      ...(failing[ref]?.length ? [{ ref, kind: "err", text: `failing: ${failing[ref][0]}` }] : []),
      ...(stale.length ? [{ ref, kind: "warn", text: `stale ${stale.join(", ")}` }] : []),
      ...(missing.length ? [{ ref, kind: "warn", text: `${missing.join(", ")} not certified` }] : []),
    ];
  });
  const relOf = (s: any) => {
    const m = /^relationship:(.+)$/.exec(s.element || "");
    return m ? model.elements.relationship?.[m[1]] || null : null;
  };
  const override = (element: string, patch: any) => {
    const next = { ...overrides };
    if (patch === null) delete next[element];
    else next[element] = { ...next[element], ...patch };
    onRefine({ overrides: next });
  };
  const selectStep = (s: any) => {
    const [kind, rest] = s.element.split(":");
    const [id, ...sub] = rest.split("/");
    setSelection({ kind, id, sub: sub.length ? sub.join("/") : undefined });
    setRightTab("inspector");
  };
  const chosen = res.routing?.chosen;
  // What the planner was shown of the conversation, and whether the plan depends on it (see Verify).
  const earlier = res.conversation;
  const turns = (n: number) => `${n} earlier turn${n === 1 ? "" : "s"}`;
  const continued = earlier?.sent > 0 && [
    earlier.used ? `Follow-up: planned from this question and ${turns(earlier.sent)} of the conversation.`
      : res.error ? `The planner read this question with ${turns(earlier.sent)} of the conversation.`
      : `The planner was shown ${turns(earlier.sent)}; this answer does not depend on them.`,
    earlier.omitted > 0 && `${turns(earlier.omitted)} ${earlier.omitted === 1 ? "was" : "were"} left out to fit.`,
  ].filter(Boolean).join(" ");

  return <>
    {res.suggestions?.length > 0 && <section className="suggestions" aria-label={"Did you mean…" + which}>
      <h2>Did you mean…</h2>
      <p className="muted small">These approved questions are close to yours. Choose one to run its reviewed SQL.</p>
      <ul className="suggestion-list">{res.suggestions.map((s: any) => <li key={s.name}>
        <div className="grow">
          <div className="suggestion-question">{s.question}</div>
          <div className="muted small">{[s.label, s.why, s.inputs?.length ? `asks for ${s.inputs.join(", ")}` : ""].filter(Boolean).join(" · ")}</div>
        </div>
        <Button size="small" disabled={busy} onClick={() => onRefine({ pick: { verified_query: s.name }, parameters: {} })}>Run this query</Button>
      </li>)}</ul>
      <Button variant="text" disabled={busy} onClick={() => onRefine({ pick: { route: "catalog" }, parameters: {} })}>None of these, answer from the catalog</Button>
    </section>}
    {res.error && !res.suggestions?.length && <Alert tone="danger">Could not answer: {res.error} {res.element && <span className="mono small">({res.element})</span>}</Alert>}
    {res.unanswerable && res.examples?.length > 0 && <section aria-label={"Questions this catalog answers" + which}>
      <p className="muted small">Questions this catalog answers:</p>
      <div className="chips">{res.examples.map((question: string) =>
        <Button key={question} className="chip" disabled={busy} onClick={() => onAsk(question)}>{question}</Button>)}</div>
    </section>}
    {!!res.inputs?.length && <Inputs inputs={res.inputs} request={request} busy={busy} onRun={parameters => onRefine({ parameters })} />}
    {continued && <p className="muted small">{continued}</p>}
    {earlier && !earlier.stored && <p className="muted small">This turn could not be saved, so a follow-up will not be read with it.</p>}
    {res.error && trace}
    {res.error && !trace && canObserve(user) && res.run_id && <div className="chat-actions pinned">{inspect}</div>}
    {!res.error && <>
      {res.approved === false && <Alert tone="warning" role="status"><b>Unapproved draft.</b> This verified query has no release approval
        for its current definition. Use the answer to test the draft only.</Alert>}
      {res.summary && <Summary summary={res.summary} which={which} busy={busy} onAsk={onAsk} />}
      <section className="answer-section answer-result">
        <h2 className="answer-label">Result: <span className="muted">{res.row_count} {res.row_count === 1 ? "row" : "rows"}</span>
          {res.truncated && <Badge tone="warning">truncated</Badge>}</h2>
        <ResultTable columns={res.columns} rows={res.rows} label={"Result" + which} />
      </section>
      <section className="answer-section answer-interpretation">
        <h2 className="answer-label">Interpretation</h2>
        <ol className="steps">
          {res.steps.map((s: any, i: number) => (
            <li key={i}><div className="interpret-step">
              <span className="interpret-text">
                {s.element ? <Button variant="text" className="inline" onClick={() => selectStep(s)} title="Show the definition this step used in the Inspector">{s.text}</Button> : s.text}
                {s.use && <Badge kind={s.use === "qualify" || s.use === "exclude" ? "ok" : ""} title={USE_TECH[s.use]}>{USE_LABEL[s.use]}</Badge>}
                {(() => {
                  const rel = relOf(s);
                  if (!rel) return null;
                  const keeps = overrides[s.element]?.keep_unmatched ?? rel.join_type === "left_outer";
                  const options: [string, string][] = [
                    ...(OTHER_USES[s.use] || []).map(([u, label]): [string, string] => [`use:${u}`, label]),
                    ...(s.use === "expand" || s.use === "enrich" ? [[`keep:${!keeps}`, keeps ? "Drop rows with no match" : "Keep rows with no match"] as [string, string]] : []),
                  ];
                  if (!options.length) return null;
                  return (
                    <select className="tiny-select" value="" disabled={busy} title="Adjust how this answer uses the relationship. Nothing is saved."
                      onChange={(e) => {
                        const [k, v] = e.target.value.split(":");
                        override(s.element, k === "use" ? { use: v } : { keep_unmatched: v === "true" });
                      }}>
                      <option value="">For this session…</option>
                      {options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                    </select>
                  );
                })()}
              </span>
              <Button className="step-report" variant="text" size="small" aria-label={`Report a problem with step ${i + 1}`}
                onClick={() => onReport(i)}>Report…</Button>
            </div></li>
          ))}
        </ol>
        {res.routing && <div className="routing-line small"><span className="muted">Routed to</span> {chosen ? refLabel(model, chosen) : "the catalog"}
          <span className="muted"> · {res.routing.reason}</span></div>}
        {res.notes.map((n: string, i: number) => <div key={i} className="muted small"><Info className="inline-icon" aria-hidden="true" /> {n}</div>)}
        {Object.keys(overrides).length > 0 && (
          <div className="override-bar small">
            <b>Session overrides</b> (this answer only, not saved):
            {Object.entries(overrides).map(([el, o]) => (
              <span key={el} className="chip static">
                {refLabel(model, el)}: {[o.use && `as ${USE_LABEL[o.use]}`, o.keep_unmatched !== undefined && (o.keep_unmatched ? "keep unmatched" : "drop unmatched")].filter(Boolean).join(", ")}
                <IconButton label="Remove override" variant="text" size="small" disabled={busy} onClick={() => override(el, null)}><X aria-hidden="true" /></IconButton>
              </span>
            ))}
            <span className="muted">If the model itself should behave this way, use Report on the step so it gets fixed for everyone.</span>
          </div>
        )}
        {caveats.length > 0 && (
          <div className="small">
            <Badge kind="warn">answer relies on definitions that are not fully certified</Badge>{" "}
            {caveats.map((c, i) => <span key={i} className={c.kind === "err" ? "err-text" : ""}>{i > 0 && "; "}{refLabel(model, c.ref)} ({c.text})</span>)}
          </div>
        )}
        {Object.keys(res.compatible_dimensions || {}).length > 0 && <Field className="answer-grouping">Group by <select aria-label="Approved grouping"
          value={res.dimension || ""} disabled={busy} onChange={e => onRefine({ dimension: e.target.value || undefined })}>
          <option value="">All counted records</option>{Object.entries<string>(res.compatible_dimensions).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></Field>}
        <div className="small"><span className="muted">Result grain</span> <b>{res.grain}</b></div>
      </section>
      <Disclosure className="answer-sql" title={<>SQL <span className="muted small">Generated from the model</span></>}>
        <SqlBlock sql={res.sql} />
        <div className="row between gap wrap">
          <span className="small">Parameters <span className="mono">{JSON.stringify(res.params)}</span></span>
          <CopyButton text={res.sql} label="Copy SQL" />
        </div>
      </Disclosure>
      {trace}
      <div className="chat-actions answer-actions pinned">
        {user.role !== "viewer" && !["published_recipe", "draft_recipe"].includes(res.planner) && <Button size="small" onClick={onSave} disabled={!!earlier?.used}
          title={earlier?.used ? "This answer depends on earlier turns. A test is one question that stands on its own: ask it in full to save it."
            : "Proposed in the change set; a business owner confirms the expected answer"}>Looks right — save as a test</Button>}
        <Button size="small" onClick={() => onReport(null)}>Something is wrong — report</Button>
        {!trace && inspect}
        <CopyButton label="Copy result" text={[res.columns.map((c: any) => cell(c.label ?? c)), ...res.rows.map((r: any[]) => r.map(cell))].map(r => r.join("\t")).join("\n")} />
      </div>
    </>}
  </>;
}
