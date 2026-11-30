import { Alert, Button, Field, SaveBar, Toolbar } from "../ui";
import { useState, type FormEvent } from "react";
import { useApp } from "../state";
import { pretty } from "./shared";
import { datasetsOf, fieldColumn, refOf } from "../model";

function catalogFields(model: any, domain: string) {
  return Object.values<any>(model.elements.dataset || {}).filter(ds => ds.domain === domain)
    .flatMap(ds => ds.fields.filter((f: any) => fieldColumn(f)).map((f: any) => ({
      ref: "dataset:"+ds.name+"/fields/"+f.name, label: ds.label+" › "+f.label, dataset:ds.name, field:f.name
    })));
}

function RuleFields({contract, set, domain}: {contract:any; set:(value:any)=>void; domain:string}) {
  const {model} = useApp();
  const fields = catalogFields(model,domain);
  const [structured,setStructured] = useState(JSON.stringify(contract,null,2));
  const [error,setError] = useState("");
  if (!["count_non_null","value_set"].includes(contract.kind)) {
    return <Field>Executable {pretty(contract.kind).toLowerCase()} definition<textarea rows={10} className="mono" value={structured}
      onChange={e=>{
        const text=e.target.value; setStructured(text);
        try { const next=JSON.parse(text); if (next.kind!==contract.kind) throw Error("Keep the rule type.");
          set(next); setError(""); e.target.setCustomValidity("");
        } catch {setError("Enter a complete definition of the same rule type."); e.target.setCustomValidity("Invalid rule definition");}
      }}/>{error && <small role="alert">{error}</small>}</Field>;
  }
  const metric = contract.kind === "count_non_null";
  const field = contract.field;
  const filters = Object.values<any>(model.elements.rule).filter(r=>r.domain===domain &&
    r.contract.kind==="value_set" && r.contract.field.dataset===field.dataset);
  const member = (index:number, patch:any) => set({...contract,
    members:contract.members.map((v:any,i:number)=>i===index?{...v,...patch}:v)});
  return <><Field>{metric ? "Counted field" : "Filtered field"}<select required
    value={field.field ? "dataset:"+field.dataset+"/fields/"+field.field : ""}
    onChange={e=>{
      const f=fields.find(f=>f.ref===e.target.value);
      if(f) set({...contract,field:{dataset:f.dataset,field:f.field},...(metric && f.dataset!==field.dataset && {population:[]})});
    }}><option value="">Choose a source field…</option>{fields.map(f=><option key={f.ref} value={f.ref}>{f.label}</option>)}</select></Field>
    {metric ? <><small>Each matching row with a non-null value counts once. Repeated values count separately.</small>
      <fieldset><legend>Metric filters</legend>{filters.length ? filters.map(r=>{
        const ref="rule:"+r.id;
        return <label className="check" key={ref}><input type="checkbox" checked={contract.population.includes(ref)}
          onChange={e=>set({...contract,population:e.target.checked?[...contract.population,ref]:contract.population.filter(v=>v!==ref)})}/>{r.label}</label>;
      }) : <small>No filters on this dataset.</small>}</fieldset></> :
    <><Field>Comparison<select value={contract.operator} onChange={e=>set({...contract,operator:e.target.value,
      members:e.target.value==="equals"?contract.members.slice(0,1):contract.members})}>
      <option value="in">In list</option><option value="equals">Equals</option></select></Field>
      {contract.members.map((v,i)=><Toolbar key={i} >
        <Field>Source value {i+1}<input required value={v.text} onChange={e=>member(i,{text:e.target.value})}/></Field>
        <Field>Literal type<select value={v.string?"text":"number"} onChange={e=>member(i,{string:e.target.value==="text"})}>
          <option value="text">Text</option><option value="number">Number</option></select></Field>
        {contract.members.length>1 && <Button variant="text" type="button" onClick={()=>set({...contract,members:contract.members.filter((_,n)=>i!==n)})}>Remove</Button>}
      </Toolbar>)}
      {contract.operator==="in" && <Button type="button" onClick={()=>set({...contract,members:[...contract.members,{text:"",string:true}]})}>Add value</Button>}</>}
  </>;
}

