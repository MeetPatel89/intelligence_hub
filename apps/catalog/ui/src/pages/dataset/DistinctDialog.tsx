import { useState, type FormEvent } from "react";
import { Alert, Button, Field, Toolbar } from "../../ui";
import { Dialog } from "../../ui/Dialog";
import { Tokens } from "../../ui/Tokens";
import { useApp } from "../../state";
import { datasetOf, slug } from "../../model";
import { count, useKeyCheck } from "./shared";

/** A second dataset over the same source whose rows are the distinct combinations of chosen fields: the business grain
 *  when the source repeats rows, as in SELECT COUNT(*) FROM (SELECT DISTINCT a, b, c FROM t). No SQL is written. */
export function DistinctDialog({ ds, initial = [], onClose }: { ds: any; initial?: string[]; onClose: () => void }) {
  const { model, edit, go } = useApp();
  const [label, setLabel] = useState(`${ds.label} (distinct)`);
  const [rowMeaning, setRowMeaning] = useState("");
  const [picked, setPicked] = useState<string[]>(initial);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const name = slug(label);
  const taken = !!datasetOf(model, name);
  const fields = picked.map(p => ds.fields.find((f: any) => f.name === p)).filter(Boolean);
  const body = {
    name, domain: ds.domain, label: label.trim(), description: "", row_meaning: rowMeaning.trim(), connection: ds.connection,
    source: ds.source, filter: ds.filter ?? null, distinct: true, primary_key: picked, unique_keys: [], fields,
    settings: { default_columns: picked }, ai_context: null,
  };
  const { distinct: _d, ...source } = body;
  const counts = useKeyCheck("dataset", source, picked, picked.length > 0);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(""); setBusy(true);
    try {
      await edit("dataset", name, body, `Create ${body.label}: distinct combinations of ${fields.map((f: any) => f.label).join(", ")} from ${ds.label}`);
      onClose();
      go(`datasets/${name}`);
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  };
  return <Dialog title="New dataset of distinct rows" onClose={onClose} wide>
    <form className="stack" onSubmit={submit}>
      <p className="small muted">Use this when the business counts each combination of some fields once, however many times
        the source repeats it. The new dataset reads {ds.source} like {ds.label}{ds.filter ? ", with the same row filter" : ""},
        keeps only the fields you pick, and has one row per combination of them.</p>
      <Field>Name<input data-dialog-focus required value={label} onChange={e => setLabel(e.target.value)} aria-invalid={taken} /></Field>
      {taken && <small className="err-text">A dataset called {name} already exists.</small>}
      <Field label="One row is…" hint="e.g. one status period of a producer's license in a state">
        {hintId => <input aria-describedby={hintId} value={rowMeaning} onChange={e => setRowMeaning(e.target.value)} />}
      </Field>
      <div className="field">
        <span className="field-label">Fields that make up one row</span>
        <Tokens label="Grain fields" values={picked} onChange={setPicked} placeholder="Add a field…"
          options={ds.fields.map((f: any) => ({ value: f.name, label: f.label }))} />
        <p className="small" role="status">
          {!picked.length ? <span className="muted">Pick at least one field.</span>
            : counts.loading ? <span className="muted">Counting…</span>
            : counts.error ? <span className="err-text">{counts.error}</span>
            : counts.result && <>{count(counts.result.rows, "source row")} → <b>{count(counts.result.keys ?? 0, "row")}</b></>}
        </p>
        {picked.length > 0 && <code className="sql-preview">SELECT DISTINCT {fields.map((f: any) => f.expression?.sql ?? f.name).join(", ")} FROM {ds.source}</code>}
        <small className="muted">The fields keep their labels, types and value mappings. Together they identify a row.</small>
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      <Toolbar className="dialog-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={busy || !picked.length || !label.trim() || taken}>Create dataset</Button>
      </Toolbar>
    </form>
  </Dialog>;
}
