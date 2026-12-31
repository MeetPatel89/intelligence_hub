/** Properties | YAML | JSON for any semantic object.
 *
 * The YAML and JSON views show exactly the text `catalog export` writes. Edits are checked against the server as
 * you type (parse errors, then model issues with their line), and saving turns the text into proposals in the
 * active change set, the same path as an uploaded file. */
import { useEffect, useState, type ReactNode } from "react";
import { ApiError, api, qs } from "./api";
import { useApp, useWhole } from "./state";
import { Alert, Badge, Button, Card, DataTable, Link, SaveBar, Tabs } from "./ui";
import { CodeEditor, type Problem } from "./ui/CodeEditor";
import { MappingUse, VocabEditor } from "./VocabEditor";
import { expressionText, fieldCount, synonymsOf, valueCount } from "./model";
import { pretty, useAnalyzeQuery } from "./studio/shared";
import { DefinitionForm } from "./studio/DefinitionForm";
import { RelationshipForm } from "./RelationshipDialog";
import { DeleteButton } from "./DeleteObject";
import { InvestigateLink } from "./pages/investigations/shared";

export const KIND_TITLES: Record<string, string> = {
  domain: "Domain", concept: "Concept", dataset: "Dataset", relationship: "Relationship",
  metric: "Metric", value_mapping: "Value mapping", verified_query: "Verified query", test: "Test",
};

/** Datasets and domains are deleted from their own pages, relationships from their form. */
const DELETABLE = ["metric", "value_mapping", "verified_query", "concept"];

type Check = { ok: boolean; errors: any[]; changes: { kind: string; id: string; action: string; count: number }[]; issues: any[] };

export function ObjectCode({ kind, id, format, fixLink }: {
  kind: string; id: string; format: "yaml" | "json"; fixLink?: (path: string) => ReactNode;
}) {
  const { csId, setCsId, toast, refreshAll, model } = useApp();
  const [text, setText] = useState(""), [orig, setOrig] = useState<string | null>(null);
  const [check, setCheck] = useState<Check | null>(null), [saveErrors, setSaveErrors] = useState<any[]>([]);
  const [notice, setNotice] = useState<any>(null), [busy, setBusy] = useState(false);
  const body = model.elements[kind]?.[id];
  const filename = `${id}.${format}`;

  useEffect(() => {
    let active = true;
    setOrig(null); setCheck(null); setSaveErrors([]);
    api.get(`/api/yaml/${kind}/${encodeURIComponent(id)}${qs({ cs: csId, format })}`)
      .then(r => { if (active) { setText(r.text); setOrig(r.text); } })
      .catch(e => active && toast(e.message, "err"));
    return () => { active = false; };
  }, [kind, id, csId, format, JSON.stringify(body)]);

  // Check the edited text a moment after typing stops.
  useEffect(() => {
    if (orig === null || text === orig) { setCheck(null); return; }
    let active = true;
    const timer = setTimeout(() => {
      api.post("/api/yaml/validate", { cs_id: csId, text, filename })
        .then(r => active && setCheck(r)).catch(() => undefined);
    }, 400);
    return () => { active = false; clearTimeout(timer); };
  }, [text, orig, csId, filename]);

  const problems: Problem[] = [
    ...(check?.errors || []).map(e => ({ line: e.line, message: e.message })),
    ...(check?.issues || []).map(i => ({ line: i.line, message: i.message, severity: i.level === "error" ? "error" as const : "warning" as const })),
    ...saveErrors.map(e => ({ line: e.line, message: e.message })),
  ];
  const save = async () => {
    setSaveErrors([]); setBusy(true);
    try {
      const res = await api.put("/api/yaml", { cs_id: csId, text, filename });
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      toast(`${res.proposals.length} proposal(s) added to ${res.change_set_id}`);
      setNotice(res.conflicts.length || res.renames.length ? res : null);
      refreshAll();
    } catch (e: any) {
      if (e instanceof ApiError && e.body?.errors) setSaveErrors(e.body.errors);
      else toast(e.message, "err");
    } finally { setBusy(false); }
  };
  if (orig === null) return <p className="muted">Loading…</p>;
  const errors = [...(check?.errors || []), ...saveErrors];
  return <div className="stack object-code">
    <CodeEditor label={`${KIND_TITLES[kind] || kind} ${id} (${format.toUpperCase()})`} language={format} value={text}
      onChange={setText} problems={problems} minLines={14} />
    <div className="small" aria-live="polite">
      {text === orig ? <span className="muted">The exported text of this object. Edit it and save to propose the change.</span>
        : !check ? <span className="muted">Checking…</span>
        : errors.length ? <span className="err-text">{errors.length} problem(s) to fix before saving.</span>
        : <span>{check.changes.length ? check.changes.map(c => `${pretty(c.action)} ${KIND_TITLES[c.kind] || c.kind} ${c.id}${c.count ? ` (${c.count} change${c.count === 1 ? "" : "s"})` : ""}`).join(" · ") : "No change"}
            {check.issues.length > 0 && <> · <Badge kind="warn">{check.issues.length} model issue(s)</Badge></>}</span>}
    </div>
    {[...errors, ...(check?.issues || [])].length > 0 && <ul className="issues">
      {[...errors, ...(check?.issues || [])].map((e, i) => <li key={i} className={e.level === "warning" ? "warning" : "error"}>
        {e.line ? `line ${e.line}: ` : ""}{e.message}{fixLink && e.path && fixLink(e.path)}</li>)}
    </ul>}
    {notice && <Card as="div" className="small">
      {notice.conflicts.length > 0 && <div><Badge kind="err">{notice.conflicts.length} conflict(s)</Badge> Someone changed the same attribute since this text was loaded. Choose between the two versions in the review.</div>}
      {notice.renames.map((r: any) => <div key={r.ref}><Badge kind="warn">probable rename</Badge> {r.kind} <span className="mono">{r.from}</span> → <span className="mono">{r.to}</span>: in a file this is a delete plus an add. Confirm the rename in the review to update {r.dangling.length} reference(s).</div>)}
      <Link path={`changesets/${notice.change_set_id}`}>Open review of {notice.change_set_id}</Link>
    </Card>}
    <SaveBar message={<Link href={`/api/export.zip${qs({ cs: csId })}`}>Download the whole catalog</Link>}>
      <Button disabled={text === orig || busy} onClick={() => setText(orig)}>Revert</Button>
      <Button variant="primary" disabled={text === orig || busy || errors.length > 0} onClick={save}>Save as proposals</Button>
    </SaveBar>
  </div>;
}

