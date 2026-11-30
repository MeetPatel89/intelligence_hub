import { Alert, Button, DataTable, Field, SaveBar, Toolbar } from "../ui";
import { CodeEditor } from "../ui/CodeEditor";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { peekBaseQuery, takeBaseQuery } from "./handoff";

const DATATYPES = ["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz", "Opaque"];

type Column = { column: string; samples: string[]; unique_in_sample: boolean;
  field: { name: string; label: string; expression: any; datatype?: string; dimension?: { is_time?: boolean } } };
type Draft = { sql: string; dialect: string; columns: Column[]; problems: string[]; notes: string[]; checked: boolean };
type Row = Column & { include: boolean; key: boolean };

/** A new base query: a SELECT whose output columns become fields that agents can filter, relate and measure. */
export function BaseQueryForm({ initial, stageLabel, save }: { initial: any; stageLabel?: string; save: (body: any) => Promise<void> }) {
  const { status } = useApp();
  const [seed] = useState(peekBaseQuery);
  const [d, set] = useState<any>(() => ({ ...initial, connection: initial.connection || status.connection,
    source: seed?.sql ?? initial.source ?? "", dialect: seed?.dialect || initial.dialect || "tsql" }));
  const [parameters, setParameters] = useState<any[]>(seed?.parameters || []);
  const [draft, setDraft] = useState<Draft | null>(null), [read, setRead] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const patch = (v: any) => set({ ...d, ...v });

  const readColumns = async (sql = d.source, dialect = d.dialect, params = parameters) => {
    setError(""); setBusy(true);
    try {
      const result: Draft = await api.post("/api/base_query/columns", { sql, dialect, parameters: params });
      setDraft(result); setParameters([]);
      set((v: any) => ({ ...v, source: result.sql, dialect: result.dialect }));
      setRead(result.sql + "\n" + result.dialect);
      // Choices already made for a column survive reading the columns again.
      setRows(prev => result.columns.map(c => {
        const old = prev.find(r => r.column === c.column);
        return old ? { ...c, field: old.field, include: old.include, key: old.key } : { ...c, include: true, key: false };
      }));
    } catch (e: any) { setError(e.message); setDraft(null); }
    finally { setBusy(false); }
  };
  useEffect(() => {
    takeBaseQuery();
    if (seed?.sql) readColumns(seed.sql, seed.dialect, seed.parameters || []);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const stale = !!draft && read !== d.source + "\n" + d.dialect;
  const setRow = (i: number, v: Partial<Row>) => setRows(rows.map((r, j) => j === i ? { ...r, ...v } : r));
  const setField = (i: number, v: object) => setRow(i, { field: { ...rows[i].field, ...v } });
  const included = rows.filter(r => r.include);
  const names = included.map(r => r.field.name);
  const badNames = names.filter((n, i) => !/^[A-Za-z_][A-Za-z0-9_]*$/.test(n) || names.indexOf(n) !== i);
  const blocked = !draft || stale || draft.problems.length > 0 || !included.length || badNames.length > 0 || !d.label.trim();

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (blocked) return;
    setError(""); setBusy(true);
    try {
      await save({ ...d, label: d.label.trim(), fields: included.map(r => r.field),
        primary_key: included.filter(r => r.key).map(r => r.field.name), settings: { default_columns: [] } });
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  };

  return <form className="stack" onSubmit={submit}><fieldset className="stack" disabled={busy}>
    <Field>Name<input required value={d.label} onChange={e => patch({ label: e.target.value })} /></Field>
    <Field label="One row is…" hint="What a single result row stands for, e.g. “one line of authority on a producer license”.">
      {hintId => <input aria-describedby={hintId} value={d.row_meaning} onChange={e => patch({ row_meaning: e.target.value })} />}
    </Field>
    <Field>Business description<textarea rows={2} value={d.description} onChange={e => patch({ description: e.target.value })} /></Field>
    {seed?.from && <p className="small">SQL from {seed.from}.</p>}
    <div className="stack">
      <b>SQL</b>
      <small className="muted">One read-only SELECT. Name every output column, leave out ORDER BY and parameters.
        Agents add their own filters, joins and counts on top.</small>
      <CodeEditor label="Base query SQL" language="sql" minLines={8} value={d.source} onChange={source => patch({ source })} />
    </div>
    <Toolbar className="field-toolbar"><small>Source · {d.connection}</small>
      <Field>Dialect<select value={d.dialect} onChange={e => patch({ dialect: e.target.value })}>
        <option value="tsql">T-SQL</option><option value="sqlite">SQLite</option></select></Field>
      <Button type="button" disabled={!d.source.trim()} onClick={() => readColumns()}>{draft ? "Read columns again" : "Read output columns"}</Button>
    </Toolbar>
    {draft?.notes.map(n => <Alert key={n}>{n}</Alert>)}
    {draft && draft.problems.length > 0 && <Alert tone="danger">
      <b>Fix before saving</b><ul>{draft.problems.map(p => <li key={p}>{p}</li>)}</ul></Alert>}
    {stale && <Alert>The SQL changed. Read the columns again before saving.</Alert>}
    {rows.length > 0 && <section aria-label="Proposed fields" className="stack">
      <h2>Fields</h2>
      <small className="muted">One per output column. Untick a column to leave it out. Tick Key on the columns that
        identify a row{draft?.checked ? "; “unique in sample” marks columns with no repeats in the rows read" : ""}.</small>
      <DataTable editable dense>
        <thead><tr><th>Use</th><th>Column</th><th>Field name</th><th>Label</th><th>Data type</th><th>Time</th><th>Key</th><th>Sample values</th></tr></thead>
        <tbody>{rows.map((r, i) => <tr key={r.column}>
          <td><input type="checkbox" aria-label={`Use ${r.column}`} checked={r.include} onChange={e => setRow(i, { include: e.target.checked, key: e.target.checked && r.key })} /></td>
          <td className="mono">{r.column}</td>
          <td><input aria-label={`Field name for ${r.column}`} className="mono" value={r.field.name} disabled={!r.include}
            aria-invalid={r.include && badNames.includes(r.field.name)} onChange={e => setField(i, { name: e.target.value })} /></td>
          <td><input aria-label={`Label for ${r.column}`} value={r.field.label} disabled={!r.include} onChange={e => setField(i, { label: e.target.value })} /></td>
          <td><select aria-label={`Data type of ${r.column}`} value={r.field.datatype || ""} disabled={!r.include}
            onChange={e => setField(i, { datatype: e.target.value || undefined })}>
            <option value="">—</option>{DATATYPES.map(t => <option key={t} value={t}>{t}</option>)}</select></td>
          <td><input type="checkbox" aria-label={`${r.column} is a time`} checked={!!r.field.dimension?.is_time} disabled={!r.include}
            onChange={e => setField(i, { dimension: e.target.checked ? { is_time: true } : undefined })} /></td>
          <td><input type="checkbox" aria-label={`${r.column} is part of the key`} checked={r.key} disabled={!r.include}
            onChange={e => setRow(i, { key: e.target.checked })} /></td>
          <td><small>{r.samples.join(", ")}{r.unique_in_sample && <> · <i>unique in sample</i></>}</small></td>
        </tr>)}</tbody>
      </DataTable>
      {badNames.length > 0 && <Alert tone="danger">Field names must be unique identifiers (letters, digits and _): {[...new Set(badNames)].join(", ")}</Alert>}
    </section>}
    {error && <Alert tone="danger" role="alert">{error}</Alert>}
    <SaveBar><Button type="submit" variant="primary" disabled={busy || blocked}>{stageLabel || "Save to change set"}</Button></SaveBar>
  </fieldset></form>;
}
