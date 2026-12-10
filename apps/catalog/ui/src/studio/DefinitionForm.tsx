import { Alert, Button, DataTable, Disclosure, Field, IconButton, SaveBar, Toolbar } from "../ui";
import { X } from "../ui/icons";
import { useId, useState, type FormEvent } from "react";
import { useApp } from "../state";
import { DATATYPES, withSynonyms } from "../model";
import { ModelPicker, nameOption } from "../ModelPicker";
import { Tokens } from "../ui/Tokens";
import { AiContextField, refLabel } from "../components";

const lines = (text: string) => text.split("\n").map(x => x.trim()).filter(Boolean);

/** An Ossie metric: an aggregate expression over the fields of one dataset. */
function MetricFields({ d, patch }: { d: any; patch: (v: any) => void }) {
  const { model } = useApp();
  const hintId = useId();
  const expression = d.expression?.sql ?? d.expression?.dialects?.[0]?.expression ?? "";
  return <>
    <div className="field"><span className="field-label">Measured over</span>
      <ModelPicker label="Measured over" describedBy={hintId} kinds="dataset" domain={d.domain} option={nameOption}
        empty="(name it in the expression as dataset.field)" chosenLabel={name => model.elements.dataset?.[name]?.label || name}
        value={d.dataset || ""} onChange={(dataset: string) => patch({ dataset: dataset || null })} />
      <small id={hintId} className="muted">The dataset whose rows the metric aggregates.</small></div>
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
  const { status } = useApp();
  const setParam = (i: number, v: any) => patch({ parameters: d.parameters.map((p: any, j: number) => j === i ? { ...p, ...v } : p) });
  return <>
    <Field>Label<input maxLength={180} value={d.label || ""} placeholder="A short name" onChange={e => patch({ label: e.target.value })} /></Field>
    <Field>Business question<input required value={d.question} onChange={e => patch({ question: e.target.value })} /></Field>
    <Field label="Other wordings (one per line)" hint="Approved alternative wordings of the same question.">
      {hintId => <textarea aria-describedby={hintId} rows={2} value={(d.questions || []).join("\n")} onChange={e => patch({ questions: lines(e.target.value) })} />}
    </Field>
    <Field label="Description" hint="What the answer means, for people reading it.">
      {hintId => <textarea aria-describedby={hintId} rows={2} maxLength={2000} value={d.description || ""} onChange={e => patch({ description: e.target.value })} />}
    </Field>
    <AiContextField body={d} onChange={b => patch({ ai_context: b.ai_context })}
      hint="Guidance agents read when they choose and explain this query. Label, description and AI context can change without a new approval." />
    <Toolbar><small>Source · {d.connection || status.connection}</small>
      <Field>Dialect<select value={d.dialect} onChange={e => patch({ dialect: e.target.value })}>
        <option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></Field>
      <Field>Status<select value={d.status} onChange={e => patch({ status: e.target.value })}>
        {["draft", "evidence", "verified", "retired"].map(v => <option key={v} value={v}>{v}</option>)}</select></Field></Toolbar>
    <Field label="SQL" hint="Runs as written. Write :name where a declared parameter supplies a value.">
      {hintId => <textarea aria-describedby={hintId} required rows={7} spellCheck={false} className="mono" value={d.sql} onChange={e => patch({ sql: e.target.value })} />}
    </Field>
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
  return <form className="stack" onSubmit={submit}><fieldset className="stack" disabled={busy}>
    {query ? <VerifiedQueryFields d={d} patch={patch}/> : <><Field>Name<input required value={d.label} onChange={e=>patch({label:e.target.value})}/></Field>
      <Field>Business description<textarea required={kind==="concept"} value={d.description} onChange={e=>patch({description:e.target.value})}/></Field>
      <div className="field"><span className="field-label">Synonyms</span>
        <Tokens label="Synonyms" free values={d.ai_context?.synonyms || []} placeholder="add a word people use" onChange={v=>set(withSynonyms(d, v))}/></div></>}
    {kind==="concept" && <><Field>Category<select value={d.category} onChange={e=>patch({category:e.target.value})}>
      <option value="concept">Concept</option><option value="property">Property</option></select></Field>
      {/* The domain's datasets, fields, relationships and metrics, found by name. Bindings already chosen stay listed. */}
      <div className="field"><span className="field-label">Catalog bindings</span>
        <ModelPicker label="Catalog bindings" multiple required value={d.bindings || []} onChange={(bindings: string[])=>patch({bindings})}
          kinds="dataset,field,relationship,metric" domain={d.domain} chosenLabel={ref=>refLabel(model, ref)}/></div></>}
    {kind==="metric" && <MetricFields d={d} patch={patch}/>}
    {error && <Alert tone="danger" role="alert">{error}</Alert>}
    <SaveBar className={!stageLabel && !changedInput && JSON.stringify(d)===JSON.stringify(initial) ? "clean" : undefined}>
      <Button type="submit" variant="primary" disabled={busy || (!stageLabel && JSON.stringify(d)===JSON.stringify(initial))}>
      {changedInput ? "Analyze new query input" : stageLabel || "Save to change set"}</Button></SaveBar>
  </fieldset></form>;
}