export function DefinitionForm({kind, initial, create, stageLabel, save, analyze}: {
  kind:string; initial:any; create:boolean; stageLabel?:string; save:(body:any)=>Promise<void>; analyze:(body:any)=>Promise<void>
}) {
  const {model, status} = useApp();
  const [d,set] = useState(initial), [error,setError] = useState(""), [busy,setBusy] = useState(false);
  const patch = (v:any) => set({...d,...v});
  const query = kind==="reference_query";
  const changedInput = query && (create || d.sql!==initial.sql || d.dialect!==initial.dialect || d.question!==initial.question ||
    (!initial.definition && !!d.definition?.scope));
  const submit = async(e:FormEvent) => {
    e.preventDefault(); setError(""); setBusy(true);
    try { if(changedInput) await analyze(d); else await save(d); }
    catch(e:any){setError(e.message);} finally{setBusy(false);}
  };
  const bindings = [
    ...datasetsOf(model, d.domain).flatMap(ds=>[
      {ref:refOf(model, ds.name),label:ds.label}, ...ds.fields.map((f: any)=>({ref:refOf(model, ds.name, f.name),label:ds.label+" › "+f.label}))]),
    ...Object.values<any>(model.elements.relationship || {}).filter(r=>r.domain===d.domain).map(r=>({ref:"relationship:"+r.name,label:r.label})),
    ...Object.values<any>(model.elements.rule).filter(r=>r.domain===d.domain).map(r=>({ref:"rule:"+r.id,label:r.label}))
  ];
  // Historical bindings can refer to any supported object. Keep them visible while editing.
  for(const ref of d.bindings || []) if(!bindings.some(b=>b.ref===ref)) bindings.push({ref,label:ref});
  return <form className="stack" onSubmit={submit}><fieldset className="stack" disabled={busy}>
    {query ? <><Field>Business question<input required value={d.question} onChange={e=>patch({question:e.target.value})}/></Field>
      <Toolbar><small>Source · {d.definition?.connection || status.profile}</small>
        <Field>Dialect<select value={d.dialect} onChange={e=>patch({dialect:e.target.value})}>
          <option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></Field></Toolbar>
      <Field>SQL<textarea required rows={7} spellCheck={false} className="mono" value={d.sql} onChange={e=>patch({sql:e.target.value})}/></Field>
      <Field>Reporting scope<input value={d.definition?.scope || ""} onChange={e=>patch({definition:{...d.definition,scope:e.target.value}})}/></Field>
    </> : <><Field>Name<input required value={d.label} onChange={e=>patch({label:e.target.value})}/></Field>
      <Field>Business description<textarea required={kind==="concept"} value={d.description} onChange={e=>patch({description:e.target.value})}/></Field></>}
    {kind==="concept" && <><Field>Category<select value={d.category} onChange={e=>patch({category:e.target.value})}>
      <option value="concept">Concept</option><option value="property">Property</option></select></Field>
      <Field>Catalog bindings<select required multiple size={6} value={d.bindings} onChange={e=>patch({bindings:Array.from(e.target.selectedOptions,o=>o.value)})}>
        {bindings.map(b=><option key={b.ref} value={b.ref}>{b.label}</option>)}</select></Field></>}
    {kind==="rule" && <><Field>Reporting scope<input value={d.reporting_scope} onChange={e=>patch({reporting_scope:e.target.value})}/></Field>
      <RuleFields contract={d.contract} set={contract=>patch({contract})} domain={d.domain}/></>}
    {error && <Alert tone="danger" role="alert">{error}</Alert>}
    <SaveBar><Button type="submit" variant="primary" disabled={busy || (!stageLabel && JSON.stringify(d)===JSON.stringify(initial))}>
      {changedInput ? "Analyze new query input" : stageLabel || "Save to change set"}</Button></SaveBar>
  </fieldset></form>;
}
