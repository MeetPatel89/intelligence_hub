import { Dialog } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { Badge, Collapsible, Grid, USE_LABEL, USE_TECH, refLabel } from "../components";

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
  const [parameters, setParameters] = useState<Record<string,string | number>>({});
  const [question, setQuestion] = useState(domain?.example_questions?.[0] || "");
  // Session overrides (design 7.1): how this conversation uses a relationship, within what it allows. Never saved.
  const [overrides, setOverrides] = useState<Record<string, { use?: string; keep_unmatched?: boolean }>>({});
  useEffect(() => {
    setQuestion(domain?.example_questions?.[0] || "");
    setRes(null);
    setOverrides({});
    setParameters({});
  }, [domainId]);
  const [wanted, setTarget] = useState<"draft" | "published">(csId ? "draft" : "published");
  const target = wanted === "draft" && csId ? "draft" : "published"; // never claim "draft" without an active change set
  const [useLlm, setUseLlm] = useState(false);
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
  const relOf = (s: any) => {
    const m = /^dataset:([^/]+)\/relationships\/(.+)$/.exec(s.element || "");
    return m ? model.elements.dataset[m[1]]?.relationships.find((r: any) => r.id === m[2]) : null;
  };

  const run = async (q = question, ov = overrides, dimension?: string) => {
    setBusy(true);
    try {
      setRes(await api.post("/api/ask", {
        question: q, cs_id: target === "draft" ? csId : null, use_llm: useLlm, domain: domainId,
        parameters, dimension, overrides: Object.entries(ov).map(([element, o]) => ({ element, ...o })),
      }));
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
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
      toast(`Verified example proposed in ${r.change_set_id}`);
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
    <div className="page">
      <h2>Verify / ask</h2>
      <div className="muted small">
        Ask business questions against the published model or the draft change set. Every step of the interpretation links to the element that produced it;
        report a problem on the step that is wrong.
      </div>
      <form className="row gap" onSubmit={(e) => { e.preventDefault(); run(); }}>
        <input className="grow" value={question} onChange={(e) => {setQuestion(e.target.value); setParameters({});}} />
        <select value={target} onChange={(e) => { setTarget(e.target.value as any); setRes(null); }} title="Which model answers the question">
          <option value="published">Published v{model.published_version}</option>
          <option value="draft" disabled={!csId}>Draft {csId || "(no change set)"}</option>
        </select>
        {status?.llm?.json_output && (
          <label className="check"><input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} /> LLM planner</label>
        )}
        <button className="btn primary" disabled={busy}>{busy ? "…" : "Ask"}</button>
      </form>
      <div className="chips">
        {(domain?.example_questions || []).map((q: string) => (
          <button key={q} className="chip" onClick={() => { setQuestion(q); setOverrides({}); run(q, {}); }}>{q}</button>
        ))}
      </div>
      {res?.error && <div className="card err-text">Could not answer: {res.error} {res.element && <span className="mono small">({res.element})</span>}</div>}
      {!!res?.inputs?.length && <form className="card row gap wrap" onSubmit={e => {e.preventDefault();run();}}>
        {res.inputs.map(p => <label key={p.name}>{p.label} <input required type={p.type === "integer" ? "number" : "text"}
          value={parameters[p.name] ?? ""} onChange={e => setParameters({...parameters,[p.name]:p.type === "integer" ? Number(e.target.value) : e.target.value})}/></label>)}
        <button className="btn primary" disabled={busy}>Run approved query</button></form>}
      {res && !res.error && (
        <>
          <section className="card">
            <h3>Interpretation <span className="muted small">({res.planner} planner, {target === "draft" ? `draft ${csId}` : `v${res.model_version}`})</span></h3>
            <ol className="steps">
              {res.steps.map((s: any, i: number) => (
                <li key={i}>
                  <a onClick={() => selectStep(s)} title="Show the definition this step used in the Inspector">{s.text}</a>
                  {s.use && <Badge kind={s.use === "qualify" || s.use === "exclude" ? "ok" : ""} title={USE_TECH[s.use]}>{USE_LABEL[s.use]}</Badge>}
                  {(() => {
                    const rel = relOf(s);
                    if (!rel) return null;
                    const keeps = overrides[s.element]?.keep_unmatched ?? rel.keep_unmatched;
                    const options: [string, string][] = [
                      ...rel.uses.filter((u: string) => u !== s.use).map((u: string): [string, string] => [`use:${u}`, `Use as: ${USE_LABEL[u]}`]),
                      ...(s.use === "expand" || s.use === "enrich" ? [[`keep:${!keeps}`, keeps ? "Drop rows with no match" : "Keep rows with no match"] as [string, string]] : []),
                    ];
                    if (!options.length) return null;
                    return (
                      <select className="tiny-select" value="" title="Adjust how this answer uses the relationship, for this session only. Limited to what the relationship allows; nothing is saved."
                        onChange={(e) => {
                          const [k, v] = e.target.value.split(":");
                          override(s.element, k === "use" ? { use: v } : { keep_unmatched: v === "true" });
                        }}>
                        <option value="">For this session…</option>
                        {options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                      </select>
                    );
                  })()}
                  <button className="link small" onClick={() => setReport({ step: i })}>Report…</button>
                </li>
              ))}
            </ol>
            {res.notes.map((n: string, i: number) => <div key={i} className="muted small">ℹ {n}</div>)}
            {Object.keys(overrides).length > 0 && (
              <div className="override-bar small">
                <b>Session overrides</b> (this conversation only, not saved):
                {Object.entries(overrides).map(([el, o]) => (
                  <span key={el} className="chip static">
                    {refLabel(model, el)}: {[o.use && `as ${USE_LABEL[o.use]}`, o.keep_unmatched !== undefined && (o.keep_unmatched ? "keep unmatched" : "drop unmatched")].filter(Boolean).join(", ")}
                    <button className="link" onClick={() => override(el, null)}>✕</button>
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
            {Object.keys(res.compatible_dimensions || {}).length > 0 && <label>Group by <select aria-label="Approved grouping"
              value={res.dimension || ""} onChange={e => run(question,overrides,e.target.value || undefined)}>
              <option value="">All counted records</option>{Object.entries<string>(res.compatible_dimensions).map(([id,label]) => <option key={id} value={id}>{label}</option>)}</select></label>}
            <div className="small">Result grain: <b>{res.grain}</b></div>
            <Collapsible title="SQL (generated from the model)">
              <pre className="sql">{res.sql}</pre>
              <div className="mono tiny">params: {JSON.stringify(res.params)}</div>
            </Collapsible>
          </section>
          <section className="card">
            <div className="row between">
              <h3>Result: {res.row_count} row(s){res.truncated ? " (truncated)" : ""}</h3>
              <span className="row gap">
                {user.role !== "viewer" && res.planner !== "published_recipe" && <button className="btn small primary" onClick={save} title="Proposed in the change set; a business owner confirms the expected answer">Looks right — save as verified example</button>}
                <button className="btn small" onClick={() => setReport({ step: null })}>Something is wrong — report</button>
              </span>
            </div>
            <Grid columns={res.columns} rows={res.rows} />
          </section>
        </>
      )}
      {report && (
        <Dialog title={report.step === null ? "Report a problem with this answer" : `Report a problem with step ${report.step + 1}`} onClose={() => setReport(null)}>
          <form className="form" onSubmit={submitReport}>
            {report.step !== null && <div className="card small">{res.steps[report.step].text}</div>}
            <label>What is wrong?
              <select name="category">{CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
            </label>
            <label>What did you see?<textarea name="observed" rows={2} required placeholder={status.profile === "clinvar" ? "e.g. The same Variation ID appears several times." : "e.g. Licenses without accident and health coverage appear, with an empty product line."} /></label>
            <label>What did you expect?<textarea name="expected" rows={2} required placeholder={status.profile === "clinvar" ? "e.g. One row for each matching variant." : "e.g. Only licenses that actually cover accident and health."} /></label>
            <div className="muted small">The full trace (plan, SQL, model version, result) is attached automatically.</div>
            <button className="btn primary">Submit report</button>
          </form>
        </Dialog>
      )}
    </div>
  );
}
