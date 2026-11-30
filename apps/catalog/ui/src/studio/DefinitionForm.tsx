import { Alert, Button, DataTable, Disclosure, Field, IconButton, SaveBar, Toolbar } from "../ui";
import { X } from "../ui/icons";
import { useState, type FormEvent } from "react";
import { useApp } from "../state";
import { datasetsOf, refOf } from "../model";
import { qs } from "../api";
import { offerBaseQuery } from "./handoff";

const DATATYPES = ["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz", "Opaque"];
const lines = (text: string) => text.split("\n").map(x => x.trim()).filter(Boolean);
const list = (text: string) => text.split(",").map(x => x.trim()).filter(Boolean);

function withSynonyms(body: any, text: string) {
  const synonyms = list(text);
  const ai = { ...(body.ai_context || {}), synonyms };
  return { ...body, ai_context: synonyms.length || ai.instructions || ai.examples?.length ? ai : null };
}

/** An Ossie metric: an aggregate expression over the fields of one dataset or base query. */
function MetricFields({ d, patch }: { d: any; patch: (v: any) => void }) {
  const { model } = useApp();
  const homes = datasetsOf(model, d.domain);
  const expression = d.expression?.sql ?? d.expression?.dialects?.[0]?.expression ?? "";
  return <>
    <Field label="Measured over" hint="The dataset or base query whose rows the metric aggregates.">
      {hintId => <select aria-label="Measured over" aria-describedby={hintId} value={d.dataset || ""} onChange={e => patch({ dataset: e.target.value || null })}>
        <option value="">(name it in the expression as dataset.field)</option>
        {homes.map(ds => <option key={ds.name} value={ds.name}>{ds.label}</option>)}
      </select>}
    </Field>
    <Field label="Expression" hint={"Apache Ossie SQL, e.g. COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A'). "
      + "Use field names, not source columns."}>
      {hintId => <textarea aria-label="Expression" aria-describedby={hintId} required rows={4} spellCheck={false} className="mono" value={expression}
        onChange={e => patch({ expression: d.expression?.sql !== undefined || !d.expression?.dialects?.length
          ? { ...(d.expression || {}), sql: e.target.value }
          : { ...d.expression, dialects: d.expression.dialects.map((v: any, i: number) => i === 0 ? { ...v, expression: e.target.value } : v) } })} />}
    </Field>
    <Field label="Data type">
      <select value={d.datatype || ""} onChange={e => patch({ datatype: e.target.value || null })}>
        <option value="">—</option>{DATATYPES.map(t => <option key={t} value={t}>{t}</option>)}
      </select>
    </Field>
  </>;
}

