import { ArrowDown, ArrowUp, Check, X } from "../ui/icons";
import { Badge, Button, Card, DataTable, Disclosure, EmptyState, Field, IconButton, Link, ListRow, LoadState, Page, PageHeader, SaveBar, TabNav } from "../ui";
import { useDialogs } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api, ApiError, qs } from "../api";
import { useApp, useLoad } from "../state";
import { CertBadges, Issues } from "../components";
import { RelationshipDialog, relationshipSentence } from "../RelationshipDialog";
import { VocabEditor } from "../VocabEditor";
import { columnExpression, datasetOf, expressionText, fieldColumn, kindOf, relationshipsOf } from "../model";

const DATATYPES = ["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz", "Opaque"];

const TABS = ["Overview", "Fields", "Relationships", "Values", "Checks", "Code"];

export function DatasetEditor({ id, tab, focus, scoped }: { id: string; tab: string; focus?: string; scoped?: boolean }) {
  const { model, selection, setSelection, routePath, domain: currentDomain, setDomain } = useApp();
  const ds = datasetOf(model, id);
  const kind = kindOf(model, id);
  useEffect(() => {
    if (focus && ds) document.getElementById("catalog-" + focus)?.focus();
  }, [id, tab, focus, !!ds]);
  useEffect(() => {
    // Opening a dataset (by link or URL) moves you into the domain that owns it.
    if (ds && ds.domain !== currentDomain && model.elements.domain[ds.domain]) setDomain(ds.domain);
  }, [id, ds?.domain]);
  useEffect(() => {
    // Keep a more specific selection (a field or relationship of this dataset) when arriving via a link.
    if (ds && !(selection?.kind === kind && selection.id === id)) setSelection({ kind, id });
  }, [id, !!ds]);
  if (!ds) return <Page><EmptyState>Dataset {id} not found in this change set.</EmptyState></Page>;
  const src = kind === "dataset" ? ds.source : "reviewed SQL (base query)";
  const domain = model.elements.domain[ds.domain];
  const fieldLabel = (fid: string) => ds.fields.find((f: any) => f.name === fid)?.label || fid;
  return (
    <Page width={tab === "Fields" ? "wide" : undefined}>
      <PageHeader title={ds.label} heading={scoped ? "h2" : "h1"} actions={<>{kind === "base_query" && <Badge>Base query</Badge>}<CertBadges refKey={`${kind}:${id}`} /></>} />
      <dl className="dataset-meta">
        <div><dt>Row meaning</dt><dd>{ds.row_meaning || "(not defined)"}</dd></div>
        <div><dt>Primary key</dt><dd>{ds.primary_key.map(fieldLabel).join(", ") || "(not defined)"}</dd></div>
        <div><dt>Source</dt><dd>{src}</dd></div>
        {domain && <><div><dt>Domain</dt><dd>{domain.label}</dd></div>
          <div><dt>Owner</dt><dd>{domain.owners.business.join(", ") || "—"}</dd></div></>}
      </dl>
      <TabNav aria-label="Dataset tabs">{TABS.map(name => <Link key={name} className="tab"
        path={routePath(`datasets/${id}?tab=${name}`)} aria-current={tab === name ? "page" : undefined}>{name}</Link>)}</TabNav>
      {tab === "Overview" && <Overview ds={ds} kind={kind} />}
      {tab === "Fields" && <Fields ds={ds} kind={kind} />}
      {tab === "Relationships" && <Relationships ds={ds} />}
      {tab === "Values" && <Values ds={ds} kind={kind} />}
      {tab === "Checks" && <Checks ds={ds} kind={kind} />}
      {tab === "Code" && (scoped ? <DraftCode key={JSON.stringify(ds)} ds={ds} kind={kind}/> : <Code ds={ds} kind={kind}/>)}
    </Page>
  );
}

function useDraft(ds: any) {
  const [draft, setDraft] = useState<any>(ds);
  useEffect(() => { setDraft(ds); }, [JSON.stringify(ds)]);
  return [draft, setDraft, JSON.stringify(draft) !== JSON.stringify(ds)] as const;
}

