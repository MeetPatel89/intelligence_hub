import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { Button, EmptyState, Field, Link, LoadState, Tabs } from "../../ui";
import { Tokens } from "../../ui/Tokens";
import { CodeEditor } from "../../ui/CodeEditor";
import { useDialogs } from "../../ui/Dialog";
import { api } from "../../api";
import { useApp, useWhole } from "../../state";
import { ModelPicker, nameOption } from "../../ModelPicker";
import { AiContextField, CertBadges } from "../../components";
import { columnExpression, datasetOf, DATATYPES, expressionText, fieldColumn, freeName, isLookup, lookupEnd, lookupProblem, mappingGroups, slug, synonymsOf, TIME_TYPES, withSynonyms } from "../../model";
import { LookupDialog } from "./LookupDialog";
import { CreateMappingButton, MappedValues, useCreateMapping, useProfile } from "./mappings";
import { columnOf, count, typeOf, type TabProps } from "./shared";
import type { Profile } from "../../valueMappings";
import { MarkReviewed, UnreviewedFilter } from "../../trust";

const VIEW_KEY = "dataset.fieldsView";
const readView = () => { try { return localStorage.getItem(VIEW_KEY) === "Technical" ? "Technical" : "Business"; } catch { return "Business"; } };

/** Fields as a calm list; the selected field's definition, data and value mapping beside it. */
export function Fields({ ds, d, setD, kind, dirty, focus, columns }: TabProps & { focus?: string }) {
  const [view, setViewState] = useState<string>(readView);
  const setView = (v: string) => { setViewState(v); try { localStorage.setItem(VIEW_KEY, v); } catch { /* per-viewer convenience only */ } };
  const focused = focus?.startsWith("fields/") ? focus.slice(7) : undefined;
  const [selected, setSelected] = useState<string | undefined>(focused);
  const [find, setFind] = useState("");
  const { model, nested, route } = useApp();
  // Fields nobody has reviewed: a filter on the list and one action for what it shows, not a mark on every row.
  const fieldRef = (name: string) => `${kind}:${ds.name}/fields/${name}`;
  const unreviewed = (f: any) => nested.certifications[fieldRef(f.name)]?.state === "unreviewed";
  const waiting = d.fields.filter(unreviewed);
  const [only, setOnly] = useState(route.query.get("show") === "unreviewed");
  // The lookup dialog: "new" to add a field, or the name of the lookup field being pointed somewhere else.
  const [lookupFor, setLookupFor] = useState<string | null>(null);
  useEffect(() => { if (focused) setSelected(focused); }, [focused]);
  // Reviewing field by field: with the filter on, the field shown is one that is left, and the next one once it is marked.
  const left = waiting.length;
  useEffect(() => {
    if (only && left && !waiting.some((f: any) => f.name === (selected ?? d.fields[0]?.name))) setSelected(waiting[0].name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [only, left]);
  const list = useRef<HTMLUListElement>(null);
  const index = Math.max(0, d.fields.findIndex((f: any) => f.name === selected));
  const field = d.fields[index];
  const needle = find.trim().toLowerCase();
  const shown = d.fields.filter((f: any) => (!only || unreviewed(f))
    && (!needle || [f.label, f.name, f.description].some(t => t?.toLowerCase().includes(needle))));

  const tableName = kind === "dataset" ? ds.source.split(".").pop() : null;
  const used = new Set(d.fields.map((f: any) => fieldColumn(f)?.toLowerCase()));
  const unused = Object.values(columns || {}).filter(c => !used.has(c.name.toLowerCase()));
  const taken = (name: string) => d.fields.some((f: any) => f.name === name);

  const setField = (name: string, patch: any) =>
    setD((cur: any) => ({ ...cur, fields: cur.fields.map((f: any) => (f.name === name ? { ...f, ...patch } : f)) }));
  const addField = (f: any) => { setD((cur: any) => ({ ...cur, fields: [...cur.fields, f] })); setSelected(f.name); };
  const addColumn = (col: string) => {
    if (!col) return;
    const dt = columns?.[col.toLowerCase()]?.datatype;
    addField({ name: freeName(slug(col), taken), label: col.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()),
      description: "", expression: columnExpression(col),
      ...(dt && { datatype: dt, ...(TIME_TYPES.includes(dt) && { dimension: { is_time: true } }) }) });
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
        {(waiting.length > 0 || only) && <div className="row gap wrap">
          <UnreviewedFilter count={waiting.length} on={only} onChange={setOnly} />
          {only && <MarkReviewed refs={shown.map((f: any) => fieldRef(f.name))} confirm={{ title: "Mark fields as reviewed",
            message: `You are saying that a person has read the ${count(shown.length, "field")} shown and accepts ${shown.length === 1 ? "it" : "them"} as published. ${
              shown.length === 1 ? "It then reads" : "They then read"} as uncertified: certifying is the step after.` }}>
            Mark the {shown.length.toLocaleString()} shown as reviewed…</MarkReviewed>}
        </div>}
        {!d.fields.length ? <EmptyState>No fields yet. Add one from the source below.</EmptyState> :
          <ul className="field-list" aria-label="Fields" ref={list} onKeyDown={onListKey}>
            {shown.map((f: any) => {
              const lookup = isLookup(f);
              const calculated = !lookup && fieldColumn(f) === null;
              const type = typeOf(columns, f);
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
                      {lookup && <span className="marker" title="Read from a related dataset">lookup</span>}
                    </span>
                  </span>
                  {view === "Technical"
                    ? <span className="field-row-sub mono">{f.name} · <span title={type.detected && type.datatype ? "Read from the source column type" : undefined}>
                      {type.datatype || "type not set"}</span> · {lookup ? `from ${lookupEnd(model, d.name, f.lookup) ?? "?"}.${f.lookup.field}`
                        : calculated ? "expression" : fieldColumn(f)}</span>
                    : <span className={f.description ? "field-row-sub" : "field-row-sub empty"}>{f.description || "No description yet"}</span>}
                </button>
              </li>;
            })}
            {!shown.length && <li className="muted small field-none">{only && !needle ? "Every field here has been reviewed."
              : `No ${only ? "unreviewed " : ""}field matches “${find}”.`}</li>}
          </ul>}
        <div className="row gap wrap field-add">
          {tableName && unused.length > 0 && <select aria-label="Add a source column" value="" onChange={(e) => addColumn(e.target.value)}>
            <option value="">+ Field from {tableName}…</option>
            {unused.map(c => <option key={c.name} value={c.name}>{c.name} ({c.datatype || c.type})</option>)}
          </select>}
          <Button variant="text" onClick={() => addField({ name: freeName("calculated", taken), label: "New calculated field", description: "",
            expression: { sql: "CASE WHEN COL = 'x' THEN 'X' END" } })}>+ Calculated field</Button>
          <Button variant="text" onClick={() => setLookupFor("new")}>+ Lookup field</Button>
        </div>
      </div>
      {lookupFor && <LookupDialog d={d} taken={taken} onClose={() => setLookupFor(null)}
        current={lookupFor === "new" ? undefined : d.fields.find((f: any) => f.name === lookupFor)}
        onPick={picked => { if (lookupFor === "new") addField(picked); else setField(lookupFor, picked); setLookupFor(null); }} />}
      {field ? <FieldPanel key={field.name} ds={ds} d={d} setD={setD} kind={kind} field={field} dirty={dirty} columns={columns}
        setField={patch => setField(field.name, patch)} remove={() => remove(field.name)} changeLookup={() => setLookupFor(field.name)} />
        : <EmptyState className="field-panel">Select a field to see its definition and values.</EmptyState>}
    </div>
  );
}

function FieldPanel({ ds, d, setD, kind, field, dirty, setField, remove, changeLookup, columns }: Omit<TabProps, "set" | "issues" | "openDistinct"> & {
  field: any; setField: (patch: any) => void; remove: () => void; changeLookup: () => void;
}) {
  const { model, csId, setCsId, toast, refreshAll, proposed, routePath } = useApp();
  const { prompt } = useDialogs();
  const { profile, error } = useProfile(kind, d, field);
  const { create, busy } = useCreateMapping(kind, d, setD);
  const lookup = isLookup(field);
  const calculated = !lookup && fieldColumn(field) === null;
  const source = columnOf(columns, field);
  const saved = ds.fields.some((f: any) => f.name === field.name);
  const mapping = useWhole("value_mapping", field.value_mapping);
  const anyMapping = Object.keys(model.elements.value_mapping || {}).length > 0;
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
        <AiContextField body={field} onChange={b => setField({ ai_context: b.ai_context })} label={<>AI context <span className="sr-only">for {field.label}</span></>} />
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
            {/* Value mappings by name, this domain's first. */}
            {anyMapping && <ModelPicker label="Use an existing value mapping" kinds="value_mapping" prefer={d.domain} option={nameOption}
              empty="or use an existing one…" value="" onChange={(name: string) => name && setField({ value_mapping: name })} />}
          </div>
        </>}
      </div>

      <div className="panel-section">
        <h3>In the data</h3>
        {profile ? <ValueProfile field={field} profile={profile} labelOf={labelOf} />
          : error ? <p className="small muted">Values could not be read: {error}</p>: <LoadState label="Reading values…" />}
      </div>

      <div className="panel-section">
        <h3>Technical</h3>
        <div className="field-pair">
          <Field>Data type<select value={field.datatype || ""} onChange={(e) => {
            const datatype = e.target.value || null;
            setField({ datatype, ...(TIME_TYPES.includes(datatype || "") && !field.dimension && { dimension: { is_time: true } }) });
          }}>
            <option value="">{source?.datatype ? `${source.datatype}, from the source` : "Not set"}</option>
            {DATATYPES.map((t) => <option key={t} value={t}>{t}</option>)}
          </select></Field>
          <label className="check"><input type="checkbox" checked={!!field.dimension?.is_time}
            onChange={e => setField({ dimension: e.target.checked ? { ...(field.dimension || {}), is_time: true } : null })} /> Time dimension</label>
        </div>
        {source && <small className="muted">Source column {source.name} is <span className="mono">{source.type}</span>
          {source.datatype && !field.datatype ? `; the field reads it as ${source.datatype} and is saved with that type.` : "."}</small>}
        {lookup ? <LookupSource d={d} field={field} change={changeLookup} />
          : calculated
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

/** Where a lookup field reads its value: the field, the dataset it belongs to and the relationships followed. */
function LookupSource({ d, field, change }: { d: any; field: any; change: () => void }) {
  const { model, routePath } = useApp();
  const end = lookupEnd(model, d.name, field.lookup);
  const whole = useWhole("dataset", end);
  const read = whole?.fields?.find((f: any) => f.name === field.lookup.field);
  const problem = lookupProblem(model, d.name, field.lookup)
    || (whole && !read ? `${whole.label} has no field ${field.lookup.field}.` : "");
  const steps = field.lookup.via.map((v: string) => model.elements.relationship?.[v]?.label || v);
  return <div className="field lookup-source">
    <span className="field-label">Looked up from</span>
    <p className="small">
      <b>{read?.label ?? field.lookup.field}</b> of{" "}
      {end ? <Link path={routePath(`datasets/${end}?tab=Fields`)}>{datasetOf(model, end)?.label || end}</Link> : "a dataset that is missing"},
      {" "}following {steps.join(", then ")}.
    </p>
    {problem && <p className="err-text small" role="alert">{problem}</p>}
    <small className="muted">Each {d.label} row reads this value from the one row it belongs to. The related dataset is
      joined only when a question uses this field.</small>
    <div><Button size="small" onClick={change}>Change…</Button></div>
  </div>;
}

const SHOWN = 8, MOST = 50;

/** What a field holds: a one-line summary, then its most common values as a ranked list with each one's share of rows.
 *  A field whose every value is different has no useful ranking, so it shows a few examples instead. */
function ValueProfile({ field, profile, labelOf }: { field: any; profile: Profile; labelOf: (value: any) => string | undefined }) {
  const [all, setAll] = useState(false);
  const filled = profile.rows - profile.nulls;
  const unique = filled > 0 && profile.distinct === filled;
  const summary = [count(profile.rows, "row"), unique ? "every value different" : count(profile.distinct, "distinct value"),
    profile.nulls ? `${count(profile.nulls, "empty", "empty")} (${share(profile.nulls, profile.rows)})` : "none empty"];
  if (unique) {
    const examples = profile.top_values.filter(v => v.value !== null).slice(0, 5).map(v => String(v.value));
    return <>
      <p className="small muted">{summary.join(" · ")}</p>
      <p className="small">Each row holds a different value{profile.rows > 1 ? ", so this field alone could identify a row" : ""}.
        {examples.length > 0 && <> For example <span className="mono">{examples.join(", ")}</span>.</>}</p>
    </>;
  }
  const values = profile.top_values.slice(0, all ? MOST : SHOWN);
  const top = Math.max(1, ...profile.top_values.map(v => v.count));
  return <>
    <p className="small muted">{summary.join(" · ")}</p>
    <ol className="value-bars" aria-label={`Most common values of ${field.label}`}>
      {values.map(v => {
        const label = labelOf(v.value);
        return <li key={String(v.value)} style={{ "--share": `${(100 * v.count) / top}%` } as CSSProperties}>
          <span className="vb-value">
            {v.value === null ? <i className="muted">empty</i> : <span className="mono">{String(v.value)}</span>}
            {label && label !== String(v.value) && <span className="vb-label">{label}</span>}
          </span>
          <span className="vb-bar" aria-hidden="true" />
          <span className="vb-count">{v.count.toLocaleString()}</span>
          <span className="vb-share muted">{share(v.count, profile.rows)}</span>
        </li>;
      })}
    </ol>
    <div className="row gap wrap small">
      {profile.top_values.length > SHOWN && <Button variant="text" size="small" onClick={() => setAll(!all)}>
        {all ? "Show fewer" : `Show ${Math.min(MOST, profile.top_values.length)}`}</Button>}
      {profile.distinct > values.length && <span className="muted">and {count(profile.distinct - values.length, "more value")}</span>}
    </div>
  </>;
}

function share(n: number, total: number): string {
  if (!total) return "";
  const p = (100 * n) / total;
  return p >= 10 || p === 0 ? `${Math.round(p)}%` : p >= 1 ? `${p.toFixed(1)}%` : "<1%";
}