/** A verified query: a vetted question and the SQL that answers it, run as written. */
function VerifiedQueryFields({ d, patch }: { d: any; patch: (v: any) => void }) {
  const { status, go, csId } = useApp();
  // The same SQL as a base query lets agents choose their own filters instead of only the declared parameters.
  const asBaseQuery = () => {
    offerBaseQuery({ sql: d.sql, dialect: d.dialect, parameters: d.parameters, from: `the verified query “${d.question}”` });
    go("studio/create" + qs({ type: "base_query", cs: csId }));
  };
  const setParam = (i: number, v: any) => patch({ parameters: d.parameters.map((p: any, j: number) => j === i ? { ...p, ...v } : p) });
  return <>
    <Field>Business question<input required value={d.question} onChange={e => patch({ question: e.target.value })} /></Field>
    <Field label="Other wordings (one per line)" hint="Approved alternative wordings of the same question.">
      {hintId => <textarea aria-describedby={hintId} rows={2} value={(d.questions || []).join("\n")} onChange={e => patch({ questions: lines(e.target.value) })} />}
    </Field>
    <Toolbar><small>Source · {d.connection || status.connection}</small>
      <Field>Dialect<select value={d.dialect} onChange={e => patch({ dialect: e.target.value })}>
        <option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></Field>
      <Field>Status<select value={d.status} onChange={e => patch({ status: e.target.value })}>
        {["draft", "evidence", "verified", "retired"].map(v => <option key={v} value={v}>{v}</option>)}</select></Field></Toolbar>
    <Field label="SQL" hint="Runs as written. Write :name where a declared parameter supplies a value.">
      {hintId => <textarea aria-describedby={hintId} required rows={7} spellCheck={false} className="mono" value={d.sql} onChange={e => patch({ sql: e.target.value })} />}
    </Field>
    <p className="small">Should agents filter these rows their own way?{" "}
      <Button variant="text" disabled={!d.sql.trim()} onClick={asBaseQuery}>Save as base query</Button></p>
    <div>
      <b>Parameters</b>
      {d.parameters?.length > 0 && <DataTable editable dense>
        <thead><tr><th>Name</th><th>Data type</th><th>Reviewed value</th><th>Field</th><th /></tr></thead>
        <tbody>{d.parameters.map((p: any, i: number) => <tr key={i}>
          <td><input aria-label="Parameter name" className="mono" value={p.name} onChange={e => setParam(i, { name: e.target.value })} /></td>
          <td><select aria-label="Parameter data type" value={p.datatype} onChange={e => setParam(i, { datatype: e.target.value })}>
            {DATATYPES.map(t => <option key={t} value={t}>{t}</option>)}</select></td>
          <td><input aria-label="Reviewed value" value={p.default ?? ""} onChange={e => setParam(i, { default: p.datatype === "Integer" && /^-?\d+$/.test(e.target.value) ? Number(e.target.value) : e.target.value })} /></td>
          <td><input aria-label="Filtered field" className="mono" placeholder="dataset.field" value={p.field || ""} onChange={e => setParam(i, { field: e.target.value || null })} /></td>
          <td><IconButton label="Remove parameter" variant="text" size="small" onClick={() => patch({ parameters: d.parameters.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton></td>
        </tr>)}</tbody>
      </DataTable>}
      <Button variant="text" onClick={() => patch({ parameters: [...(d.parameters || []), { name: "value", datatype: "String", default: null, field: null }] })}>+ Add parameter</Button>
    </div>
    <Field>Reporting scope<input value={d.scope || ""} onChange={e => patch({ scope: e.target.value })} /></Field>
    {d.semantic_query && <Disclosure title="Semantic query (compiled from the catalog during validation)">
      <pre className="code-block">{JSON.stringify(d.semantic_query, null, 2)}</pre></Disclosure>}
  </>;
}

export function DefinitionForm({kind, initial, create, stageLabel, save, analyze}: {
  kind:string; initial:any; create:boolean; stageLabel?:string; save:(body:any)=>Promise<void>; analyze:(body:any)=>Promise<void>
}) {
  const {model} = useApp();
  const [d,set] = useState(initial), [error,setError] = useState(""), [busy,setBusy] = useState(false);
  const patch = (v:any) => set({...d,...v});
  const query = kind==="verified_query";
  // New or changed reviewed SQL goes through Knowledge Studio analysis and validation.
  const changedInput = query && (create || d.sql!==initial.sql || d.dialect!==initial.dialect || d.question!==initial.question);
  const submit = async(e:FormEvent) => {
    e.preventDefault(); setError(""); setBusy(true);
    try { if(changedInput) await analyze(d); else await save(d); }
    catch(e:any){setError(e.message);} finally{setBusy(false);}
  };
  const bindings = [
    ...datasetsOf(model, d.domain).flatMap(ds=>[
      {ref:refOf(model, ds.name),label:ds.label}, ...ds.fields.map((f: any)=>({ref:refOf(model, ds.name, f.name),label:ds.label+" › "+f.label}))]),
    ...Object.values<any>(model.elements.relationship || {}).filter(r=>r.domain===d.domain).map(r=>({ref:"relationship:"+r.name,label:r.label})),
    ...Object.values<any>(model.elements.metric || {}).filter(r=>r.domain===d.domain).map(r=>({ref:"metric:"+r.name,label:r.label})),
  ];
  // Historical bindings can refer to any supported object. Keep them visible while editing.
  for(const ref of d.bindings || []) if(!bindings.some(b=>b.ref===ref)) bindings.push({ref,label:ref});
  return <form className="stack" onSubmit={submit}><fieldset className="stack" disabled={busy}>
    {query ? <VerifiedQueryFields d={d} patch={patch}/> : <><Field>Name<input required value={d.label} onChange={e=>patch({label:e.target.value})}/></Field>
      <Field>Business description<textarea required={kind==="concept"} value={d.description} onChange={e=>patch({description:e.target.value})}/></Field>
      <Field>Synonyms<input value={(d.ai_context?.synonyms || []).join(", ")} onChange={e=>set(withSynonyms(d, e.target.value))}/></Field></>}
    {kind==="concept" && <><Field>Category<select value={d.category} onChange={e=>patch({category:e.target.value})}>
      <option value="concept">Concept</option><option value="property">Property</option></select></Field>
      <Field>Catalog bindings<select required multiple size={6} value={d.bindings} onChange={e=>patch({bindings:Array.from(e.target.selectedOptions,o=>o.value)})}>
        {bindings.map(b=><option key={b.ref} value={b.ref}>{b.label}</option>)}</select></Field></>}
    {kind==="metric" && <MetricFields d={d} patch={patch}/>}
    {error && <Alert tone="danger" role="alert">{error}</Alert>}
    <SaveBar><Button type="submit" variant="primary" disabled={busy || (!stageLabel && JSON.stringify(d)===JSON.stringify(initial))}>
      {changedInput ? "Analyze new query input" : stageLabel || "Save to change set"}</Button></SaveBar>
  </fieldset></form>;
}