function DatasetSaveBar({ dirty, onSave, onDiscard }: { dirty: boolean; onSave: () => void; onDiscard: () => void }) {
  const {proposed} = useApp();
  if (!dirty && !proposed) return null;
  return (
    <SaveBar message={dirty ? "Unsaved edits" : "Proposed dataset"}>
      <Button size="small" onClick={onDiscard}>Discard</Button>
      <Button variant="primary" size="small" onClick={onSave}>{proposed || "Save to change set"}</Button>
    </SaveBar>
  );
}

function Overview({ ds, kind }: { ds: any; kind: string }) {
  const { edit, model, csId } = useApp();
  const [d, setD, dirty] = useDraft(ds);
  const set = (patch: any) => setD({ ...d, ...patch });
  const [issues, , checking] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.name]);
  const identityIssue = (issues || []).find((i: any) => i.element === `${kind}:${ds.name}` && i.check === "identity");
  return (
    <div className="stack narrow">
      <Field>Name<input value={d.label} onChange={(e) => set({ label: e.target.value })} /></Field>
      <Field>Business description<textarea rows={2} value={d.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      <Field label="What does one row represent?" hint="Grain — the most important correctness fact.">
        {hintId => <input aria-describedby={hintId} value={d.row_meaning} onChange={e => set({ row_meaning: e.target.value })} />}
      </Field>
      <fieldset className="stack">
        <legend>Primary key: which fields identify a row?</legend>
        <div className="row gap wrap">
          {d.fields.map((f: any) => (
            <label key={f.name} className="check">
              <input type="checkbox" checked={d.primary_key.includes(f.name)}
                onChange={(e) => set({ primary_key: e.target.checked ? [...d.primary_key, f.name] : d.primary_key.filter((x: string) => x !== f.name) })} />
              {f.label}
            </label>
          ))}
        </div>
        <span className="small">
          {!ds.primary_key.length ? <Badge kind="warn">not defined — answers cannot guarantee one row per record</Badge>
            : checking ? <LoadState label="Checking uniqueness…" />
            : identityIssue ? <Badge kind="err"><X aria-hidden="true" />{identityIssue.message}</Badge>
            : <Badge kind="ok"><Check aria-hidden="true" />unique in the current data</Badge>}
          <span className="muted"> Re-checked on every validation and publish.</span>
        </span>
      </fieldset>
      {kind === "dataset" && (
        <Field label="Which rows belong in this dataset?" hint={`${d.filter ? "Only rows passing the filter below are ever used." : "Every source row belongs."} An Ossie expression over source columns.`}>
          {hintId => <input aria-describedby={hintId} className="mono" value={expressionText(d.filter)}
            onChange={e => set({ filter: e.target.value ? { sql: e.target.value } : null })} placeholder="leave empty for all rows, e.g. STATUS <> 'X'" />}
        </Field>
      )}
      <Disclosure title="Source (developer)">
        {kind === "dataset" ? (
          <Field>Table or view<input className="mono" value={d.source} onChange={(e) => set({ source: e.target.value })} /></Field>
        ) : (
          <>
            <Field>SQL dialect<input className="mono" value={d.dialect} onChange={(e) => set({ dialect: e.target.value })} /></Field>
            <Field>Reviewed SQL (one SELECT; its output columns become fields)
              <textarea className="mono" rows={10} value={d.source} onChange={(e) => set({ source: e.target.value })} /></Field>
          </>
        )}
      </Disclosure>
      <div className="muted small">Domain: {model.elements.domain[d.domain]?.label}</div>
      <DatasetSaveBar dirty={dirty} onDiscard={() => setD(ds)} onSave={() => edit(kind, ds.name, d)} />
    </div>
  );
}

