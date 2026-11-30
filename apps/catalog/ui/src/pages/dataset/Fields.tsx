import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Button, EmptyState, Field, Link, LoadState, Tabs } from "../../ui";
import { Tokens } from "../../ui/Tokens";
import { CodeEditor } from "../../ui/CodeEditor";
import { useDialogs } from "../../ui/Dialog";
import { api, qs } from "../../api";
import { useApp, useLoad } from "../../state";
import { CertBadges } from "../../components";
import { columnExpression, DATATYPES, expressionText, fieldColumn, freeName, mappingGroups, slug, synonymsOf, TIME_TYPES, withSynonyms } from "../../model";
import { CreateMappingButton, MappedValues, useCreateMapping, useProfile } from "./mappings";
import { count, type TabProps } from "./shared";

const VIEW_KEY = "dataset.fieldsView";
const readView = () => { try { return localStorage.getItem(VIEW_KEY) === "Technical" ? "Technical" : "Business"; } catch { return "Business"; } };

/** Fields as a calm list; the selected field's definition, data and value mapping beside it. */
export function Fields({ ds, d, setD, kind, dirty, focus }: TabProps & { focus?: string }) {
  const { csId } = useApp();
  const [view, setViewState] = useState<string>(readView);
  const setView = (v: string) => { setViewState(v); try { localStorage.setItem(VIEW_KEY, v); } catch { /* per-viewer convenience only */ } };
  const focused = focus?.startsWith("fields/") ? focus.slice(7) : undefined;
  const [selected, setSelected] = useState<string | undefined>(focused);
  const [find, setFind] = useState("");
  useEffect(() => { if (focused) setSelected(focused); }, [focused]);
  const list = useRef<HTMLUListElement>(null);
  const index = Math.max(0, d.fields.findIndex((f: any) => f.name === selected));
  const field = d.fields[index];
  const needle = find.trim().toLowerCase();
  const shown = d.fields.filter((f: any) => !needle || [f.label, f.name, f.description].some(t => t?.toLowerCase().includes(needle)));

  const [tables] = useLoad(() => kind === "dataset" ? api.get(`/api/technical/tables${qs({ cs: csId })}`) : Promise.resolve([]), [csId, kind]);
  const tableName = kind === "dataset" ? ds.source.split(".").pop() : null;
  const table = (tables || []).find((t: any) => t.name === tableName);
  const used = new Set(d.fields.map((f: any) => fieldColumn(f)));
  const unused = (table?.columns || []).filter((c: any) => !used.has(c.name));
  const taken = (name: string) => d.fields.some((f: any) => f.name === name);

  const setField = (name: string, patch: any) =>
    setD((cur: any) => ({ ...cur, fields: cur.fields.map((f: any) => (f.name === name ? { ...f, ...patch } : f)) }));
  const addField = (f: any) => { setD((cur: any) => ({ ...cur, fields: [...cur.fields, f] })); setSelected(f.name); };
  const addColumn = (col: string) => {
    if (!col) return;
    const dt = table?.columns.find((c: any) => c.name === col)?.datatype;
    addField({ name: freeName(slug(col), taken), label: col.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()),
      description: "", expression: columnExpression(col), ...(dt && { datatype: dt }) });
  };
  const remove = (name: string) => {
    const next = d.fields.filter((f: any) => f.name !== name);
    setD({ ...d, fields: next, primary_key: d.primary_key.filter((k: string) => k !== name),
      settings: { ...d.settings, default_columns: d.settings.default_columns.filter((c: string) => c !== name) } });
    setSelected(next[Math.min(index, next.length - 1)]?.name);
  };
  const onListKey = (event: KeyboardEvent) => {
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    const at = shown.findIndex((f: any) => f.name === field?.name);
    const next = shown[Math.min(shown.length - 1, Math.max(0, at + (event.key === "ArrowDown" ? 1 : -1)))];
    if (!next) return;
    setSelected(next.name);
    document.getElementById("catalog-fields/" + next.name)?.focus();
  };

  return (
    <div className="field-browser">
      <div className="field-list-pane">
        <div className="row between wrap gap">
          <input type="search" className="grow field-find" aria-label="Find a field" placeholder={`Find among ${count(d.fields.length, "field")}`}
            value={find} onChange={e => setFind(e.target.value)} />
          <Tabs label="Field details" tabs={["Business", "Technical"]} active={view} onChange={setView} />
        </div>
        {!d.fields.length ? <EmptyState>No fields yet. Add one from the source below.</EmptyState> :
          <ul className="field-list" aria-label="Fields" ref={list} onKeyDown={onListKey}>
            {shown.map((f: any) => {
              const calculated = fieldColumn(f) === null;
              return <li key={f.name}>
                <button type="button" id={"catalog-fields/" + f.name} className="field-row" aria-current={f.name === field?.name ? "true" : undefined}
                  onClick={() => setSelected(f.name)}>
                  <span className="field-row-head">
                    <span className="field-row-label">{f.label}</span>
                    <span className="markers">
                      {d.primary_key.includes(f.name) && <span className="marker key" title="Part of the key">key</span>}
                      {f.value_mapping && <span className="marker" title="Codes have business labels">values</span>}
                      {f.dimension?.is_time && <span className="marker" title="A time dimension">time</span>}
                      {calculated && <span className="marker" title="Calculated by an expression">ƒ</span>}
                    </span>
                  </span>
                  {view === "Technical"
                    ? <span className="field-row-sub mono">{f.name} · {f.datatype || "no type"} · {calculated ? "expression" : fieldColumn(f)}</span>
                    : <span className={f.description ? "field-row-sub" : "field-row-sub empty"}>{f.description || "No description yet"}</span>}
                </button>
              </li>;
            })}
            {!shown.length && <li className="muted small field-none">No field matches “{find}”.</li>}
          </ul>}
        <div className="row gap wrap field-add">
          {tableName && unused.length > 0 && <select aria-label="Add a source column" value="" onChange={(e) => addColumn(e.target.value)}>
            <option value="">+ Field from {tableName}…</option>
            {unused.map((c: any) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}
          </select>}
          <Button variant="text" onClick={() => addField({ name: freeName("calculated", taken), label: "New calculated field", description: "",
            expression: { sql: "CASE WHEN COL = 'x' THEN 'X' END" } })}>+ Calculated field</Button>
        </div>
      </div>
      {field ? <FieldPanel key={field.name} ds={ds} d={d} setD={setD} kind={kind} field={field} dirty={dirty}
        setField={patch => setField(field.name, patch)} remove={() => remove(field.name)} />
        : <EmptyState className="field-panel">Select a field to see its definition and values.</EmptyState>}
    </div>
  );
}

