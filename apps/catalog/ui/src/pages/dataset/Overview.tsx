import { Check, CircleAlert } from "../../ui/icons";
import { Disclosure, Field, Link, Tabs } from "../../ui";
import { Tokens } from "../../ui/Tokens";
import { CodeEditor } from "../../ui/CodeEditor";
import { useApp } from "../../state";
import { expressionText } from "../../model";
import { count, useKeyCheck, type TabProps } from "./shared";

const EVERY = "Every source row";
const DISTINCT = "Distinct combinations of the fields";

/** What the dataset is: its meaning, its grain (which rows, how they are identified) and what an answer shows. */
export function Overview({ ds, d, set, setD, kind, issues }: TabProps) {
  const { routePath } = useApp();
  const fieldOptions = d.fields.map((f: any) => ({ value: f.name, label: f.label }));
  const names = d.fields.map((f: any) => f.name);
  const key = useKeyCheck(kind, d, d.primary_key, d.primary_key.length > 0);
  const keyUnique = d.primary_key.length > 0 && !key.loading && !key.error && !!key.result?.unique;
  // Source rows against distinct combinations of all fields: the effect of collapsing duplicates.
  const { distinct: _distinct, ...everyRow } = d;
  const grain = useKeyCheck(kind, everyRow, names, kind === "dataset" && names.length > 0);
  const ref = `${kind}:${ds.name}`;
  const mine = (issues || []).filter((i: any) => i.element === ref || i.element.startsWith(ref + "/"));
  const described = d.fields.filter((f: any) => f.description?.trim()).length;
  const unmapped = mine.filter((i: any) => i.check === "values").length;
  const failing = mine.filter((i: any) => i.level === "error").length;
  const tab = (name: string) => routePath(`datasets/${ds.name}?tab=${name}`);

  const keyText = !d.primary_key.length ? "No key yet" : key.loading ? "Checking the key…" : key.error ? "Key not checked"
    : key.result?.unique ? "Key is unique" : `Key repeats (${count(key.result?.repeated || 0, "value")})`;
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
        <Field label="One row is…" hint="The grain: what a single row stands for. The most important correctness fact.">
          {hintId => <input aria-describedby={hintId} value={d.row_meaning} placeholder="e.g. one license held by a producer in a state"
            onChange={e => set({ row_meaning: e.target.value })} />}
        </Field>
      </section>

      {kind === "dataset" && <section className="ov-section" aria-labelledby="rows-heading">
        <h3 id="rows-heading">Rows</h3>
        <Tabs label="Rows" tabs={[EVERY, DISTINCT]} active={d.distinct ? DISTINCT : EVERY}
          onChange={t => setD(t === DISTINCT ? { ...everyRow, distinct: true } : everyRow)} />
        <p className="small muted" role="status">
          {grain.loading ? "Counting rows…" : grain.error ? grain.error : grain.result && (d.distinct
            ? <>{count(grain.result.rows, "source row")} → <b>{count(grain.result.keys ?? 0, "row")}</b>, one per distinct combination of the {count(names.length, "field")}.</>
            : <>{count(grain.result.rows, "row")}{grain.result.keys !== null && grain.result.keys < grain.result.rows
              ? <>; {count(grain.result.rows - grain.result.keys, "is an exact duplicate", "are exact duplicates")} of another row across these fields.</> : "."}</>)}
        </p>
        <small className="muted">Choose distinct combinations when the business counts each combination once, for example
          a license status period that the source repeats. Keep only the fields that make up that grain.</small>
        <Field label="Only rows where" hint={`${d.filter ? "Rows failing this are never used." : "Every source row belongs."} An expression over source columns, applied before duplicates collapse.`}>
          {hintId => <input aria-describedby={hintId} className="mono" value={expressionText(d.filter)}
            onChange={e => set({ filter: e.target.value ? { sql: e.target.value } : null })} placeholder="leave empty for all rows, e.g. STATUS <> 'X'" />}
        </Field>
      </section>}

      <section className="ov-section" aria-labelledby="key-heading">
        <h3 id="key-heading">Identified by</h3>
        <Tokens label="Key fields" values={d.primary_key} options={fieldOptions} placeholder="Add a key field…"
          onChange={primary_key => set({ primary_key })} />
        <p className="small key-status" role="status">
          {!d.primary_key.length ? <span className="warn-text">No key: answers cannot promise one row per record.</span>
            : key.loading ? <span className="muted">Checking…</span>
            : key.error ? <span className="err-text">{key.error}</span>
            : key.result?.unique ? <span className="ok-text"><Check aria-hidden="true" /> Unique across {count(key.result.rows, "row")}</span>
            : key.result && <span className="err-text"><CircleAlert aria-hidden="true" /> {count(key.result.repeated || 0, "key value")} {key.result.repeated === 1 ? "appears" : "appear"} on more than one of {count(key.result.rows, "row")}.
              {kind === "dataset" && !d.distinct && " If those rows are exact duplicates, choose distinct combinations under Rows."}</span>}
        </p>
      </section>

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
