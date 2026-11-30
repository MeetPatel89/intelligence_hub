import { Check, CircleAlert } from "../../ui/icons";
import { Button, Disclosure, Field, Link } from "../../ui";
import { Tokens } from "../../ui/Tokens";
import { CodeEditor } from "../../ui/CodeEditor";
import { useApp } from "../../state";
import { expressionText } from "../../model";
import { count, listOf, useKeyCheck, type KeyCheck, type TabProps } from "./shared";

/** What the dataset is: its meaning, its grain (what one row is and which fields tell rows apart) and what an answer shows. */
export function Overview({ ds, d, set, setD, kind, issues, openDistinct }: TabProps) {
  const { routePath } = useApp();
  const fieldOptions = d.fields.map((f: any) => ({ value: f.name, label: f.label }));
  const key = useKeyCheck(kind, d, d.primary_key, d.primary_key.length > 0);
  const keyUnique = d.primary_key.length > 0 && !key.loading && !key.error && !!key.result?.unique;
  const ref = `${kind}:${ds.name}`;
  const mine = (issues || []).filter((i: any) => i.element === ref || i.element.startsWith(ref + "/"));
  const described = d.fields.filter((f: any) => f.description?.trim()).length;
  const unmapped = mine.filter((i: any) => i.check === "values").length;
  const failing = mine.filter((i: any) => i.level === "error").length;
  const tab = (name: string) => routePath(`datasets/${ds.name}?tab=${name}`);
  const { distinct: _distinct, ...everyRow } = d;

  const keyText = !d.primary_key.length ? "No key yet" : key.loading ? "Checking the key…" : key.error ? "Key not checked"
    : key.result?.unique ? "One row per key" : `Key repeats (${count(key.result?.repeated || 0, "value")})`;
  const ready: { ok: boolean; text: string; path?: string }[] = [
    { ok: !!d.row_meaning.trim(), text: d.row_meaning.trim() ? "Row meaning set" : "Say what one row is" },
    { ok: keyUnique, text: keyText },
    { ok: described === d.fields.length, text: `${described} of ${count(d.fields.length, "field")} described`, path: tab("Fields") },
    ...(unmapped ? [{ ok: false, text: `${count(unmapped, "field")} with unmapped codes`, path: tab("Values") }] : []),
    { ok: issues !== null && !failing, text: issues === null ? "Running checks…" : failing ? count(failing, "failing check") : "Checks pass", path: tab("Checks") },
  ];

  return (
    <div className="overview">
      <ul className="readiness" aria-label="Readiness">
        {ready.map(item => <li key={item.text} className={item.ok ? "ok" : "todo"}>
          {item.ok ? <Check aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
          {item.path ? <Link path={item.path}>{item.text}</Link> : item.text}
        </li>)}
      </ul>

      <section className="ov-section" aria-label="Meaning">
        <Field>Name<input value={d.label} onChange={(e) => set({ label: e.target.value })} /></Field>
        <Field>Business description<textarea rows={2} value={d.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      </section>

      <section className="ov-section" aria-labelledby="grain-heading">
        <div>
          <h3 id="grain-heading">Grain</h3>
          <p className="small muted">What one row stands for, and the fields that tell one row from another. Counts and
            joins are only right when each row is one of those things.</p>
        </div>
        <Field label="One row is…">
          <input value={d.row_meaning} placeholder="e.g. one license status period of a producer in a state"
            onChange={e => set({ row_meaning: e.target.value })} />
        </Field>
        <div className="field">
          <span className="field-label" id="key-label">Identified by</span>
          <Tokens label="Key fields" values={d.primary_key} options={fieldOptions} placeholder="Add a field…"
            onChange={primary_key => set({ primary_key })} />
        </div>
        <GrainVerdict d={d} kind={kind} state={key} fields={d.fields}
          countOnce={() => setD({ ...d, distinct: true })} openDistinct={() => openDistinct(d.primary_key)}
          addToKey={field => set({ primary_key: [...d.primary_key, field] })} />
        {d.distinct && <p className="small grain-note">
          <span>Identical source rows are counted once (the dataset reads <code>SELECT DISTINCT</code> over its fields)
            {key.result && <>: {count(key.result.source_rows, "source row")} → {count(key.result.rows, "row")}</>}.</span>
          <Button variant="text" size="small" onClick={() => setD(everyRow)}>Count every source row</Button>
        </p>}
      </section>

      {kind === "dataset" && <section className="ov-section" aria-labelledby="rows-heading">
        <h3 id="rows-heading">Rows included</h3>
        <Field label="Only rows where" hint={`${d.filter ? "Rows failing this are never used." : "Every source row belongs."} An expression over source columns.`}>
          {hintId => <input aria-describedby={hintId} className="mono" value={expressionText(d.filter)}
            onChange={e => set({ filter: e.target.value ? { sql: e.target.value } : null })} placeholder="leave empty for all rows, e.g. STATUS <> 'X'" />}
        </Field>
      </section>}

      <section className="ov-section" aria-labelledby="columns-heading">
        <h3 id="columns-heading">Answer columns</h3>
        <Tokens label="Answer columns" orderable values={d.settings.default_columns} options={fieldOptions} placeholder="Add a column…"
          onChange={default_columns => set({ settings: { ...d.settings, default_columns } })} />
        <small className="muted">What a normal answer shows, in this order. Drag to reorder, or focus a column and press Alt+←/→. None chosen means every field.</small>
      </section>

      <Disclosure title="Source" open={kind === "base_query"}>
        {kind === "dataset" ? (
          <Field>Table or view<input className="mono" value={d.source} onChange={(e) => set({ source: e.target.value })} /></Field>
        ) : (
          <div className="stack">
            <Field>Dialect<select value={d.dialect} onChange={(e) => set({ dialect: e.target.value })}>
              <option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></Field>
            <CodeEditor label="Base query SQL" language="sql" minLines={8} value={d.source} onChange={source => set({ source })} />
            <small className="muted">One read-only SELECT. Its output columns are what the fields read.</small>
          </div>
        )}
      </Disclosure>
    </div>
  );
}

/** Whether the key fields pick out one row, checked against the data; when they do not, the fix that fits the data. */
function GrainVerdict({ d, kind, state, fields, countOnce, openDistinct, addToKey }: {
  d: any; kind: string; state: { result?: KeyCheck; error?: string; loading: boolean }; fields: any[];
  countOnce: () => void; openDistinct: () => void; addToKey: (field: string) => void;
}) {
  const r = state.result;
  const label = (name: string) => fields.find(f => f.name === name)?.label ?? name;
  const n = d.primary_key.length;
  const these = n === 1 ? label(d.primary_key[0]) : `these ${n} fields`;
  let body;
  if (!n) {
    body = <div className="verdict warn"><CircleAlert aria-hidden="true" /><div>
      <p>No key yet. Pick the fields whose values, together, belong to exactly one row. Each pick is checked against the data.</p>
    </div></div>;
  } else if (state.loading) {
    body = <div className="verdict"><span className="muted">Checking {these} against the data…</span></div>;
  } else if (state.error || !r) {
    body = <div className="verdict bad"><CircleAlert aria-hidden="true" /><p>The key could not be checked: {state.error}</p></div>;
  } else if (r.unique) {
    body = <div className="verdict ok"><Check aria-hidden="true" />
      <p>Each of the {count(r.rows, "row")} has its own {n === 1 ? "value of" : "combination of"} {these}. One row per key.</p></div>;
  } else {
    const copies = r.identical === r.keys;
    const differ = r.differences ?? [];
    const completing = differ.find(x => x.completes);
    body = <div className={copies ? "verdict warn" : "verdict bad"}><CircleAlert aria-hidden="true" /><div className="verdict-body">
      <p><b>{count(r.repeated ?? 0, n === 1 ? "value" : "combination")} of {these} {r.repeated === 1 ? "appears" : "appear"} on more than one row</b>
        {" "}({count(r.rows, "row")}, but only {count(r.keys ?? 0, "distinct key")}).
        {copies ? " Those rows are identical copies of each other."
          : differ.length ? ` Those rows differ in ${listOf(differ.map(x => label(x.field)))}.`
          : " Those rows differ in other fields."}</p>
      {r.examples.length > 0 && <div className="mini-table-wrap"><table className="mini-table" aria-label="Most repeated key values">
        <thead><tr>{d.primary_key.map((k: string) => <th key={k} scope="col">{label(k)}</th>)}<th scope="col" className="numeric">Rows</th></tr></thead>
        <tbody>{r.examples.map((e, i) => <tr key={i}>
          {e.values.map((v, j) => <td key={j} className={v === null ? "muted" : "mono"}>{v === null ? "empty" : String(v)}</td>)}
          <td className="numeric">{e.rows.toLocaleString()}</td></tr>)}</tbody>
      </table></div>}
      {copies && kind === "dataset" ? <>
        <p>If the business counts each of them once, collapse the copies: {count(r.rows, "row")} become {count(r.keys ?? 0, "row")}.</p>
        <div><Button size="small" variant="primary" onClick={countOnce}>Count identical rows once</Button></div>
      </> : <>
        <p>Either:</p>
        <ul className="fix-list">
          <li><b>Add the field that tells those rows apart</b> to the key, when each of them is a real, separate record.
            {completing ? <> {label(completing.field)} does: every repeated row has its own value of it.
              <div><Button size="small" onClick={() => addToKey(completing.field)}>Add {label(completing.field)} to the key</Button></div></>
              : differ.length > 0 && " No single field does that on its own; it may take several."}</li>
          {kind === "dataset" && <li><b>Count each combination once.</b> When the business counts {these} once however often the source repeats
            them (<code>SELECT COUNT(*) FROM (SELECT DISTINCT …)</code>), make a dataset of just these fields with one row per combination.
            <div><Button size="small" onClick={openDistinct}>New dataset, one row per combination…</Button></div></li>}
        </ul>
      </>}
    </div></div>;
  }
  return <div role="status" aria-live="polite" aria-label="Key check">{body}</div>;
}