function FieldPanel({ ds, d, setD, kind, field, dirty, setField, remove }: Omit<TabProps, "set" | "issues"> & {
  field: any; setField: (patch: any) => void; remove: () => void;
}) {
  const { model, csId, setCsId, toast, refreshAll, proposed, routePath } = useApp();
  const { prompt } = useDialogs();
  const { profile, error } = useProfile(kind, d, field);
  const { create, busy } = useCreateMapping(kind, d, setD);
  const calculated = fieldColumn(field) === null;
  const saved = ds.fields.some((f: any) => f.name === field.name);
  const mapping = model.elements.value_mapping?.[field.value_mapping];
  const mappings = Object.values<any>(model.elements.value_mapping || {});
  const ours = mappings.filter(m => m.domain === d.domain), others = mappings.filter(m => m.domain !== d.domain);
  const labelOf = (value: any) => mappingGroups(mapping).find(([, codes]) => codes.map(String).includes(String(value)))?.[0];

  const setExpression = (text: string) => {
    const e = field.expression;
    setField({ expression: e.sql !== undefined || !e.dialects?.length ? { ...e, sql: text }
      : { ...e, dialects: e.dialects.map((v: any, j: number) => (j === 0 ? { ...v, expression: text } : v)) } });
  };
  // Names are stable: changing one is an explicit rename that updates every reference in the same change set.
  const rename = async () => {
    const newId = await prompt({ title: `Rename field “${field.label}”`, label: "New field name", initial: field.name, action: "Rename",
      message: "References in the key, answer columns, relationships, metrics, tests and the identifier default are updated in the same change set." });
    if (!newId || newId === field.name) return;
    try {
      const r = await api.post("/api/rename", { cs_id: csId, ref: `${kind}:${ds.name}/fields/${field.name}`, new_id: newId });
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Renamed ${field.name} → ${newId}: ${r.proposals.length} element(s) updated in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };

  return (
    <section className="field-panel" aria-label={`Field ${field.label}`}>
      <header className="field-panel-head">
        <div>
          <h2>{field.label}</h2>
          <span className="mono small muted">{field.name}</span>
        </div>
        {saved && <CertBadges refKey={`${kind}:${ds.name}/fields/${field.name}`} />}
      </header>

      <div className="panel-section">
        <Field>Label<input value={field.label} onChange={(e) => setField({ label: e.target.value })} /></Field>
        <Field>Business description<textarea rows={2} value={field.description} onChange={(e) => setField({ description: e.target.value })} /></Field>
        <div className="field">
          <span className="field-label">Synonyms</span>
          <Tokens label={`Synonyms for ${field.label}`} free values={synonymsOf(field)} placeholder="add a word people use"
            onChange={synonyms => setField(withSynonyms(field, synonyms))} />
        </div>
      </div>

      <div className="panel-section">
        <h3>Value mapping</h3>
        {field.value_mapping ? <>
          <div className="row between wrap gap">
            <span className="small">Codes shown as <Link path={routePath(`values/${field.value_mapping}`)}>{mapping?.label || field.value_mapping}</Link></span>
            <Button variant="text" onClick={() => setField({ value_mapping: null })}>Detach</Button>
          </div>
          <MappedValues field={field} profile={profile} error={error} />
        </> : <>
          <small className="muted">Show stored codes (like 7011) to people and agents as business labels (Terminated).</small>
          <div className="row gap wrap">
            <CreateMappingButton field={field} busy={busy} onCreate={() => create(field, profile)} />
            {mappings.length > 0 && <select aria-label="Use an existing value mapping" value="" onChange={e => e.target.value && setField({ value_mapping: e.target.value })}>
              <option value="">or use an existing one…</option>
              <optgroup label="This domain">{ours.map(m => <option key={m.name} value={m.name}>{m.label}</option>)}</optgroup>
              {others.length > 0 && <optgroup label="Other domains">{others.map(m => <option key={m.name} value={m.name}>{m.label}</option>)}</optgroup>}
            </select>}
          </div>
        </>}
      </div>

      <div className="panel-section">
        <h3>In the data</h3>
        {profile ? <>
          <p className="small muted">{count(profile.rows, "row")} · {count(profile.distinct, "distinct value")} · {count(profile.nulls, "empty", "empty")}</p>
          <ul className="value-list" aria-label={`Most common values of ${field.label}`}>
            {profile.top_values.slice(0, 12).map(v => <li key={String(v.value)}>
              <span className={v.value === null ? "muted" : "mono"}>{v.value === null ? "empty" : String(v.value)}</span>
              {labelOf(v.value) && <span className="value-label">{labelOf(v.value)}</span>}
              <span className="muted">{v.count.toLocaleString()}</span>
            </li>)}
          </ul>
          {profile.distinct > 12 && <small className="muted">and {count(profile.distinct - 12, "more value")}</small>}
        </> : error ? <p className="small muted">Values could not be read: {error}</p> : <LoadState label="Reading values…" />}
      </div>

      <div className="panel-section">
        <h3>Technical</h3>
        <div className="field-pair">
          <Field>Data type<select value={field.datatype || ""} onChange={(e) => {
            const datatype = e.target.value || null;
            setField({ datatype, ...(TIME_TYPES.includes(datatype || "") && !field.dimension && { dimension: { is_time: true } }) });
          }}>
            <option value="">—</option>
            {DATATYPES.map((t) => <option key={t} value={t}>{t}</option>)}
          </select></Field>
          <label className="check"><input type="checkbox" checked={!!field.dimension?.is_time}
            onChange={e => setField({ dimension: e.target.checked ? { ...(field.dimension || {}), is_time: true } : null })} /> Time dimension</label>
        </div>
        {calculated
          ? <><CodeEditor label="Expression" language="sql" minLines={4} value={expressionText(field.expression)} onChange={setExpression} />
            <small className="muted">{field.expression.sql !== undefined ? "Apache Ossie SQL over source columns." : `${field.expression.dialects?.[0]?.dialect} expression, used as written.`}</small></>
          : <Field label="Source column" hint="Write an expression instead to calculate the field.">
            {hintId => <input aria-describedby={hintId} className="mono" value={field.expression.sql} onChange={(e) => setExpression(e.target.value)} />}
          </Field>}
      </div>

      <footer className="row gap wrap field-panel-foot">
        {saved && <Button size="small" disabled={dirty || !!proposed} title={dirty ? "Save or discard your edits first" : "Rename and update every reference"}
          onClick={rename}>Rename…</Button>}
        <Button size="small" variant="text" className="danger-text" onClick={remove}>Remove field</Button>
      </footer>
    </section>
  );
}