function Fields({ ds, kind }: { ds: any; kind: string }) {
  const { prompt } = useDialogs();
  const { edit, model, csId, setCsId, routePath, toast, refreshAll, setSelection, setRightTab, proposed } = useApp();
  const [d, setD, dirty] = useDraft(ds);
  const [tech, setTech] = useState(false);
  // Names are stable: changing one is an explicit rename that updates every reference in the same change set.
  const rename = async (f: any) => {
    const newId = await prompt({ title: `Rename field “${f.label}”`, label: "New field name", initial: f.name, action: "Rename",
      message: "References in the primary key, default columns, relationships, tests and the identifier default are updated in the same change set." });
    if (!newId || newId === f.name) return;
    try {
      const r = await api.post("/api/rename", { cs_id: csId, ref: `${kind}:${ds.name}/fields/${f.name}`, new_id: newId });
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Renamed ${f.name} → ${newId}: ${r.proposals.length} element(s) updated in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const [tables] = useLoad(() => api.get(`/api/technical/tables${qs({ cs: csId })}`), [csId]);
  const tableName = kind === "dataset" ? ds.source.split(".").pop() : null;
  const table = (tables || []).find((t: any) => t.name === tableName);
  const used = new Set(d.fields.map((f: any) => fieldColumn(f)));
  const unused = (table?.columns || []).filter((c: any) => !used.has(c.name));
  const mappings: any[] = Object.values(model.elements.value_mapping || {});
  const defaults: string[] = d.settings.default_columns;

  const setField = (i: number, patch: any) => setD({ ...d, fields: d.fields.map((f: any, j: number) => (j === i ? { ...f, ...patch } : f)) });
  const setSynonyms = (i: number, text: string) => {
    const synonyms = text.split(",").map((x) => x.trim()).filter(Boolean);
    const ai = { ...(d.fields[i].ai_context || {}), synonyms };
    setField(i, { ai_context: synonyms.length || ai.instructions || ai.examples?.length ? ai : null });
  };
  const setExpression = (i: number, text: string) => {
    const expression = d.fields[i].expression;
    setField(i, { expression: expression.sql || !expression.dialects?.length ? { ...expression, sql: text }
      : { ...expression, dialects: expression.dialects.map((v: any, j: number) => (j === 0 ? { ...v, expression: text } : v)) } });
  };
  const toggleDefault = (fid: string) =>
    setD({ ...d, settings: { default_columns: defaults.includes(fid) ? defaults.filter((x) => x !== fid) : [...defaults, fid] } });
  const move = (fid: string, delta: number) => {
    const i = defaults.indexOf(fid);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= defaults.length) return;
    const next = [...defaults];
    [next[i], next[j]] = [next[j], next[i]];
    setD({ ...d, settings: { default_columns: next } });
  };
  const addColumn = (col: string) => {
    if (!col) return;
    const fid = col.toLowerCase().replace(/[^a-z0-9]+/g, "_");
    setD({ ...d, fields: [...d.fields, { name: fid, label: col.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()), description: "", expression: columnExpression(col) }] });
  };

  return (
    <div>
      <div className="row between">
        <span className="muted small">Edit like a spreadsheet. Default columns are what a normal answer shows, in order.</span>
        <label className="check"><input type="checkbox" checked={tech} onChange={(e) => setTech(e.target.checked)} /> Show technical</label>
      </div>
      <DataTable editable dense tall>
        <thead>
          <tr>
            <th>Default</th>
            <th>Label</th>
            <th>Business description</th>
            <th>Value mapping</th>
            <th>Synonyms</th>
            <th title="Each field is certified on its own: meaning by a business owner, implementation by a developer">Certification</th>
            {tech && <th>Data type</th>}
            {tech && <th>Expression</th>}
            {tech && <th>Name</th>}
            <th />
          </tr>
        </thead>
        <tbody>
          {d.fields.map((f: any, i: number) => (
            <tr key={f.name} id={"catalog-fields/"+f.name} tabIndex={-1}>
              <td className="nowrap">
                <input type="checkbox" aria-label={`Show ${f.label} by default`} checked={defaults.includes(f.name)} onChange={() => toggleDefault(f.name)} />
                {defaults.includes(f.name) && (
                  <span className="small">
                    {defaults.indexOf(f.name) + 1}
                    <IconButton label="Move column up" variant="text" size="small" onClick={() => move(f.name, -1)}><ArrowUp aria-hidden="true" /></IconButton>
                    <IconButton label="Move column down" variant="text" size="small" onClick={() => move(f.name, 1)}><ArrowDown aria-hidden="true" /></IconButton>
                  </span>
                )}
              </td>
              <td>
                <input aria-label="Label" value={f.label} onChange={(e) => setField(i, { label: e.target.value })} />
                {d.primary_key.includes(f.name) && <Badge title="Part of the primary key">ID</Badge>}
                {fieldColumn(f) === null && <Badge title="Calculated by an expression — turn on “Show technical” to see it">ƒ calculated</Badge>}
              </td>
              <td><input aria-label="Business description" value={f.description} onChange={(e) => setField(i, { description: e.target.value })} /></td>
              <td className="nowrap">
                <select aria-label="Value mapping" value={f.value_mapping || ""} onChange={(e) => setField(i, { value_mapping: e.target.value || null })}>
                  <option value="">—</option>
                  {mappings.map((v) => <option key={v.name} value={v.name}>{v.label}</option>)}
                </select>
                {f.value_mapping && <Link className="small" title="Edit the business labels of the stored codes" path={routePath(`datasets/${ds.name}?tab=Values`)}>edit</Link>}
              </td>
              <td><input aria-label="Synonyms" value={(f.ai_context?.synonyms || []).join(", ")} onChange={(e) => setSynonyms(i, e.target.value)} /></td>
              <td className="nowrap" onClick={() => { setSelection({ kind, id: ds.name, sub: `fields/${f.name}` }); setRightTab("inspector"); }} title="Open in the Inspector">
                <CertBadges refKey={`${kind}:${ds.name}/fields/${f.name}`} compact />
              </td>
              {tech && (
                <td>
                  <select aria-label="Data type" value={f.datatype || ""} onChange={(e) => setField(i, { datatype: e.target.value || null })}>
                    <option value="">—</option>
                    {DATATYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                </td>
              )}
              {tech && (
                <td>
                  {fieldColumn(f) === null ? (
                    <Disclosure title={<span className="small">ƒ {f.expression.sql ? "Ossie expression" : `${f.expression.dialects?.[0]?.dialect} expression`}</span>}>
                      <textarea aria-label="Expression" className="mono" rows={8} value={expressionText(f.expression)} onChange={(e) => setExpression(i, e.target.value)} />
                    </Disclosure>
                  ) : (
                    <input aria-label="Expression" className="mono small" value={f.expression.sql} onChange={(e) => setExpression(i, e.target.value)} />
                  )}
                </td>
              )}
              {tech && (
                <td className="mono small nowrap">
                  {f.name}
                  {!dirty && !proposed && <Button variant="text" size="small" title="Rename and update every reference" onClick={() => rename(f)}>rename</Button>}
                </td>
              )}
              <td><IconButton variant="text" size="small" label="Remove field" onClick={() => setD({ ...d, fields: d.fields.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton></td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      <div className="row gap">
        {tableName && <>
          <span className="small">Add a field from {tableName}:</span>
          <select aria-label="Add a source column" value="" onChange={(e) => addColumn(e.target.value)}>
            <option value="">choose column…</option>
            {unused.map((c: any) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}
          </select>
        </>}
        <Button variant="text" onClick={() => setD({ ...d, fields: [...d.fields, { name: `calc_${d.fields.length}`, label: "New calculated field", description: "", expression: { sql: "CASE WHEN COL = 'x' THEN 'X' END" } }] })}>
          + calculated field (expression)
        </Button>
      </div>
      <DatasetSaveBar dirty={dirty} onDiscard={() => setD(ds)} onSave={() => edit(kind, ds.name, d)} />
    </div>
  );
}

function Relationships({ ds }: { ds: any }) {
  const { model, setSelection } = useApp();
  const [dialog, setDialog] = useState<any>(null);
  const related = relationshipsOf(model, ds.name);
  return (
    <div>
      <Button size="small" onClick={() => setDialog({ dsId: ds.name })}>+ Relationship</Button>
      {related.length === 0 && <EmptyState>No relationships yet. Use the Model view or the assistant's “suggest relationships”.</EmptyState>}
      {related.map(({ rel: r }) => (
        <Card as="div" key={r.name} id={"catalog-relationships/"+r.name} tabIndex={-1} className="rel" onClick={() => setSelection({ kind: "relationship", id: r.name })}>
          <div className="row between">
            <span><b>{r.label}</b> <CertBadges refKey={`relationship:${r.name}`} /></span>
            <Button size="small" onClick={() => setDialog({ relName: r.name })}>Edit</Button>
          </div>
          {r.description && <div>{r.description}</div>}
          <div className="small">{relationshipSentence(model, r)}</div>
        </Card>
      ))}
      {dialog && <RelationshipDialog {...dialog} onClose={() => setDialog(null)} />}
    </div>
  );
}

function Values({ ds, kind }: { ds: any; kind: string }) {
  const { csId } = useApp();
  const [issues] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.name]);
  const withValues = ds.fields.filter((f: any) => f.value_mapping);
  const unmappedFor = (fid: string) => {
    const i = (issues || []).find((x: any) => x.element === `${kind}:${ds.name}/fields/${fid}` && x.check === "values");
    if (!i) return [];
    return [...i.message.matchAll(/(\S+) \(\d+ rows\)/g)].map((m) => m[1]);
  };
  if (!withValues.length) return <EmptyState>No fields use a value mapping. Pick one in the Fields grid, or paste SQL with CASE/IN to extract one.</EmptyState>;
  return (
    <div>
      <div className="muted small">Business labels for the codes stored in the source. Questions use the labels and synonyms; queries use the codes.</div>
      {withValues.map((f: any) => (
        <Card as="div" key={f.name}>
          <div className="small muted">Field: {f.label}</div>
          <VocabEditor vocabId={f.value_mapping} unmapped={unmappedFor(f.name)} />
        </Card>
      ))}
    </div>
  );
}

function Checks({ ds, kind }: { ds: any; kind: string }) {
  const { csId } = useApp();
  const [issues, , l1] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.name]);
  const [examples, , l2] = useLoad(() => api.get(`/api/examples/run${qs({ cs: csId })}`), [csId, ds.name]);
  const mine = (issues || []).filter((i: any) => i.element === `${kind}:${ds.name}` || i.element.startsWith(`${kind}:${ds.name}/`));
  return (
    <div>
      <h4>Validation {csId ? `(draft ${csId})` : "(published)"}</h4>
      {l1 ? <LoadState label="Running checks…" /> : <Issues issues={mine} />}
      <h4>Tests</h4>
      {l2 && <LoadState label="Running…" />}
      {(examples || []).filter((e: any) => !e.query || e.query.dataset === ds.name).map((e: any) => (
        <ListRow key={e.id}>
          <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge> {e.question} <span className="muted small">{e.row_count} rows</span>
          {e.failures.map((f: string, i: number) => <div key={i} className="small err-text">{f}</div>)}
        </ListRow>
      ))}
    </div>
  );
}

function DraftCode({ ds, kind }: { ds: any; kind: string }) {
  const {edit,proposed} = useApp();
  const initial=JSON.stringify(ds,null,2);
  const [text,setText]=useState(initial), [error,setError]=useState("");
  return <form className="stack" onSubmit={async event=>{
    event.preventDefault(); setError("");
    try {
      const body=JSON.parse(text);
      if(body.name!==ds.name) throw Error("Keep the dataset name when editing this definition.");
      await edit(kind,ds.name,body);
    } catch(e:any){setError(e.message);}
  }}><Field>Dataset definition (JSON)<textarea className="code" rows={16} value={text} onChange={e=>setText(e.target.value)}/></Field>
    {error && <p role="alert">{error}</p>}
    <Button type="submit" variant="primary" disabled={!proposed && text===initial}>{proposed || "Save to change set"}</Button>
  </form>;
}

function Code({ ds, kind }: { ds: any; kind: string }) {
  const { csId, setCsId, toast, refreshAll } = useApp();
  const [format, setFormat] = useState("yaml");
  const [notice, setNotice] = useState<any>(null);
  // A validation error points at a key path; the same thing can be fixed in the matching tab.
  const fixTab = (path: string = "") => {
    const head = path.split(".")[0];
    return head === "fields" ? "Fields"
      : ["row_meaning", "primary_key", "unique_keys", "filter", "source", "dialect", "label", "description"].includes(head) ? "Overview" : null;
  };
  const [text, setText] = useState("");
  const [orig, setOrig] = useState("");
  const [errors, setErrors] = useState<any[]>([]);
  useEffect(() => {
    api.get(`/api/yaml/${kind}/${ds.name}${qs({ cs: csId, format })}`).then((r) => {
      setText(r.text);
      setOrig(r.text);
    });
  }, [ds.name, csId, format, JSON.stringify(ds)]);
  const save = async () => {
    setErrors([]);
    try {
      const res = await api.put("/api/yaml", { cs_id: csId, text, filename: `${ds.name}.${format}` });
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      toast(`${res.proposals.length} proposal(s) added to ${res.change_set_id}`);
      setNotice(res.conflicts.length || res.renames.length ? res : null);
      refreshAll();
    } catch (e: any) {
      if (e instanceof ApiError && e.body?.errors) setErrors(e.body.errors);
      else toast(e.message, "err");
    }
  };
  return (
    <div>
      <div className="row between">
        <span className="muted small">
          The same definition as the tabs above. Saving turns your edit into atomic proposals, reviewed in business language. Schema:{" "}
          <Link href="/api/schema" target="_blank">/api/schema</Link> (use with the YAML language server for autocomplete).
        </span>
        <span>
          <select value={format} onChange={(e) => setFormat(e.target.value)}>
            <option value="yaml">YAML</option>
            <option value="json">JSON</option>
          </select>{" "}
          <Link variant="default" size="small" href={`/api/export.zip${qs({ cs: csId })}`}>Download all</Link>
        </span>
      </div>
      <textarea className="code" value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
      {errors.length > 0 && (
        <ul className="issues">
          {errors.map((e, i) => (
            <li key={i} className="error">
              {e.line ? `line ${e.line}: ` : ""}{e.message}
              {fixTab(e.path) && <> — <Link path={`datasets/${ds.name}?tab=${fixTab(e.path)}`}>fix in the {fixTab(e.path)} tab</Link></>}
            </li>
          ))}
        </ul>
      )}
      {notice && (
        <Card as="div" className="small">
          {notice.conflicts.length > 0 && <div><Badge kind="err">{notice.conflicts.length} conflict(s)</Badge> Someone changed the same attribute since this text was loaded. Choose between the two versions in the review.</div>}
          {notice.renames.map((r: any) => (
            <div key={r.ref}><Badge kind="warn">probable rename</Badge> {r.kind} <span className="mono">{r.from}</span> → <span className="mono">{r.to}</span>: in a file this is a delete plus an add. Confirm the rename in the review to update {r.dangling.length} reference(s).</div>
          ))}
          <Link path={`changesets/${notice.change_set_id}`}>Open review of {notice.change_set_id}</Link>
        </Card>
      )}
      <div className="row gap">
        <Button variant="primary" disabled={text === orig} onClick={save}>Save as proposals</Button>
        <Button disabled={text === orig} onClick={() => setText(orig)}>Revert</Button>
      </div>
    </div>
  );
}
