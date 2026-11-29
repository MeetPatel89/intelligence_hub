import { ArrowDown, ArrowUp, Check, X } from "../ui/icons";
import { Badge, Button, Card, DataTable, Disclosure, EmptyState, Field, IconButton, Link, ListRow, LoadState, Page, PageHeader, SaveBar, TabNav } from "../ui";
import { useDialogs } from "../ui/Dialog";
import { useEffect, useState } from "react";
import { api, ApiError, qs } from "../api";
import { useApp, useLoad } from "../state";
import { CertBadges, Issues, USE_LABEL, USE_PLAIN, USE_TECH } from "../components";
import { RelationshipDialog } from "../RelationshipDialog";
import { VocabEditor } from "../VocabEditor";

const TABS = ["Overview", "Fields", "Relationships", "Values", "Checks", "Code"];

export function DatasetEditor({ id, tab, focus, scoped }: { id: string; tab: string; focus?: string; scoped?: boolean }) {
  const { model, selection, setSelection, routePath, domain: currentDomain, setDomain } = useApp();
  const ds = model.elements.dataset[id];
  useEffect(() => {
    if (focus && ds) document.getElementById("catalog-" + focus)?.focus();
  }, [id, tab, focus, !!ds]);
  useEffect(() => {
    // Opening a dataset (by link or URL) moves you into the domain that owns it.
    if (ds && ds.domain !== currentDomain && model.elements.domain[ds.domain]) setDomain(ds.domain);
  }, [id, ds?.domain]);
  useEffect(() => {
    // Keep a more specific selection (a field or relationship of this dataset) when arriving via a link.
    if (ds && !(selection?.kind === "dataset" && selection.id === id)) setSelection({ kind: "dataset", id });
  }, [id, !!ds]);
  if (!ds) return <Page><EmptyState>Dataset {id} not found in this change set.</EmptyState></Page>;
  const src = ds.source.table ? ds.source.table : "reviewed SQL query";
  const domain = model.elements.domain[ds.domain];
  const fieldLabel = (fid: string) => ds.fields.find((f: any) => f.id === fid)?.label || fid;
  return (
    <Page width={tab === "Fields" ? "wide" : undefined}>
      <PageHeader title={ds.label} heading={scoped ? "h2" : "h1"} actions={<CertBadges refKey={`dataset:${id}`} />} />
      <dl className="dataset-meta">
        <div><dt>Row meaning</dt><dd>{ds.row_meaning || "(not defined)"}</dd></div>
        <div><dt>Identity</dt><dd>{ds.identity.map(fieldLabel).join(", ") || "(not defined)"}</dd></div>
        <div><dt>Source</dt><dd>{src}</dd></div>
        {domain && <><div><dt>Domain</dt><dd>{domain.label}</dd></div>
          <div><dt>Owner</dt><dd>{domain.owners.business.join(", ") || "—"}</dd></div></>}
      </dl>
      <TabNav aria-label="Dataset tabs">{TABS.map(name => <Link key={name} className="tab"
        path={routePath(`datasets/${id}?tab=${name}`)} aria-current={tab === name ? "page" : undefined}>{name}</Link>)}</TabNav>
      {tab === "Overview" && <Overview ds={ds} />}
      {tab === "Fields" && <Fields ds={ds} />}
      {tab === "Relationships" && <Relationships ds={ds} />}
      {tab === "Values" && <Values ds={ds} />}
      {tab === "Checks" && <Checks ds={ds} />}
      {tab === "Code" && (scoped ? <DraftCode key={JSON.stringify(ds)} ds={ds}/> : <Code ds={ds}/>)}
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

function Overview({ ds }: { ds: any }) {
  const { edit, model, csId } = useApp();
  const [d, setD, dirty] = useDraft(ds);
  const set = (patch: any) => setD({ ...d, ...patch });
  const [issues, , checking] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.id]);
  const identityIssue = (issues || []).find((i: any) => i.element === `dataset:${ds.id}` && i.check === "identity");
  return (
    <div className="stack narrow">
      <Field>Name<input value={d.label} onChange={(e) => set({ label: e.target.value })} /></Field>
      <Field>Business description<textarea rows={2} value={d.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      <Field label="What does one row represent?" hint="Grain — the most important correctness fact.">
        {hintId => <input aria-describedby={hintId} value={d.row_meaning} onChange={e => set({ row_meaning: e.target.value })} />}
      </Field>
      <fieldset className="stack">
        <legend>What identifies a row?</legend>
        <div className="row gap wrap">
          {d.fields.map((f: any) => (
            <label key={f.id} className="check">
              <input type="checkbox" checked={d.identity.includes(f.id)}
                onChange={(e) => set({ identity: e.target.checked ? [...d.identity, f.id] : d.identity.filter((x: string) => x !== f.id) })} />
              {f.label}
            </label>
          ))}
        </div>
        <span className="small">
          {!ds.identity.length ? <Badge kind="warn">not defined — answers cannot guarantee one row per record</Badge>
            : checking ? <LoadState label="Checking uniqueness…" />
            : identityIssue ? <Badge kind="err"><X aria-hidden="true" />{identityIssue.message}</Badge>
            : <Badge kind="ok"><Check aria-hidden="true" />unique in the current data</Badge>}
          <span className="muted"> Re-checked on every validation and publish.</span>
        </span>
      </fieldset>
      <Field label="Which rows belong in this dataset?" hint={`${d.population ? "Only rows passing the filter below are ever used." : "Every source row belongs."} Developers: SQL over the source, alias t.`}>
        {hintId => <input aria-describedby={hintId} className="mono" value={d.population || ""} onChange={e => set({ population: e.target.value || null })} placeholder={`leave empty for all rows, e.g. t."STATUS" <> 'X'`} />}
      </Field>
      <Disclosure title="Source (developer)">
        {d.source.table ? (
          <div>Table <span className="mono">{d.source.table}</span></div>
        ) : (
          <textarea className="mono" rows={10} value={d.source.sql} onChange={(e) => set({ source: { ...d.source, sql: e.target.value } })} />
        )}
      </Disclosure>
      <div className="muted small">Domain: {model.elements.domain[d.domain]?.label}</div>
      <DatasetSaveBar dirty={dirty} onDiscard={() => setD(ds)} onSave={() => edit("dataset", ds.id, d)} />
    </div>
  );
}

function Fields({ ds }: { ds: any }) {
  const { prompt } = useDialogs();
  const { edit, model, csId, setCsId, routePath, toast, refreshAll, setSelection, setRightTab, proposed } = useApp();
  const [d, setD, dirty] = useDraft(ds);
  const [tech, setTech] = useState(false);
  // IDs are stable: changing one is an explicit rename that updates every reference in the same change set.
  const rename = async (f: any) => {
    const newId = await prompt({ title: `Rename field “${f.label}”`, label: "New field ID", initial: f.id, action: "Rename",
      message: "References in identity, default columns, relationships, examples and the identifier default are updated in the same change set." });
    if (!newId || newId === f.id) return;
    try {
      const r = await api.post("/api/rename", { cs_id: csId, ref: `dataset:${ds.id}/fields/${f.id}`, new_id: newId });
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Renamed ${f.id} → ${newId}: ${r.proposals.length} element(s) updated in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const [tables] = useLoad(() => api.get(`/api/technical/tables${qs({ cs: csId })}`), [csId]);
  const table = (tables || []).find((t: any) => t.name === ds.source.table);
  const used = new Set(d.fields.map((f: any) => f.source));
  const unused = (table?.columns || []).filter((c: any) => !used.has(c.name));
  const vocabs: any[] = Object.values(model.elements.vocabulary);
  const defaults: string[] = d.settings.default_columns;

  const setField = (i: number, patch: any) => setD({ ...d, fields: d.fields.map((f: any, j: number) => (j === i ? { ...f, ...patch } : f)) });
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
    setD({ ...d, fields: [...d.fields, { id: fid, label: col.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()), description: "", source: col, calculated: null, values: null, aliases: [] }] });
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
            <th>Value set</th>
            <th>Aliases</th>
            <th title="Each field is certified on its own: meaning by a business owner, implementation by a developer">Certification</th>
            {tech && <th>Source / calculation</th>}
            {tech && <th>id</th>}
            <th />
          </tr>
        </thead>
        <tbody>
          {d.fields.map((f: any, i: number) => (
            <tr key={f.id} id={"catalog-fields/"+f.id} tabIndex={-1}>
              <td className="nowrap">
                <input type="checkbox" checked={defaults.includes(f.id)} onChange={() => toggleDefault(f.id)} />
                {defaults.includes(f.id) && (
                  <span className="small">
                    {defaults.indexOf(f.id) + 1}
                    <IconButton label="Move column up" variant="text" size="small" onClick={() => move(f.id, -1)}><ArrowUp aria-hidden="true" /></IconButton>
                    <IconButton label="Move column down" variant="text" size="small" onClick={() => move(f.id, 1)}><ArrowDown aria-hidden="true" /></IconButton>
                  </span>
                )}
              </td>
              <td>
                <input value={f.label} onChange={(e) => setField(i, { label: e.target.value })} />
                {d.identity.includes(f.id) && <Badge title="Part of the row identity">ID</Badge>}
                {f.calculated && <Badge title="Calculated by reviewed SQL — turn on “Show technical” to see it">ƒ calculated</Badge>}
              </td>
              <td><input value={f.description} onChange={(e) => setField(i, { description: e.target.value })} /></td>
              <td className="nowrap">
                <select value={f.values || ""} onChange={(e) => setField(i, { values: e.target.value || null })}>
                  <option value="">—</option>
                  {vocabs.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
                </select>
                {f.values && <Link className="small" title="Edit the business values and their source codes" path={routePath(`datasets/${ds.id}?tab=Values`)}>edit</Link>}
              </td>
              <td><input value={(f.aliases || []).join(", ")} onChange={(e) => setField(i, { aliases: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })} /></td>
              <td className="nowrap" onClick={() => { setSelection({ kind: "dataset", id: ds.id, sub: `fields/${f.id}` }); setRightTab("inspector"); }} title="Open in the Inspector">
                <CertBadges refKey={`dataset:${ds.id}/fields/${f.id}`} compact />
              </td>
              {tech && (
                <td>
                  {f.calculated ? (
                    <Disclosure title={<span className="small">ƒ calculated (reviewed SQL)</span>}>
                      <textarea className="mono" rows={8} value={f.calculated.sql} onChange={(e) => setField(i, { calculated: { ...f.calculated, sql: e.target.value } })} />
                    </Disclosure>
                  ) : (
                    <span className="mono small">{f.source}</span>
                  )}
                </td>
              )}
              {tech && (
                <td className="mono small nowrap">
                  {f.id}
                  {!dirty && !proposed && <Button variant="text" size="small" title="Rename the id and update every reference" onClick={() => rename(f)}>rename</Button>}
                </td>
              )}
              <td><IconButton variant="text" size="small" label="Remove field" onClick={() => setD({ ...d, fields: d.fields.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton></td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      {ds.source.table && (
        <div className="row gap">
          <span className="small">Add a field from {ds.source.table}:</span>
          <select value="" onChange={(e) => addColumn(e.target.value)}>
            <option value="">choose column…</option>
            {unused.map((c: any) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}
          </select>
          <Button variant="text" onClick={() => setD({ ...d, fields: [...d.fields, { id: `calc_${d.fields.length}`, label: "New calculated field", description: "", source: null, calculated: { sql: "CASE WHEN t.\"COL\" = 'x' THEN 'X' END", output: [] }, values: null, aliases: [] }] })}>
            + calculated field (SQL)
          </Button>
        </div>
      )}
      <DatasetSaveBar dirty={dirty} onDiscard={() => setD(ds)} onSave={() => edit("dataset", ds.id, d)} />
    </div>
  );
}

function Relationships({ ds }: { ds: any }) {
  const { model, setSelection } = useApp();
  const [dialog, setDialog] = useState<any>(null);
  const incoming = Object.values(model.elements.dataset).flatMap((o: any) => o.relationships.filter((r: any) => r.to === ds.id).map((r: any) => ({ owner: o, r })));
  return (
    <div>
      <Button size="small" onClick={() => setDialog({ dsId: ds.id })}>+ Relationship</Button>
      {ds.relationships.length === 0 && <EmptyState>No relationships yet. Use the Model view or the assistant's “suggest relationships”.</EmptyState>}
      {ds.relationships.map((r: any) => {
        const t = model.elements.dataset[r.to];
        const lbl = (d: any, fid: string) => d?.fields.find((f: any) => f.id === fid)?.label || fid;
        const plain = (s: string) => s.replaceAll("{base}", ds.label.toLowerCase()).replaceAll("{target}", (t?.label || r.to).toLowerCase());
        const perRow = r.cardinality === "one_to_many" || r.cardinality === "many_to_many" ? "any number of" : "at most one of the";
        return (
          <Card as="div" key={r.id} id={"catalog-relationships/"+r.id} tabIndex={-1} className="rel" onClick={() => setSelection({ kind: "dataset", id: ds.id, sub: `relationships/${r.id}` })}>
            <div className="row between">
              <span><b>{r.label}</b> <CertBadges refKey={`dataset:${ds.id}/relationships/${r.id}`} /></span>
              <Button size="small" onClick={() => setDialog({ dsId: ds.id, relId: r.id })}>Edit</Button>
            </div>
            {r.description && <div>{r.description}</div>}
            <div className="small">
              A row of {ds.label} matches {t?.label || r.to} when {r.match.map(([a, b]: string[]) => `${lbl(ds, a)} = ${lbl(t, b)}`).join(" and ")}
              {r.conditions?.length ? <span className="mono"> and {r.conditions.join(" and ")}</span> : ""}. Each can match {perRow} {(t?.label || r.to).toLowerCase()}.
            </div>
            <ul className="changes small">
              {r.uses.map((u: string) => (
                <li key={u}>
                  Questions may {plain(USE_PLAIN[u])} <Badge kind={u === "qualify" || u === "exclude" ? "ok" : ""} title={USE_TECH[u]}>{USE_LABEL[u]}</Badge>
                  {(u === "expand" || u === "enrich") && <span className="muted"> — {r.keep_unmatched ? "rows with no match are kept" : "rows with no match are dropped"}</span>}
                </li>
              ))}
            </ul>
          </Card>
        );
      })}
      {incoming.length > 0 && (
        <>
          <h4>Relationships from other datasets</h4>
          {incoming.map(({ owner, r }: any) => (
            <div key={owner.id + r.id} className="muted small">
              {owner.label} → {ds.label}: {r.label} ({r.uses.map((u: string) => USE_LABEL[u]).join(", ")})
            </div>
          ))}
        </>
      )}
      {dialog && <RelationshipDialog {...dialog} onClose={() => setDialog(null)} />}
    </div>
  );
}

function Values({ ds }: { ds: any }) {
  const { csId } = useApp();
  const [issues] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.id]);
  const withValues = ds.fields.filter((f: any) => f.values);
  const unmappedFor = (fid: string) => {
    const i = (issues || []).find((x: any) => x.element === `dataset:${ds.id}/fields/${fid}` && x.check === "values");
    if (!i) return [];
    return [...i.message.matchAll(/(\S+) \(\d+ rows\)/g)].map((m) => m[1]);
  };
  if (!withValues.length) return <EmptyState>No fields use a value set. Pick one in the Fields grid, or paste SQL with CASE/IN to extract one.</EmptyState>;
  return (
    <div>
      <div className="muted small">Business values mapped to the literal codes stored in the source. Questions use the business names and aliases; queries use the literals.</div>
      {withValues.map((f: any) => (
        <Card as="div" key={f.id}>
          <div className="small muted">Field: {f.label}</div>
          <VocabEditor vocabId={f.values} unmapped={unmappedFor(f.id)} />
        </Card>
      ))}
    </div>
  );
}

function Checks({ ds }: { ds: any }) {
  const { csId } = useApp();
  const [issues, , l1] = useLoad(() => api.get(`/api/validate${qs({ cs: csId })}`), [csId, ds.id]);
  const [examples, , l2] = useLoad(() => api.get(`/api/examples/run${qs({ cs: csId })}`), [csId, ds.id]);
  const mine = (issues || []).filter((i: any) => i.element.startsWith(`dataset:${ds.id}`));
  return (
    <div>
      <h4>Validation {csId ? `(draft ${csId})` : "(published)"}</h4>
      {l1 ? <LoadState label="Running checks…" /> : <Issues issues={mine} />}
      <h4>Verified examples</h4>
      {l2 && <LoadState label="Running…" />}
      {(examples || []).filter((e: any) => !e.plan || e.plan.dataset === ds.id).map((e: any) => (
        <ListRow key={e.id}>
          <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge> {e.question} <span className="muted small">{e.row_count} rows</span>
          {e.failures.map((f: string, i: number) => <div key={i} className="small err-text">{f}</div>)}
        </ListRow>
      ))}
    </div>
  );
}

function DraftCode({ ds }: { ds: any }) {
  const {edit,proposed} = useApp();
  const initial=JSON.stringify(ds,null,2);
  const [text,setText]=useState(initial), [error,setError]=useState("");
  return <form className="stack" onSubmit={async event=>{
    event.preventDefault(); setError("");
    try {
      const body=JSON.parse(text);
      if(body.id!==ds.id) throw Error("Keep the dataset identifier when editing this definition.");
      await edit("dataset",ds.id,body);
    } catch(e:any){setError(e.message);}
  }}><Field>Dataset definition (JSON)<textarea className="code" rows={16} value={text} onChange={e=>setText(e.target.value)}/></Field>
    {error && <p role="alert">{error}</p>}
    <Button type="submit" variant="primary" disabled={!proposed && text===initial}>{proposed || "Save to change set"}</Button>
  </form>;
}

function Code({ ds }: { ds: any }) {
  const { csId, setCsId, toast, refreshAll, go } = useApp();
  const [format, setFormat] = useState("yaml");
  const [notice, setNotice] = useState<any>(null);
  // A validation error points at a key path; the same thing can be fixed in the matching tab.
  const fixTab = (path: string = "") => {
    const head = path.split(".")[0];
    return head === "fields" ? "Fields" : head === "relationships" ? "Relationships"
      : ["row_meaning", "identity", "population", "source", "label", "description"].includes(head) ? "Overview" : null;
  };
  const [text, setText] = useState("");
  const [orig, setOrig] = useState("");
  const [errors, setErrors] = useState<any[]>([]);
  useEffect(() => {
    api.get(`/api/yaml/dataset/${ds.id}${qs({ cs: csId, format })}`).then((r) => {
      setText(r.text);
      setOrig(r.text);
    });
  }, [ds.id, csId, format, JSON.stringify(ds)]);
  const save = async () => {
    setErrors([]);
    try {
      const res = await api.put("/api/yaml", { cs_id: csId, text, filename: `${ds.id}.${format}` });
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
              {fixTab(e.path) && <> — <Link path={`datasets/${ds.id}?tab=${fixTab(e.path)}`}>fix in the {fixTab(e.path)} tab</Link></>}
            </li>
          ))}
        </ul>
      )}
      {notice && (
        <Card as="div" className="small">
          {notice.conflicts.length > 0 && <div><Badge kind="err">{notice.conflicts.length} conflict(s)</Badge> Someone changed the same attribute since this text was loaded. Choose between the two versions in the review.</div>}
          {notice.renames.map((r: any) => (
            <div key={r.ref}><Badge kind="warn">probable rename</Badge> {r.kind} id <span className="mono">{r.from}</span> → <span className="mono">{r.to}</span>: in a file this is a delete plus an add. Confirm the rename in the review to update {r.dangling.length} reference(s).</div>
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
