import { Activity, Check } from "../ui/icons";
import { Alert, Badge, Button, Card, DataTable, EmptyState, Link, LoadState, Page, PageHeader, Toolbar } from "../ui";
import { useEffect, useState } from "react";
import { api, qs } from "../api";
import { useApp } from "../state";
import { DomainNotice, ResultTable, SqlView } from "../components";

import { findingKey, LICENSING_SAMPLES, type Sample } from "../workbench";
import { objectPath } from "./shared";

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
const BATCH = 200; // options one request stages at most, as the server limits them

export function SqlTools({compare = false}: {compare?: boolean}) {
  const { status, route } = useApp();
  const samples: Sample[] = status.workbench_samples || LICENSING_SAMPLES;
  return <Page className="studio">
    <PageHeader title={compare ? "Compare variants" : "SQL evidence"}
      back={<Link path={route.query.get("from") || "studio/import"}>Return to query editor</Link>} />
    <DomainNotice action="stage findings from your SQL" />
    {compare ? <CompareView samples={samples.slice(0, status.profile === "clinvar" ? 2 : 4)} /> : <Evidence />}
  </Page>;
}

function Evidence() {
  const { csId, setCsId, toast, refreshAll, domain, user, model, reloadModel, workbench, setWorkbench, openAssistant, route } = useApp();
  const { query, inspecting } = workbench;
  const { sql, question } = query;
  const scope = JSON.stringify([csId, domain]);
  const revision = model.draft_revision;
  const inScope = workbench.scope === scope;
  const current = inScope && workbench.revision === revision && model.cs_id === csId;
  const result = inspecting && current ? workbench.result : null;
  const applied = inScope ? workbench.decisions : {};

  const [hover, setHover] = useState<any>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const busy = applying || (inspecting && !current && !!domain);
  const readOnly = user.role === "viewer";
  useEffect(() => {
    if (query.sql.trim() && domain) setWorkbench(w => w.inspecting ? w : {...w, inspecting: true});
  }, [query, domain, setWorkbench]);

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

  const findings = (result?.findings || []).slice().sort((a: any, b: any) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind));
  const focus = route.query.get("focus");
  const focusRef = route.query.get("object");
  useEffect(() => {
    const finding = result?.findings.find(f => findingKey(f) === focus) ||
      result?.findings.find(f=>focusRef && f.targets.some(t=>t.ref===focusRef));
    if (finding) {setPinned(findingKey(finding)); document.getElementById("finding-"+finding.id)?.focus();}
  }, [result, focus, focusRef]);
  const origin = (f, ref) => "studio/evidence"+qs({focus:findingKey(f),object:ref,from:route.query.get("from")});
  const allSpans = findings.flatMap((f: any) => f.spans);
  const decisions = findings.filter((f: any) => f.options.length > 0);
  const open = decisions.filter((f: any) => applied[findingKey(f)] === undefined);
  const safe = open.filter((f: any) => f.safe).slice(0, BATCH);
  const apply = async (choices: { finding: any; option: any }[]) => {
    if (busy || !result) return;
    setApplying(true);
    let cs = csId;
    const done: Record<string, string> = {};
    try {
      // One request and one transaction: every choice is staged onto the draft these findings were read from,
      // or none is. The server refuses when that draft has changed, and the findings below are then read again.
      const res = await api.post("/api/extract/apply", {
        cs_id: cs, draft_revision: result.draft_revision,
        choices: choices.map(({ finding, option }) => ({
          option, evidence: [`Reference query: ${question || "(no question)"}`, ...finding.evidence.filter((e: any) => typeof e === "string")],
        })),
      });
      cs = res.change_set_id;
      for (const { finding, option } of choices) done[findingKey(finding)] = option.label;
      toast(`${res.proposals.length} proposal(s) added to ${cs}`);
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      if (cs !== csId) setCsId(cs, csId);
      setWorkbench(w => w.query !== query ? w : ({
        ...w, scope: JSON.stringify([cs, domain]), revision: null, decisions: { ...applied, ...done },
      }));
      try { await reloadModel(cs); } catch (e: any) { toast(e.message, "err"); }
      refreshAll();
      setApplying(false);
    }
  };
  // Clicking highlighted SQL jumps to the first finding derived from that span.
  const jumpTo = ([s, e]: number[]) => {
    const f = findings.find((x: any) => x.spans.some(([a, b]: number[]) => a < e && b > s));
    if (!f) return;
    setPinned(findingKey(f));
    document.getElementById(`finding-${f.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <>
      <div className="workbench">
        <div className="wb-left">
          <SqlView sql={sql} spans={allSpans} activeSpans={hover?.spans} onMarkClick={jumpTo} />
        </div>
        <div className="wb-right">
          {result?.errors?.map((e: string, i: number) => <Alert key={i} tone="danger">{e}</Alert>)}
          {!result && (busy ? <LoadState label="Refreshing findings…" /> : <EmptyState>Open the query editor to inspect SQL evidence.</EmptyState>)}
          {result && (
            <div className="row between small wrap">
              <span>
                <Badge kind={open.length ? "pending" : "ok"}>{open.length ? "Extracted" : "Reconciled"}</Badge>{" "}
                <b>{decisions.length} decision(s)</b>, {decisions.length - open.length} decided ·{" "}
                {findings.filter((f: any) => f.severity === "conflict").length} conflict(s) with the published model
              </span>
              {safe.length > 0 && !readOnly && (
                <Button size="small" disabled={busy} onClick={() => apply(safe.map((finding: any) => ({ finding, option: finding.options[0] })))} title={"Accepts only findings with no conflict and no confirmation requirement:\n" + safe.map((f: any) => `• ${f.options[0].label}`).join("\n")}>
                  Accept all safe ({safe.length})
                </Button>
              )}
            </div>
          )}
          {findings.map((f: any, i: number) => (
            <div key={findingKey(f)}>
              {(i === 0 || findings[i - 1].kind !== f.kind) && <h4 className="group-head">{GROUPS.find(([k]) => k === f.kind)?.[1] || f.kind}</h4>}
            <div tabIndex={-1} id={`finding-${f.id}`} className={`finding ${f.severity} ${pinned === findingKey(f) ? "pinned" : ""}`} onMouseEnter={() => setHover(f)} onMouseLeave={() => setHover(null)}>
              <div className="row between">
                <b>{f.title}</b>
                {f.severity !== "info" && <Badge kind={f.severity === "conflict" ? "err" : "warn"}>{f.severity === "conflict" ? "conflicts with published" : f.options.length ? "needs a decision" : "check"}</Badge>}
              </div>
              {f.conflict && <div className="conflict">{f.conflict}</div>}
              {f.detail && <div className="small pre">{f.detail}</div>}
              {f.evidence.map((e: any, i: number) =>
                typeof e === "string" ? (
                  <div key={i} className="evidence small"><Activity className="inline-icon" aria-hidden="true" /> {e}</div>
                ) : e.crosstab ? (
                  <div key={i} className="evidence small">
                    Published “{e.crosstab.against}” vs this query:
                    <ResultTable columns={["published", "query", "rows"]} rows={e.crosstab.rows} />
                  </div>
                ) : null,
              )}
              <div className="row gap wrap">
                {f.targets.map(t => <Link key={t.ref} origin={origin(f,t.ref)} path={objectPath(t.ref,origin(f,t.ref),csId)}>Open {t.label}</Link>)}
                {!readOnly && <Button variant="text" size="small" onClick={openAssistant}>Ask assistant</Button>}
                {applied[findingKey(f)] !== undefined ? (
                  <>
                    <Badge kind={applied[findingKey(f)] ? "ok" : ""}>{applied[findingKey(f)] ? <><Check aria-hidden="true" />{applied[findingKey(f)]}</> : "not needed"}</Badge>
                    {!applied[findingKey(f)] && <Button variant="text" size="small" disabled={busy} onClick={() => { const { [findingKey(f)]: _, ...rest } = applied; setWorkbench(w => ({ ...w, decisions: rest })); }}>undo</Button>}
                  </>
                ) : (
                  <>
                    {!readOnly && f.options.map((o: any, index: number) => (
                      <div className="evidence-option" key={o.label}><Button size="small" disabled={busy} onClick={() => apply([{ finding: f, option: o }])}>
                        {o.label}
                        {o.needs_confirmation_by && <span className="muted tiny"> · needs {o.needs_confirmation_by.replace("_", " ")}</span>}
                      </Button>{o.targets.map(t=><Link key={t.ref} origin={origin(f,t.ref)}
                        path={objectPath(t.ref,origin(f,t.ref),csId)+"&evidence="+encodeURIComponent(f.id)+"&option="+index+"&revision="+(result?.draft_revision || revision)}>
                        Review proposed {t.label}</Link>)}</div>
                    ))}
                    {f.options.length > 0 && <Button variant="text" size="small" disabled={busy} onClick={() => setWorkbench(w => ({ ...w, decisions: { ...applied, [findingKey(f)]: "" } }))}>Not needed</Button>}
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
  const { csId, setCsId, toast, refreshAll, domain, user } = useApp();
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
      <Toolbar>
        <input aria-label="Business question" className="grow" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="The business question all of these queries answer" />
        <Button variant="primary" onClick={compare} disabled={busy || variants.length < 2}>{busy ? "Comparing…" : "Compare"}</Button>
      </Toolbar>
      <div className="variant-list">
        {variants.map((v, i) => (
          <div key={i} className="variant">
            <div className="row gap">
              <input value={v.name} onChange={(e) => set(i, { name: e.target.value })} />
              <select value={v.dialect} onChange={(e) => set(i, { dialect: e.target.value })}>
                {DIALECTS.map((d) => <option key={d}>{d}</option>)}
              </select>
              <Button variant="text" size="small" onClick={() => setEditing(editing === i ? null : i)}>{editing === i ? "Hide SQL" : "Show / edit SQL"}</Button>
              {out?.variants[i]?.error && <Badge kind="err" title={out.variants[i].error}>error</Badge>}
              <div className="spacer" />
              {variants.length > 2 && <Button variant="text" size="small" onClick={() => { setVariants(variants.filter((_, n) => n !== i)); setOut(null); }}>Remove</Button>}
            </div>
            {editing === i && <textarea className="code short" value={v.sql} onChange={(e) => set(i, { sql: e.target.value })} spellCheck={false} />}
          </div>
        ))}
        <Button variant="text" size="small" onClick={() => { setVariants([...variants, { name: `Variant ${variants.length + 1}`, sql: "", dialect: samples[0]?.dialect || "tsql" }]); setEditing(variants.length); }}>+ Add a query</Button>
      </div>
      {!out && <EmptyState>Compare the sample queries to see which records each returns and how often each record appears.</EmptyState>}
      {out && (
        <>
          {out.variants.filter((v: any) => v.error).map((v: any) => <div key={v.name} className="err-text small">{v.name}: {v.error}</div>)}
          <h3>What each query does</h3>
          <DataTable dense tall className="compare">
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
            </DataTable>
          {out.notes.map((n: string, i: number) => <div key={i} className="muted small">{n}</div>)}
          {out.instances.length > 0 && (
            <>
              <h3>Where the answers differ</h3>
              <div className="muted small">
                Each query was run for every input combination in the data, not only the literals in the SQL. Cells list the {out.base?.identity.join(" + ")} returned; ×n means the record repeats.
              </div>
              <DataTable dense tall className="compare">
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
                </DataTable>
              <Card as="div">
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
                  <Button variant="primary" disabled={!chosen.length || user.role === "viewer"} onClick={createTests}>Create counterexample tests ({chosen.length})</Button>
                  {made && (
                    <span className="small">
                      {made.proposals.length} test(s) proposed{made.skipped.length > 0 && `, ${made.skipped.length} skipped (question not understood)`} —{" "}
                      <Link path={`changesets/${made.change_set_id}`}>review {made.change_set_id}</Link>
                    </span>
                  )}
                </div>
              </Card>
            </>
          )}
        </>
      )}
    </>
  );
}