function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="facts">{rows.filter(([, v]) => v !== undefined && v !== null && v !== "").map(([k, v]) =>
    <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>;
}

/** A readable summary of an object: for people who can read but not change it, and beside work about it. */
export function ObjectFacts({ kind, id }: { kind: string; id: string }) {
  const { model } = useApp();
  const whole = useWhole(kind, kind === "dataset" ? null : id);  // nothing here shows a dataset's fields
  const b = whole ?? model.elements[kind]?.[id];
  const label = (name: string) => model.elements.dataset?.[name]?.label || name;
  if (kind === "dataset") return <Facts rows={[["One row", b.row_meaning], ["Source", <span className="mono">{b.source}</span>],
    ["Primary key", (b.primary_key || []).join(", ")], ["Fields", String(fieldCount(model, b))], ["Description", b.description]]} />;
  const common: [string, ReactNode][] = [["Description", b.description], ["Synonyms", synonymsOf(b).join(", ")],
    ["AI context", b.ai_context?.instructions]];
  if (kind === "relationship") return <RelationshipFacts b={b} />;
  if (kind === "metric") return <Facts rows={[["Expression", <span className="mono">{expressionText(b.expression)}</span>],
    ["Measured over", b.dataset ? <Link path={`datasets/${b.dataset}`}>{label(b.dataset)}</Link> : "named in the expression"],
    ["Data type", b.datatype], ...common]} />;
  if (kind === "verified_query") return <div className="stack">
    <Facts rows={[["Label", b.label], ["Question", b.question], ["Other wordings", (b.questions || []).join("; ")], ["Status", <Badge kind={b.status === "verified" ? "ok" : "warn"}>{b.status}</Badge>],
      ["Inputs", (b.parameters || []).map((p: any) => `:${p.name}${p.field ? ` (${p.field})` : ""}`).join(", ") || "None"],
      ["Implementation", b.semantic_query ? `Modelled as a ${b.semantic_query.type} query and checked on validation` : "Reviewed SQL only"],
      ["Verified", b.verified_by ? `by ${b.verified_by}${b.verified_at ? ` on ${b.verified_at.slice(0, 10)}` : ""}` : ""], ...common]} />
    <CodeEditor label={`SQL of ${id}`} language="sql" value={b.sql} readOnly minLines={4} />
  </div>;
  if (kind === "concept") return <Facts rows={[["Category", b.category], ["Implemented by", (b.bindings || []).join(", ")], ...common]} />;
  if (kind === "value_mapping") return <div className="stack">
    <Facts rows={[["Codes", whole ? whole.values.map((v: any) => `${v.value} = ${v.label}`
      + (v.synonyms?.length ? ` (also: ${v.synonyms.join(", ")})` : "")).join("; ") : `${valueCount(model, b)} values`], ...common]} />
    <MappingUse vocabId={id} />
  </div>;
  return <Facts rows={[["Label", b.label], ...common]} />;
}

function RelationshipFacts({ b }: { b: any }) {
  const { model } = useApp();
  const label = (name: string) => model.elements.dataset?.[name]?.label || name;
  return <Facts rows={[["Joins", <>{label(b.from)} → {label(b.to)}</>],
    ["On", <span className="mono">{b.from_columns.map((c: string, i: number) => `${b.from}.${c} = ${b.to}.${b.to_columns[i]}`).join(" and ")}</span>],
    ["Cardinality", pretty(b.cardinality)], ["Unmatched rows", b.join_type === "left_outer" ? `Kept (${label(b.from)} rows without a match stay)` : "Dropped (inner join)"]]} />;
}

/** The object's own editor, in place. Datasets open their page; viewers get a readable summary. */
export function ObjectProperties({ kind, id, onEditRelationship }: { kind: string; id: string; onEditRelationship?: () => void }) {
  const { model, user, edit, proposed, csId } = useApp();
  const analyze = useAnalyzeQuery();
  const b = model.elements[kind]?.[id];
  if (!b) return <Alert>This object is not in the current catalog view.</Alert>;
  const studio = (ref: string) => <Link className="small" path={`studio/library/${encodeURIComponent(ref)}`}>Evidence and history in Knowledge Studio</Link>;
  if (kind === "dataset") return <div className="stack">
    <ObjectFacts kind={kind} id={id} />
    <div><Link variant="default" size="small" path={`datasets/${id}`}>Open {KIND_TITLES[kind].toLowerCase()}</Link></div>
  </div>;
  if (user.role === "viewer") return <ObjectFacts kind={kind} id={id} />;
  if (kind === "value_mapping") return <VocabEditor key={id} vocabId={id} standalone />;
  if (kind === "relationship") return <div className="stack">
    <RelationshipFacts b={b} />
    {onEditRelationship ? <div><Button size="small" onClick={onEditRelationship}>Edit relationship</Button></div>
      : <RelationshipForm key={id} relName={id} onDone={() => undefined} />}
  </div>;
  if (kind === "metric" || kind === "verified_query" || kind === "concept") return <div className="stack">
    <DefinitionForm key={JSON.stringify(b)} kind={kind} initial={b} create={!!proposed} stageLabel={proposed}
      save={body => edit(kind, id, body, undefined, kind === "concept" ? { needs_confirmation_by: "business_owner" } : undefined)}
      analyze={body => analyze(body, csId)} />
    {!proposed && <div>{studio(`${kind}:${id}`)}</div>}
  </div>;
  return <ObjectFacts kind={kind} id={id} />;
}

export function ObjectPanel({ kind, id, properties, heading: Heading = "h2", draft }: {
  kind: string; id: string; properties?: ReactNode; heading?: "h2" | "h3"; draft?: boolean;
}) {
  const { model } = useApp();
  const [tab, setTab] = useState("Properties");
  const b = model.elements[kind]?.[id];
  const title = KIND_TITLES[kind] || kind;
  return <section className="object-panel stack" aria-label={`${title} ${b?.label || id}`}>
    <div className="row between wrap">
      <Heading className="object-panel-title">{b?.label || b?.question || id} <span className="muted small">{draft ? `New ${title.toLowerCase()}` : title} · <span className="mono">{id}</span></span></Heading>
      {!draft && <div className="cluster">
        <Tabs label="Object view" tabs={["Properties", "YAML", "JSON"]} active={tab} onChange={setTab} />
        <InvestigateLink about={`${kind}:${id}`} />
        {b && DELETABLE.includes(kind) && <DeleteButton kind={kind} id={id} label={b.label || b.question || id} />}
      </div>}
    </div>
    {tab === "Properties" || draft ? properties ?? <ObjectProperties kind={kind} id={id} />
      : <ObjectCode key={tab} kind={kind} id={id} format={tab === "YAML" ? "yaml" : "json"} />}
  </section>;
}

/** Rows for a list page: what distinguishes each object at a glance. */
export function summary(model: any, kind: string, b: any): string {
  if (kind === "relationship") return `${b.from} → ${b.to} · ${pretty(b.cardinality)}`;
  if (kind === "metric") return expressionText(b.expression);
  if (kind === "verified_query") return `${b.status}${b.parameters?.length ? ` · inputs ${b.parameters.map((p: any) => p.name).join(", ")}` : ""}`;
  if (kind === "value_mapping") return `${valueCount(model, b)} values`;
  return b.description || "";
}

export function ObjectTable({ kind, rows, selected, path }: { kind: string; rows: any[]; selected?: string; path: (name: string) => string }) {
  const { model } = useApp();
  return <DataTable dense>
    <thead><tr><th>{kind === "verified_query" ? "Question" : "Name"}</th><th>Definition</th></tr></thead>
    <tbody>{rows.map(b => <tr key={b.name} aria-current={b.name === selected ? "true" : undefined}>
      <td><Link path={path(b.name)}>{kind === "verified_query" ? b.question : b.label}</Link>
        {model.drafted?.some((r: string) => r === `${kind}:${b.name}`) && <> <Badge tone="draft">changed</Badge></>}</td>
      <td className={kind === "metric" ? "mono small" : "small"}>{summary(model, kind, b)}</td>
    </tr>)}</tbody>
  </DataTable>;
}
