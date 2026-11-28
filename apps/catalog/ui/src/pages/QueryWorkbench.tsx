import { useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { Badge, DomainNotice, Grid, SqlView, Tabs } from "../components";

type Sample = { name: string; dialect: string; question: string; sql: string };
const SAMPLES: Sample[] = [
  {
    name: "Licensing variant 1 (T-SQL, LEFT JOIN, CASE EXISTS in WHERE)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, loa.PROMPT_BUS_CODE, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
LEFT JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM dbo.PRODUCER_KEY d
        WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001')
      THEN 'Agent' ELSE 'Agency' END
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 2 (CASE EXISTS moved into ON)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, loa.PROMPT_BUS_CODE, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
LEFT JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE WHEN EXISTS (SELECT 1 FROM dbo.PRODUCER_KEY d
        WHERE d.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND d.PRODUCER_IND_ID = '1001')
      THEN 'Agent' ELSE 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 3 (inner join to key table, per-key-row CASE)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, d.PRODUCER_IND_ID, m.ProductLine
FROM dbo.PRODUCER_LICENSES l
JOIN dbo.PRODUCER_KEY d ON d.PRODUCER_USERID_C = l.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE d.PRODUCER_IND_ID WHEN '1001' THEN 'Agent' WHEN '1002' THEN 'Agency' END
WHERE l.PRODUCER_USERID_C = 'A9906586'
  AND l.LIC_JURIS_ID_C = 'OH'
  AND m.ProductLine IN ('AH')`,
  },
  {
    name: "Licensing variant 4 (pre-filtered derived table)",
    dialect: "tsql",
    question: "Get licenses for producer A9906586 in Ohio with accident and health",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, m.ProductLine
FROM (SELECT * FROM dbo.PRODUCER_LICENSES
      WHERE PRODUCER_USERID_C = 'A9906586' AND LIC_JURIS_ID_C = 'OH') l
JOIN dbo.PRODUCER_KEY d ON d.PRODUCER_USERID_C = l.PRODUCER_USERID_C
JOIN dbo.PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN dbo.RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE AND m.[State] = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE d.PRODUCER_IND_ID WHEN '1001' THEN 'Agent' WHEN '1002' THEN 'Agency' END
WHERE m.ProductLine IN ('AH')`,
  },
  {
    name: "Holder type as written by another team",
    dialect: "sqlite",
    question: "Holder type per license",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C,
  CASE WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY k
                    WHERE k.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND k.PRODUCER_IND_ID = '1001') THEN 'Agent'
       ELSE 'Agency' END AS holder_type
FROM PRODUCER_LICENSES l`,
  },
  {
    name: "Status names via CASE (value mapping)",
    dialect: "sqlite",
    question: "Active and suspended licenses",
    sql: `SELECT l.AGENT_AGENCY_LIC_ID_C, l.LIC_JURIS_ID_C,
  CASE l.LIC_STATUS WHEN 'A' THEN 'Active' WHEN 'S' THEN 'Suspended' WHEN 'T' THEN 'Terminated' END AS status_name
FROM PRODUCER_LICENSES l
WHERE l.LIC_STATUS IN ('A', 'S')`,
  },
  {
    name: "Two-column join (table1/table2 pattern)",
    dialect: "sqlite",
    question: "Active appointments with a license in the same state",
    sql: `SELECT a.APPOINTMENT_ID, a.STATE, a.STATUS, l.AGENT_AGENCY_LIC_ID_C, l.LIC_STATUS
FROM PRODUCER_APPOINTMENTS a
JOIN PRODUCER_LICENSES l
  ON a.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND a.STATE = l.LIC_JURIS_ID_C
WHERE a.STATUS = 'A'`,
  },
  {
    name: "Producers with their active licenses (LEFT JOIN, technical condition)",
    dialect: "sqlite",
    question: "Producers and their active licenses",
    sql: `SELECT p.PRODUCER_USERID_C, p.PRODUCER_NAME, l.AGENT_AGENCY_LIC_ID_C
FROM PRODUCERS p
LEFT JOIN PRODUCER_LICENSES l
  ON l.PRODUCER_USERID_C = p.PRODUCER_USERID_C AND l.LIC_STATUS = 'A'`,
  },
  {
    name: "COUNT(DISTINCT) over a fan-out join",
    dialect: "sqlite",
    question: "Licenses with LOAs by state",
    sql: `SELECT l.LIC_JURIS_ID_C, COUNT(DISTINCT l.AGENT_AGENCY_LIC_ID_C) AS licenses
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
GROUP BY l.LIC_JURIS_ID_C`,
  },
  {
    name: "Latest license per producer and state (CTE + ROW_NUMBER)",
    dialect: "sqlite",
    question: "Latest license per producer and state",
    sql: `WITH ranked AS (
  SELECT l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C, l.AGENT_AGENCY_LIC_ID_C, l.LIC_STATUS,
         ROW_NUMBER() OVER (PARTITION BY l.PRODUCER_USERID_C, l.LIC_JURIS_ID_C
                            ORDER BY l.AGENT_AGENCY_LIC_ID_C DESC) AS rn
  FROM PRODUCER_LICENSES l)
SELECT r.PRODUCER_USERID_C, r.LIC_JURIS_ID_C, r.AGENT_AGENCY_LIC_ID_C, r.LIC_STATUS
FROM ranked r
WHERE r.rn = 1`,
  },
  {
    name: "Appointments and licenses stacked (UNION ALL)",
    dialect: "sqlite",
    question: "All producer records by state",
    sql: `SELECT PRODUCER_USERID_C, STATE AS state_code, 'appointment' AS record_type FROM PRODUCER_APPOINTMENTS
UNION ALL
SELECT PRODUCER_USERID_C, LIC_JURIS_ID_C, 'license' FROM PRODUCER_LICENSES`,
  },
];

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
  const { status } = useApp();
  const samples: Sample[] = status.workbench_samples || SAMPLES;
  const compareCount = status.profile === "clinvar" ? 2 : 4;
  const [mode, setMode] = useState("Extract one query");
  return (
    <div className="page">
      <h2>Query workbench</h2>
      <DomainNotice action="extract proposals from your SQL" />
      <div className="muted small">
        Paste SQL your team already trusts. Extraction proposes relationships, value mappings, calculated fields and filters — with evidence from the data and
        conflicts against the published model. Nothing changes until you accept an option and the change set is reviewed.
      </div>
      <Tabs tabs={["Extract one query", "Compare variants"]} active={mode} onChange={setMode} />
      {mode === "Extract one query" ? <ExtractView samples={samples} /> : <CompareView samples={samples.slice(0, compareCount)} />}
    </div>
  );
}

function ExtractView({ samples }: { samples: Sample[] }) {
  const { csId, setCsId, toast, refreshAll, domain, user } = useApp();
  const [sql, setSql] = useState(samples[0].sql);
  const [dialect, setDialect] = useState(samples[0].dialect);
  const [question, setQuestion] = useState(samples[0].question);
  const [result, setResult] = useState<any>(null);
  const [preview, setPreview] = useState<any>(null);
  const [hover, setHover] = useState<any>(null);
  const [pinned, setPinned] = useState<any>(null);
  // finding id → what was decided: the accepted option's label, or "" when dismissed as not needed
  const [applied, setApplied] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const readOnly = user.role === "viewer";

  const load = (i: number) => {
    const s = samples[i];
    setSql(s.sql);
    setDialect(s.dialect);
    setQuestion(s.question);
    setResult(null);
    setPreview(null);
    setApplied({});
  };
  const extract = async () => {
    setBusy(true);
    try {
      setResult(await api.post("/api/extract", { sql, dialect, question, cs_id: csId, domain }));
      setApplied({});
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  // Preview only, with bounded read access to the active source.
  const run = async () => {
    try {
      setPreview(await api.post("/api/extract/run", { sql, dialect }));
    } catch (e: any) {
      setPreview({ error: e.message });
    }
  };
  const post = (f: any, opt: any, cs: string | null) =>
    api.post("/api/extract/apply", {
      cs_id: cs,
      option: opt,
      evidence: [`Reference query: ${question || "(no question)"}`, ...f.evidence.filter((e: any) => typeof e === "string")],
    });
  const apply = async (f: any, opt: any) => {
    try {
      const res = await post(f, opt, csId);
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      setApplied({ ...applied, [f.id]: opt.label });
      toast(`${res.proposals.length} proposal(s) added to ${res.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.status === 409 ? "Conflicts with the current draft (already applied?)" : e.message, "err");
    }
  };

  const findings = (result?.findings || []).slice().sort((a: any, b: any) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind));
  const allSpans = findings.flatMap((f: any) => f.spans);
  const decisions = findings.filter((f: any) => f.options.length > 0);
  const open = decisions.filter((f: any) => applied[f.id] === undefined);
  const safe = open.filter((f: any) => f.safe);
  // "Safe" = no conflict with the published model and nobody has to confirm it (design 5.5).
  const acceptSafe = async () => {
    let cs = csId;
    const done: Record<string, string> = {};
    let added = 0;
    try {
      for (const f of safe) {
        const res = await post(f, f.options[0], cs);
        cs = res.change_set_id;
        done[f.id] = f.options[0].label;
        added += res.proposals.length;
      }
      toast(`${added} proposal(s) from ${safe.length} safe finding(s) added to ${cs}`);
    } catch (e: any) {
      toast(e.message, "err");
    }
    setApplied({ ...applied, ...done });
    if (cs && cs !== csId) setCsId(cs);
    refreshAll();
  };
  // Clicking highlighted SQL jumps to the first finding derived from that span.
  const jumpTo = ([s, e]: number[]) => {
    const f = findings.find((x: any) => x.spans.some(([a, b]: number[]) => a < e && b > s));
    if (!f) return;
    setPinned(f);
    document.getElementById(`finding-${f.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <>
      <div className="row gap wrap">
        <select onChange={(e) => load(Number(e.target.value))} defaultValue="0">
          {samples.map((s, i) => <option key={i} value={i}>{s.name}</option>)}
        </select>
        <select value={dialect} onChange={(e) => setDialect(e.target.value)}>
          {DIALECTS.map((d) => <option key={d}>{d}</option>)}
        </select>
        <input className="grow" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Question this query answers (optional)" />
        <button className="btn" onClick={run} title="Preview the rows this query returns (read-only, at most 200 rows)">Run</button>
        <button className="btn primary" onClick={extract} disabled={busy || !domain || !sql.trim()}>{busy ? "Extracting…" : "Extract"}</button>
      </div>
      <div className="workbench">
        <div className="wb-left">
          {result ? (
            <>
              <SqlView sql={sql} spans={allSpans} activeSpans={hover?.spans} onMarkClick={jumpTo} />
              <div className="row between small">
                <button className="link" onClick={() => { setResult(null); setPinned(null); }}>Edit SQL</button>
                <span className="muted">Hover a proposal to see its SQL; click highlighted SQL to find its proposals.</span>
              </div>
            </>
          ) : (
            <textarea className="code" value={sql} onChange={(e) => setSql(e.target.value)} spellCheck={false} />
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
          {!result && <div className="muted pad">Run Extract to see proposals.</div>}
          {result && (
            <div className="row between small wrap">
              <span>
                <Badge kind={open.length ? "pending" : "ok"}>{open.length ? "Extracted" : "Reconciled"}</Badge>{" "}
                <b>{decisions.length} decision(s)</b>, {decisions.length - open.length} decided ·{" "}
                {findings.filter((f: any) => f.severity === "conflict").length} conflict(s) with the published model
              </span>
              {safe.length > 0 && !readOnly && (
                <button className="btn small" onClick={acceptSafe} title={"Accepts only findings with no conflict and no confirmation requirement:\n" + safe.map((f: any) => `• ${f.options[0].label}`).join("\n")}>
                  Accept all safe ({safe.length})
                </button>
              )}
            </div>
          )}
          {findings.map((f: any, i: number) => (
            <div key={f.id}>
              {(i === 0 || findings[i - 1].kind !== f.kind) && <h4 className="group-head">{GROUPS.find(([k]) => k === f.kind)?.[1] || f.kind}</h4>}
            <div id={`finding-${f.id}`} className={`finding ${f.severity} ${pinned?.id === f.id ? "pinned" : ""}`} onMouseEnter={() => setHover(f)} onMouseLeave={() => setHover(null)}>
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
                {applied[f.id] !== undefined ? (
                  <>
                    <Badge kind={applied[f.id] ? "ok" : ""}>{applied[f.id] ? `✓ ${applied[f.id]}` : "not needed"}</Badge>
                    {!applied[f.id] && <button className="link tiny" onClick={() => { const { [f.id]: _, ...rest } = applied; setApplied(rest); }}>undo</button>}
                  </>
                ) : (
                  <>
                    {!readOnly && f.options.map((o: any) => (
                      <button key={o.label} className="btn small" onClick={() => apply(f, o)}>
                        {o.label}
                        {o.needs_confirmation_by && <span className="muted tiny"> · needs {o.needs_confirmation_by.replace("_", " ")}</span>}
                      </button>
                    ))}
                    {f.options.length > 0 && <button className="link tiny" onClick={() => setApplied({ ...applied, [f.id]: "" })}>Not needed</button>}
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
