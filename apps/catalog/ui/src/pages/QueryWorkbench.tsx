import { useEffect, useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { Badge, DomainNotice, Grid, SqlView, Tabs } from "../components";

import { findingKey, LICENSING_SAMPLES, newWorkbench, type Sample, type WorkbenchQuery } from "../workbench";

const GROUPS: [string, string][] = [
  ["dataset", "Datasets"],
  ["relationship", "Relationships"],
  ["calculated", "Calculated fields"],
  ["values", "Value mappings"],
  ["filter", "Filters and question inputs"],
  ["field", "Fields"],
  ["columns", "Default columns"],
  ["measure", "Measures"],
  ["survivor", "Survivor rules (one row kept per group)"],
  ["warning", "Warnings"],
  ["save", "Keep this query"],
];
const ORDER = GROUPS.map(([k]) => k);
const DIALECTS = ["sqlite", "tsql", "snowflake", "postgres", "databricks"];

export function QueryWorkbench() {
  const { status, route, go } = useApp();
  const samples: Sample[] = status.workbench_samples || LICENSING_SAMPLES;
  const compareCount = status.profile === "clinvar" ? 2 : 4;
  const mode = route.query.get("mode") === "compare" ? "Compare variants" : "Extract one query";
  return (
    <div className="page">
      <h2>Query workbench</h2>
      <DomainNotice action="extract proposals from your SQL" />
      <div className="muted small">
        Paste SQL your team already trusts. Extraction proposes relationships, value mappings, calculated fields and filters — with evidence from the data and
        conflicts against the published model. Nothing changes until you accept an option and the change set is reviewed.
      </div>
      <Tabs tabs={["Extract one query", "Compare variants"]} active={mode} onChange={m => go(m === "Compare variants" ? "query?mode=compare" : "query")} />
      {mode === "Extract one query" ? <ExtractView samples={samples} /> : <CompareView samples={samples.slice(0, compareCount)} />}
    </div>
  );
}

function ExtractView({ samples }: { samples: Sample[] }) {
  const { csId, setCsId, toast, refreshAll, domain, user, model, reloadModel, workbench, setWorkbench, setRightTab, setAssistantSeed } = useApp();
  const { query, inspecting } = workbench;
  const { sql, dialect, question } = query;
  const scope = JSON.stringify([csId, domain]);
  const revision = model.draft_revision;
  const inScope = workbench.scope === scope;
  const current = inScope && workbench.revision === revision && model.cs_id === csId;
  const result = inspecting && current ? workbench.result : null;
  const applied = inScope ? workbench.decisions : {};
  const [preview, setPreview] = useState<any>(null);
  const [hover, setHover] = useState<any>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const busy = applying || (inspecting && !current && !!domain);
  const readOnly = user.role === "viewer";

  // Another editor can change this draft without touching this tab's refresh counter.
  // Reusing the revision below avoids re-extracting an unchanged query on return.
  useEffect(() => {
    reloadModel().catch(e => toast(e.message, "err"));
  }, [reloadModel, toast]);

  useEffect(() => {
    if (!inspecting || current || !domain || model.cs_id !== csId || applying) return;
    let live = true;
    api.post("/api/extract", { ...query, cs_id: csId, domain }).then(data => {
      if (live) setWorkbench(w => ({ ...w, result: data, revision, scope, decisions: w.scope === scope ? w.decisions : {} }));
    }, e => {
      if (live) {
        setWorkbench(w => ({ ...w, inspecting: false, result: null }));
        toast(e.message, "err");
      }
    });
    return () => { live = false; };
  }, [inspecting, current, query, revision, scope, csId, domain, model.cs_id, applying, setWorkbench, toast]);

  const load = (q: WorkbenchQuery) => {
    setWorkbench(newWorkbench(q));
    setPreview(null);
    setHover(null);
    setPinned(null);
  };
  const extract = () => setWorkbench(w => ({ ...w, inspecting: true, revision: null }));
  const run = async () => {
    try {
      setPreview(await api.post("/api/extract/run", { sql, dialect }));
    } catch (e: any) {
      setPreview({ error: e.message });
    }
  };

  const findings = (result?.findings || []).slice().sort((a: any, b: any) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind));
  const allSpans = findings.flatMap((f: any) => f.spans);
  const decisions = findings.filter((f: any) => f.options.length > 0);
  const open = decisions.filter((f: any) => applied[findingKey(f)] === undefined);
  const safe = open.filter((f: any) => f.safe);
  const apply = async (choices: { finding: any; option: any }[]) => {
    if (busy) return;
    setApplying(true);
    let cs = csId;
    let added = 0;
    const done: Record<string, string> = {};
    try {
      for (const { finding, option } of choices) {
        const res = await api.post("/api/extract/apply", {
          cs_id: cs, option, evidence: [`Reference query: ${question || "(no question)"}`, ...finding.evidence.filter((e: any) => typeof e === "string")],
        });
        cs = res.change_set_id;
        done[findingKey(finding)] = option.label;
        added += res.proposals.length;
      }
      toast(`${added} proposal(s) added to ${cs}`);
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      // Keep successful decisions if a later option in a batch conflicts.
      if (cs !== csId) setCsId(cs, csId);
      setWorkbench(w => w.query !== query ? w : ({
        ...w, scope: JSON.stringify([cs, domain]), revision: null, decisions: { ...applied, ...done },
      }));
      try { await reloadModel(cs); } catch (e: any) { toast(e.message, "err"); }
      refreshAll();
      setApplying(false);
    }
  };
  const saved = Object.values<any>(model.elements.reference_query).filter(q => q.domain === domain);
  const matches = (q: WorkbenchQuery) => q.sql === sql && q.dialect === dialect && q.question === question;
  const savedQuery = saved.find(matches);
  const sampleIndex = samples.findIndex(matches);
  // Clicking highlighted SQL jumps to the first finding derived from that span.
  const jumpTo = ([s, e]: number[]) => {
    const f = findings.find((x: any) => x.spans.some(([a, b]: number[]) => a < e && b > s));
    if (!f) return;
    setPinned(findingKey(f));
    document.getElementById(`finding-${f.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <>
      <div className="row gap wrap">
        <select aria-label="Query picker" disabled={applying} value={savedQuery ? "saved:" + savedQuery.id : sampleIndex >= 0 ? "sample:" + sampleIndex : ""}
          onChange={e => {
            const [group, id] = e.target.value.split(":");
            load(group === "saved" ? model.elements.reference_query[id] : samples[Number(id)]);
          }}>
          <option value="" disabled>Current query</option>
          <optgroup label="Samples">{samples.map((s, i) => <option key={i} value={"sample:" + i}>{s.name}</option>)}</optgroup>
          {saved.length > 0 && <optgroup label="Saved queries">{saved.map(q => <option key={q.id} value={"saved:" + q.id}>{q.question || q.id}</option>)}</optgroup>}
        </select>
        <select aria-label="SQL dialect" disabled={applying} value={dialect} onChange={(e) => load({ ...query, dialect: e.target.value })}>
          {DIALECTS.map((d) => <option key={d}>{d}</option>)}
        </select>
        <input className="grow" value={question} disabled={applying} onChange={(e) => load({ ...query, question: e.target.value })} placeholder="Question this query answers (optional)" />
        <button className="btn" onClick={run} title="Preview the rows this query returns (read-only, at most 200 rows)">Run</button>
        <button className="btn primary" onClick={extract} disabled={busy || !domain || !sql.trim()}>{busy ? "Extracting…" : "Extract"}</button>
      </div>
      <div className="workbench">
        <div className="wb-left">
          {inspecting && domain ? (
            <>
              <SqlView sql={sql} spans={allSpans} activeSpans={hover?.spans} onMarkClick={jumpTo} />
              <div className="row between small">
                <button className="link" disabled={applying} onClick={() => { setWorkbench(w => ({ ...w, inspecting: false, revision: null })); setPinned(null); }}>Edit SQL</button>
                <span className="muted">Hover a proposal to see its SQL; click highlighted SQL to find its proposals.</span>
              </div>
            </>
          ) : (
            <textarea className="code" value={sql} aria-label="Workbench SQL" onChange={(e) => load({ ...query, sql: e.target.value })} spellCheck={false} />
          )}
          {preview && (
            <div className="preview">
              <div className="row between small">
                <b>{preview.error ? "Could not run" : `Result preview: ${preview.rows.length}${preview.truncated ? "+" : ""} row(s)`}</b>
                <button className="link" onClick={() => setPreview(null)}>✕</button>
              </div>
              {preview.error ? <div className="err-text small">{preview.error}</div> : <Grid columns={preview.columns} rows={preview.rows} max={50} />}
            </div>
          )}
        </div>
        <div className="wb-right">
          {result?.errors?.map((e: string, i: number) => <div key={i} className="err-text">{e}</div>)}
          {!result && <div className="muted pad" role="status">{busy ? "Refreshing findings…" : "Run Extract to see proposals."}</div>}
          {result && (
            <div className="row between small wrap">
              <span>
                <Badge kind={open.length ? "pending" : "ok"}>{open.length ? "Extracted" : "Reconciled"}</Badge>{" "}
                <b>{decisions.length} decision(s)</b>, {decisions.length - open.length} decided ·{" "}
                {findings.filter((f: any) => f.severity === "conflict").length} conflict(s) with the published model
              </span>
              {safe.length > 0 && !readOnly && (
                <button className="btn small" disabled={busy} onClick={() => apply(safe.map((finding: any) => ({ finding, option: finding.options[0] })))} title={"Accepts only findings with no conflict and no confirmation requirement:\n" + safe.map((f: any) => `• ${f.options[0].label}`).join("\n")}>
                  Accept all safe ({safe.length})
                </button>
              )}
            </div>
          )}
          {findings.map((f: any, i: number) => (
            <div key={findingKey(f)}>
              {(i === 0 || findings[i - 1].kind !== f.kind) && <h4 className="group-head">{GROUPS.find(([k]) => k === f.kind)?.[1] || f.kind}</h4>}
            <div id={`finding-${f.id}`} className={`finding ${f.severity} ${pinned === findingKey(f) ? "pinned" : ""}`} onMouseEnter={() => setHover(f)} onMouseLeave={() => setHover(null)}>
              <div className="row between">
                <b>{f.title}</b>
                {f.severity !== "info" && <Badge kind={f.severity === "conflict" ? "err" : "warn"}>{f.severity === "conflict" ? "conflicts with published" : f.options.length ? "needs a decision" : "check"}</Badge>}
              </div>
              {f.conflict && <div className="conflict">{f.conflict}</div>}
              {f.detail && <div className="small pre">{f.detail}</div>}
              {f.evidence.map((e: any, i: number) =>
                typeof e === "string" ? (
                  <div key={i} className="evidence small">📊 {e}</div>
                ) : e.crosstab ? (
                  <div key={i} className="evidence small">
                    Published “{e.crosstab.against}” vs this query:
                    <Grid columns={["published", "query", "rows"]} rows={e.crosstab.rows} />
                  </div>
                ) : null,
              )}
              <div className="row gap wrap">
                {!readOnly && <button className="link small" onClick={() => {
                  setRightTab("assistant");
                  setAssistantSeed(`Explain the finding “${f.title}” in my query. ${f.detail}`.trim());
                }}>Ask assistant</button>}
                {applied[findingKey(f)] !== undefined ? (
                  <>
                    <Badge kind={applied[findingKey(f)] ? "ok" : ""}>{applied[findingKey(f)] ? `✓ ${applied[findingKey(f)]}` : "not needed"}</Badge>
                    {!applied[findingKey(f)] && <button className="link tiny" disabled={busy} onClick={() => { const { [findingKey(f)]: _, ...rest } = applied; setWorkbench(w => ({ ...w, decisions: rest })); }}>undo</button>}
                  </>
                ) : (
                  <>
                    {!readOnly && f.options.map((o: any) => (
                      <button key={o.label} className="btn small" disabled={busy} onClick={() => apply([{ finding: f, option: o }])}>
                        {o.label}
                        {o.needs_confirmation_by && <span className="muted tiny"> · needs {o.needs_confirmation_by.replace("_", " ")}</span>}
                      </button>
                    ))}
                    {f.options.length > 0 && <button className="link tiny" disabled={busy} onClick={() => setWorkbench(w => ({ ...w, decisions: { ...applied, [findingKey(f)]: "" } }))}>Not needed</button>}
                  </>
                )}
              </div>
            </div>
            </div>
          ))}
        </div>
      </div>
    </>
  );
}

const keysText = (cell: any) =>
  !cell ? "—" : Object.keys(cell.keys).length === 0 ? "no rows"
    : Object.entries(cell.keys).map(([k, n]: any) => (n > 1 ? `${k} ×${n}` : k)).join(", ");

/** Several queries that claim to answer the same question, side by side with the published model (design 5.6). */
function CompareView({ samples }: { samples: Sample[] }) {
  const { csId, setCsId, toast, refreshAll, domain, go, user } = useApp();
  const [variants, setVariants] = useState(() => samples.map((s, i) => ({ name: `Variant ${i + 1}`, sql: s.sql, dialect: s.dialect })));
  const [question, setQuestion] = useState(samples[0].question);
  const [editing, setEditing] = useState<number | null>(null);
  const [out, setOut] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [intended, setIntended] = useState("published");
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [made, setMade] = useState<any>(null);

  const set = (i: number, patch: any) => setVariants(variants.map((v, n) => (n === i ? { ...v, ...patch } : v)));
  const compare = async () => {
    setBusy(true);
    setMade(null);
    try {
      const res = await api.post("/api/extract/compare", { queries: variants.map((v, i) => ({ ...v, question: i === 0 ? question : "" })), cs_id: csId, domain });
      setOut(res);
      setEditing(null);
      setPicked(Object.fromEntries(res.instances.filter((i: any) => i.differs && i.question).map((i: any) => [i.id, true])));
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  const chosen = (out?.instances || []).filter((i: any) => picked[i.id]);
  const column = out ? out.variants.findIndex((v: any) => v.name === intended) : -1;
  const createTests = async () => {
    try {
      const res = await api.post("/api/extract/compare/tests", {
        cs_id: csId, domain, question, intended, dataset: out.base?.dataset,
        instances: chosen.map((i: any) => ({ question: i.question, label: i.label, key_counts: i.cells[column]?.keys })),
      });
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      setMade(res);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };

  return (
    <>
      <div className="row gap wrap">
        <input className="grow" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="The business question all of these queries answer" />
        <button className="btn primary" onClick={compare} disabled={busy || variants.length < 2}>{busy ? "Comparing…" : "Compare"}</button>
      </div>
      <div className="variant-list">
        {variants.map((v, i) => (
          <div key={i} className="variant">
            <div className="row gap">
              <input value={v.name} onChange={(e) => set(i, { name: e.target.value })} />
              <select value={v.dialect} onChange={(e) => set(i, { dialect: e.target.value })}>
                {DIALECTS.map((d) => <option key={d}>{d}</option>)}
              </select>
              <button className="link small" onClick={() => setEditing(editing === i ? null : i)}>{editing === i ? "Hide SQL" : "Show / edit SQL"}</button>
              {out?.variants[i]?.error && <Badge kind="err" title={out.variants[i].error}>error</Badge>}
              <div className="spacer" />
              {variants.length > 2 && <button className="link small" onClick={() => { setVariants(variants.filter((_, n) => n !== i)); setOut(null); }}>Remove</button>}
            </div>
            {editing === i && <textarea className="code short" value={v.sql} onChange={(e) => set(i, { sql: e.target.value })} spellCheck={false} />}
          </div>
        ))}
        <button className="link small" onClick={() => { setVariants([...variants, { name: `Variant ${variants.length + 1}`, sql: "", dialect: samples[0].dialect }]); setEditing(variants.length); }}>+ Add a query</button>
      </div>
      {!out && <div className="muted pad">Compare the sample queries to see which records each returns and how often each record appears.</div>}
      {out && (
        <>
          {out.variants.filter((v: any) => v.error).map((v: any) => <div key={v.name} className="err-text small">{v.name}: {v.error}</div>)}
          <h3>What each query does</h3>
          <div className="grid-wrap tall">
            <table className="grid compare">
              <thead>
                <tr><th>Element</th>{out.variants.map((v: any) => <th key={v.name}>{v.name}</th>)}<th>Published model</th></tr>
              </thead>
              <tbody>
                {out.rows.map((r: any) => (
                  <tr key={r.element} className={r.differs ? "differs" : ""}>
                    <td><b>{r.element}</b>{r.differs && <div><Badge kind="warn">differs</Badge></div>}</td>
                    {r.cells.map((c: string, i: number) => {
                      const same = c !== "—" && r.cells.indexOf(c) < i;
                      return <td key={i} className="small" title={c}>{same ? <span className="muted">same as {out.variants[r.cells.indexOf(c)].name.replace(/^Variant /, "")}</span> : c}</td>;
                    })}
                    <td className="small published">{r.published}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {out.notes.map((n: string, i: number) => <div key={i} className="muted small">{n}</div>)}
          {out.instances.length > 0 && (
            <>
              <h3>Where the answers differ</h3>
              <div className="muted small">
                Each query was run for every input combination in the data, not only the literals in the SQL. Cells list the {out.base?.identity.join(" + ")} returned; ×n means the record repeats.
              </div>
              <div className="grid-wrap tall">
                <table className="grid compare">
                  <thead>
                    <tr><th /><th>Case</th>{out.variants.map((v: any) => <th key={v.name}>{v.name}</th>)}<th>Published model</th></tr>
                  </thead>
                  <tbody>
                    {out.instances.map((inst: any) => (
                      <tr key={inst.id} className={inst.differs ? "differs" : ""}>
                        <td>
                          <input type="checkbox" disabled={!inst.question} checked={!!picked[inst.id]} title={inst.question ? "Make this case a test" : "Add the business question to create tests"}
                            onChange={(e) => setPicked({ ...picked, [inst.id]: e.target.checked })} />
                        </td>
                        <td className="small">
                          {inst.label} {inst.original && <Badge>as written</Badge>}
                          {inst.question && <div className="muted tiny">“{inst.question}”</div>}
                        </td>
                        {inst.cells.map((c: any, i: number) => <td key={i} className={`small mono ${intended === out.variants[i].name ? "intended" : ""}`}>{keysText(c)}</td>)}
                        <td className={`small mono published ${intended === "published" ? "intended" : ""}`}>{inst.published ? keysText(inst.published) : <span className="muted">not asked</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="card">
                <b>Which semantics are intended?</b>
                <div className="row gap wrap">
                  {[...out.variants.filter((v: any) => !v.error).map((v: any) => v.name), "published"].map((n: string) => (
                    <label key={n} className="check">
                      <input type="radio" name="intended" checked={intended === n} onChange={() => setIntended(n)} /> {n === "published" ? "Published model (as it answers now)" : n}
                    </label>
                  ))}
                </div>
                <div className="muted small">
                  The checked cases become verified examples expecting the intended answer, so the other semantics cannot silently come back. If the published model
                  does not give that answer today, the new test fails in the change set until the model is corrected — that is the point.
                </div>
                <div className="row gap">
                  <button className="btn primary" disabled={!chosen.length || user.role === "viewer"} onClick={createTests}>Create counterexample tests ({chosen.length})</button>
                  {made && (
                    <span className="small">
                      {made.proposals.length} test(s) proposed{made.skipped.length > 0 && `, ${made.skipped.length} skipped (question not understood)`} —{" "}
                      <a onClick={() => go(`changesets/${made.change_set_id}`)}>review {made.change_set_id}</a>
                    </span>
                  )}
                </div>
              </div>
            </>
          )}
        </>
      )}
    </>
  );
}
