import { Info, X } from "../ui/icons";
import { Alert, Badge, Button, Card, Disclosure, Field, IconButton, Page, PageHeader } from "../ui";
import { Dialog } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { ResultTable, USE_LABEL, USE_TECH, refLabel } from "../components";
import { TracePanel } from "../trace";
import { Activity, useActivity } from "../activity";

const stored = (key: string, fallback: string) => { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } };
const store = (key: string, value: string) => { try { localStorage.setItem(key, value); } catch { /* Kept for this page only. */ } };

const OTHER_USES: Record<string, [string, string][]> = {
  qualify: [["exclude", "Keep rows with no match instead"], ["expand", "Show the related rows instead"]],
  exclude: [["qualify", "Keep rows that have a match instead"]],
  enrich: [["qualify", "Only keep rows that have a match"]],
  expand: [["qualify", "Only keep rows that have a match"]],
};

const CATEGORIES = [
  ["wrong_rows_included", "Wrong rows included"],
  ["wrong_rows_missing", "Rows missing"],
  ["wrong_value", "Wrong value / code / identifier"],
  ["wrong_columns", "Wrong columns"],
  ["should_have_asked", "Should have asked me"],
];

export function Verify() {
  const { model, csId, setCsId, status, toast, refreshAll, setSelection, user, setRightTab, domain: domainId, failing } = useApp();
  const domain: any = model.elements.domain[domainId];
  const examples: string[] = domain?.ai_context?.examples || [];
  const [parameters, setParameters] = useState<Record<string,string | number>>({});
  const [question, setQuestion] = useState(examples[0] || "");
  // A suggested verified query the person chose, or "catalog" when they declined the suggestions.
  const [pick, setPick] = useState<{ verified_query?: string; route?: "catalog" }>({});
  // Session overrides (design 7.1): how this conversation uses a relationship, within what it allows. Never saved.
  const [overrides, setOverrides] = useState<Record<string, { use?: string; keep_unmatched?: boolean }>>({});
  useEffect(() => {
    setQuestion(examples[0] || "");
    setRes(null);
    setOverrides({});
    setParameters({});
    setPick({});
  }, [domainId]);
  const [wanted, setTarget] = useState<"draft" | "published">(csId ? "draft" : "published");
  const target = wanted === "draft" && csId ? "draft" : "published"; // never claim "draft" without an active change set
  // Developers and reviewers choose the planner and can see the trace; everyone else gets the default.
  const developer = ["developer", "reviewer"].includes(user.role);
  const [planner, setPlanner] = useState<"auto" | "rules">(() => stored("verify.planner", "auto") === "rules" ? "rules" : "auto");
  const [tracing, setTracing] = useState(() => stored("verify.trace", "0") === "1");
  const [res, setRes] = useState<any>(null);
  const [report, setReport] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  // Design 2.2: answers built on uncertified, stale or failing definitions say so — per field and relationship used.
  const used = [...new Set<string>((res?.steps || []).map((s: any) => s.element).filter(Boolean))];
  const caveats = used.flatMap((ref) => {
    const cert = model.certifications?.[ref];
    const aspects: [string, any][] = Object.entries(cert?.aspects || {});
    const missing = aspects.filter(([, v]) => !v).map(([a]) => a);
    const stale = aspects.filter(([, v]) => v?.stale?.length).map(([a]) => a);
    return [
      ...(failing[ref]?.length ? [{ ref, kind: "err", text: `failing: ${failing[ref][0]}` }] : []),
      ...(stale.length ? [{ ref, kind: "warn", text: `stale ${stale.join(", ")}` }] : []),
      ...(missing.length ? [{ ref, kind: "warn", text: `${missing.join(", ")} not certified` }] : []),
    ];
  });
  const activity = useActivity();
  const relOf = (s: any) => {
    const m = /^relationship:(.+)$/.exec(s.element || "");
    return m ? model.elements.relationship?.[m[1]] || null : null;
  };

  const run = async (q = question, ov = overrides, dimension?: string, choice = pick) => {
    setBusy(true);
    activity.start();
    try {
      setRes(await api.stream("/api/ask", {
        question: q, cs_id: target === "draft" ? csId : null, domain: domainId,
        ...(developer ? { planner, trace: tracing } : {}),
        parameters, dimension, overrides: Object.entries(ov).map(([element, o]) => ({ element, ...o })), ...choice,
      }, { onEvent: activity.onEvent }));
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      activity.finish();
      setBusy(false);
    }
  };
  const choose = (choice: { verified_query?: string; route?: "catalog" }) => {
    setPick(choice);
    setParameters({});
    run(res?.question || question, overrides, undefined, choice);
  };
  const chosen = res?.routing?.chosen;
  const routedTo = chosen ? refLabel(model, chosen) : null;
  const override = (element: string, patch: any) => {
    const next = { ...overrides };
    if (patch === null) delete next[element];
    else next[element] = { ...next[element], ...patch };
    setOverrides(next);
    run(res?.question || question, next);
  };
  const save = async () => {
    try {
      const r = await api.post("/api/examples", { question: res.question, cs_id: csId, domain: domainId });
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Test proposed in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const submitReport = async (e: any) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const body = {
      question: res.question, trace: res, step_index: report.step,
      category: fd.get("category"), observed: fd.get("observed"), expected: fd.get("expected"),
    };
    const c = await api.post("/api/corrections", body);
    toast(`Reported as ${c.id}. A reviewer will triage it on the Issues page.`);
    setReport(null);
    refreshAll();
  };
  const selectStep = (s: any) => {
    if (!s.element) return;
    const [kind, rest] = s.element.split(":");
    const [id, ...sub] = rest.split("/");
    setSelection({ kind, id, sub: sub.length ? sub.join("/") : undefined });
    setRightTab("inspector");
  };

  return (
    <Page>
      <PageHeader title="Verify / ask" />
      <div className="muted small">
        Ask business questions against the published model or the draft change set. Every step of the interpretation links to the element that produced it;
        report a problem on the step that is wrong.
      </div>
      <form className="card question-bar" onSubmit={(e) => { e.preventDefault(); run(); }}>
        <input className="grow" aria-label="Business question" value={question} onChange={(e) => {setQuestion(e.target.value); setParameters({}); setPick({});}} />
        <select aria-label="Model to verify" value={target} onChange={(e) => { setTarget(e.target.value as any); setRes(null); }} title="Which model answers the question">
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
        <Button type="submit" variant="primary" disabled={busy}>Ask</Button>
      </form>
      {busy && <div className="card ask-activity"><Activity run={activity.run} live /></div>}
      <div className="chips">
        {examples.map((q: string) => (
          <Button key={q} className="chip" onClick={() => { setQuestion(q); setOverrides({}); setPick({}); run(q, {}, undefined, {}); }}>{q}</Button>
        ))}
      </div>
      {res?.suggestions?.length > 0 && <Card className="suggestions" aria-labelledby="suggestions-title">
        <h2 id="suggestions-title">Did you mean…</h2>
        <p className="muted small">These approved questions are close to yours. Choose one to run its reviewed SQL.</p>
        <ul className="suggestion-list">{res.suggestions.map((s: any) => <li key={s.name}>
          <div className="grow">
            <div className="suggestion-question">{s.question}</div>
            <div className="muted small">{[s.label, s.why, s.inputs?.length ? `asks for ${s.inputs.join(", ")}` : ""].filter(Boolean).join(" · ")}</div>
          </div>
          <Button size="small" disabled={busy} onClick={() => choose({ verified_query: s.name })}>Run this query</Button>
        </li>)}</ul>
        <Button variant="text" disabled={busy} onClick={() => choose({ route: "catalog" })}>None of these, answer from the catalog</Button>
      </Card>}
      {res?.error && !res.suggestions?.length && <Alert tone="danger">Could not answer: {res.error} {res.element && <span className="mono small">({res.element})</span>}</Alert>}
      {res?.error && res.trace && <Card><TracePanel trace={res.trace} /></Card>}
      {!!res?.inputs?.length && <form className="card row gap wrap" onSubmit={e => {e.preventDefault();run();}}>
        {res.inputs.map(p => <Field key={p.name}>{p.label} <input required type={p.type === "integer" ? "number" : "text"}
          value={parameters[p.name] ?? ""} onChange={e => setParameters({...parameters,[p.name]:p.type === "integer" ? Number(e.target.value) : e.target.value})}/></Field>)}
        <Button type="submit" variant="primary" disabled={busy}>Run {pick.verified_query ? "this" : "approved"} query</Button></form>}
      {res && !res.error && (
        <>
          {res.approved === false && <Alert tone="warning" role="status"><b>Unapproved draft.</b> This verified query has no release approval
            for its current definition. Use the answer to test the draft only.</Alert>}
          <Card className="answer-card">
            <h2>Interpretation <span className="muted small">({res.planner} planner, {target === "draft" ? `draft ${csId}` : `v${res.model_version}`})</span></h2>
            <ol className="steps">
              {res.steps.map((s: any, i: number) => (
                <li key={i}>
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
                      <select className="tiny-select" value="" title="Adjust how this answer uses the relationship, for this session only. Nothing is saved."
                        onChange={(e) => {
                          const [k, v] = e.target.value.split(":");
                          override(s.element, k === "use" ? { use: v } : { keep_unmatched: v === "true" });
                        }}>
                        <option value="">For this session…</option>
                        {options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                      </select>
                    );
                  })()}
                  <Button variant="text" size="small" onClick={() => setReport({ step: i })}>Report…</Button>
                </li>
              ))}
            </ol>
            {res.routing && <div className="routing-line small"><span className="muted">Routed to</span> {routedTo ?? "the catalog"}
              <span className="muted"> · {res.routing.reason}</span></div>}
            {res.notes.map((n: string, i: number) => <div key={i} className="muted small"><Info className="inline-icon" aria-hidden="true" /> {n}</div>)}
            {Object.keys(overrides).length > 0 && (
              <div className="override-bar small">
                <b>Session overrides</b> (this conversation only, not saved):
                {Object.entries(overrides).map(([el, o]) => (
                  <span key={el} className="chip static">
                    {refLabel(model, el)}: {[o.use && `as ${USE_LABEL[o.use]}`, o.keep_unmatched !== undefined && (o.keep_unmatched ? "keep unmatched" : "drop unmatched")].filter(Boolean).join(", ")}
                    <IconButton label="Remove override" variant="text" size="small" onClick={() => override(el, null)}><X aria-hidden="true" /></IconButton>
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
            {Object.keys(res.compatible_dimensions || {}).length > 0 && <Field>Group by <select aria-label="Approved grouping"
              value={res.dimension || ""} onChange={e => run(question,overrides,e.target.value || undefined)}>
              <option value="">All counted records</option>{Object.entries<string>(res.compatible_dimensions).map(([id,label]) => <option key={id} value={id}>{label}</option>)}</select></Field>}
            <div className="small">Result grain: <b>{res.grain}</b></div>
            <Disclosure title="SQL (generated from the model)">
              <pre className="sql">{res.sql}</pre>
              <div className="mono tiny">params: {JSON.stringify(res.params)}</div>
            </Disclosure>
          </Card>
          <Card className="answer-card">
            <div className="row between">
              <h2>Result: {res.row_count} row(s){res.truncated ? " (truncated)" : ""}</h2>
              <span className="row gap">
                {user.role !== "viewer" && !["published_recipe", "draft_recipe"].includes(res.planner) && <Button variant="primary" size="small" onClick={save} title="Proposed in the change set; a business owner confirms the expected answer">Looks right — save as a test</Button>}
                <Button size="small" onClick={() => setReport({ step: null })}>Something is wrong — report</Button>
              </span>
            </div>
            <ResultTable columns={res.columns} rows={res.rows} />
            {res.trace && <TracePanel trace={res.trace} />}
          </Card>
        </>
      )}
      {report && (
        <Dialog title={report.step === null ? "Report a problem with this answer" : `Report a problem with step ${report.step + 1}`} onClose={() => setReport(null)}>
          <form className="stack" onSubmit={submitReport}>
            {report.step !== null && <Card as="div" className="small">{res.steps[report.step].text}</Card>}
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
