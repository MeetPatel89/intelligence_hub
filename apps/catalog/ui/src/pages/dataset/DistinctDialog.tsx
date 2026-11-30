import { useState, type FormEvent } from "react";
import { Alert, Button, Field, Toolbar } from "../../ui";
import { Dialog } from "../../ui/Dialog";
import { Tokens } from "../../ui/Tokens";
import { useApp } from "../../state";
import { datasetOf, slug } from "../../model";
import { count, listOf, useKeyCheck } from "./shared";

/** "One producer license" → "producer license": the thing a row stands for, to use inside a sentence. */
const thing = (meaning: string) => meaning.trim().replace(/^(one|a|an|each)\s+/i, "").replace(/[.]$/, "");

/** A second dataset over the same source whose rows are the distinct combinations of chosen fields: the business grain
 *  when the source repeats rows, as in SELECT COUNT(*) FROM (SELECT DISTINCT a, b, c FROM t). No SQL is written.
 *
 *  Creating it also settles the dataset it came from, which otherwise keeps claiming the same grain: that dataset is
 *  renamed as the records it really holds, says what one of its rows is, gets a key that is unique for those records
 *  (the picked fields plus the field that tells their repeats apart, found in the data), points to the new dataset for
 *  counting, and is linked to it by a many-to-one relationship on the picked fields. All of it lands in one change set. */
export function DistinctDialog({ ds, initial = [], dirty = false, onClose }: {
  ds: any; initial?: string[]; dirty?: boolean; onClose: () => void;
}) {
  const { model, edit, go } = useApp();
  const [label, setLabel] = useState(`${ds.label} (distinct)`);
  const [rowMeaning, setRowMeaning] = useState("");
  const [picked, setPicked] = useState<string[]>(initial);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const name = slug(label);
  const taken = !!datasetOf(model, name);
  const fieldLabel = (f: string) => ds.fields.find((x: any) => x.name === f)?.label ?? f;
  const fields = picked.map(p => ds.fields.find((f: any) => f.name === p)).filter(Boolean);
  const body = {
    name, domain: ds.domain, label: label.trim(), description: "", row_meaning: rowMeaning.trim(), connection: ds.connection,
    source: ds.source, filter: ds.filter ?? null, distinct: true, primary_key: picked, unique_keys: [], fields,
    settings: { default_columns: picked }, ai_context: null,
  };
  // The picked fields over the whole parent dataset: how many rows collapse, and what tells the repeats apart.
  const counts = useKeyCheck("dataset", ds, picked, picked.length > 0);
  const r = counts.result;
  const repeats = !!r && !counts.loading && r.unique === false;
  const differ = repeats ? r.differences : [];
  const completing = differ.find(x => x.completes)?.field;

  // The parent's new description, row meaning, name and key. Each follows the suggestion until it is edited.
  const [update, setUpdate] = useState(true);
  const [parentLabel, setParentLabel] = useState<string | null>(null);
  const [parentMeaning, setParentMeaning] = useState<string | null>(null);
  const [parentKey, setParentKey] = useState<string[] | null>(null);
  const [pointer, setPointer] = useState<string | null>(null);
  const grain = thing(rowMeaning) || thing(label) || "combination";
  const ownKey = ds.primary_key.length > 0 && !ds.primary_key.every((k: string) => picked.includes(k));
  const suggested = {
    label: `${ds.label} (records)`,
    meaning: completing ? `One ${grain} per ${fieldLabel(completing).toLowerCase()}` : ds.row_meaning,
    // A key of the parent's own (not just the picked fields) stays; otherwise the picked fields plus the one that
    // tells their repeats apart.
    key: ownKey ? ds.primary_key : completing ? [...picked, completing] : picked,
    pointer: `Several rows can belong to one ${grain}. To count each ${grain} once, use ${label.trim()}.`,
  };
  const p = {
    label: parentLabel ?? suggested.label, meaning: parentMeaning ?? suggested.meaning,
    key: parentKey ?? suggested.key, pointer: pointer ?? suggested.pointer,
  };
  const parentCheck = useKeyCheck("dataset", ds, p.key, update && repeats && p.key.length > 0);
  const relName = slug(`${ds.name}_to_${name}`);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(""); setBusy(true);
    let step = `Creating ${body.label}`;
    try {
      const res = await edit("dataset", name, body, `Create ${body.label}: distinct combinations of ${fields.map((f: any) => f.label).join(", ")} from ${ds.label}`);
      if (update && repeats) {
        // The first edit may have opened the change set; the next two go into the same one.
        const cs_id = res.change_set_id;
        step = `Updating ${ds.label}`;
        const description = [ds.description?.trim(), p.pointer.trim()].filter(Boolean).join("\n\n");
        await edit("dataset", ds.name, { ...ds, label: p.label.trim() || ds.label, row_meaning: p.meaning.trim(), description, primary_key: p.key },
          `Describe ${ds.label} as the records behind ${body.label}`, { cs_id });
        step = `Linking ${ds.label} to ${body.label}`;
        await edit("relationship", relName, {
          name: relName, domain: ds.domain, label: `${p.label.trim() || ds.label} to ${body.label}`,
          description: `Each row belongs to one ${grain}: the row of ${body.label} with the same ${listOf(fields.map((f: any) => f.label))}.`,
          from: ds.name, to: name, from_columns: picked, to_columns: picked, cardinality: "many_to_one", join_type: "left_outer",
        }, undefined, { cs_id, needs_confirmation_by: "reviewer" });
      }
      onClose();
      go(`datasets/${name}`);
    } catch (e: any) { setError(`${step} failed: ${e.message}`); }
    finally { setBusy(false); }
  };
  return <Dialog title="New dataset of distinct rows" onClose={onClose} wide>
    <form className="stack" onSubmit={submit}>
      <p className="small muted">Use this when the business counts each combination of some fields once, however many times
        the source repeats it. The new dataset reads {ds.source} like {ds.label}{ds.filter ? ", with the same row filter" : ""},
        keeps only the fields you pick, and has one row per combination of them.</p>
      <Field>Name<input data-dialog-focus required value={label} onChange={e => setLabel(e.target.value)} aria-invalid={taken} /></Field>
      {taken && <small className="err-text">A dataset called {name} already exists.</small>}
      <Field label="One row is…" hint="e.g. one producer license">
        {hintId => <input aria-describedby={hintId} value={rowMeaning} onChange={e => setRowMeaning(e.target.value)} />}
      </Field>
      <div className="field">
        <span className="field-label">Fields that make up one row</span>
        <Tokens label="Grain fields" values={picked} onChange={setPicked} placeholder="Add a field…"
          options={ds.fields.map((f: any) => ({ value: f.name, label: f.label }))} />
        <p className="small" role="status" aria-label="Rows">
          {!picked.length ? <span className="muted">Pick at least one field.</span>
            : counts.loading ? <span className="muted">Counting…</span>
            : counts.error ? <span className="err-text">{counts.error}</span>
            : r && (r.unique ? <span className="muted">Each combination is already on one row of {ds.label}: the new dataset
              has the same {count(r.rows, "row")}.</span>
              : <>{count(r.rows, "source row")} → <b>{count(r.keys ?? 0, "row")}</b></>)}
        </p>
        {picked.length > 0 && <code className="sql-preview">SELECT DISTINCT {fields.map((f: any) => f.expression?.sql ?? f.name).join(", ")} FROM {ds.source}</code>}
        <small className="muted">The fields keep their labels, types and value mappings. Together they identify a row.</small>
      </div>

      {repeats && <fieldset className="parent-update">
        <legend>
          <label className="check"><input type="checkbox" checked={update} onChange={e => setUpdate(e.target.checked)} />
            Also update {ds.label}</label>
        </legend>
        {!update ? <p className="small muted">{ds.label} keeps its name and row meaning. Answers may count it where
          {" "}{label.trim() || "the new dataset"} was meant.</p> : <>
          <p className="small muted">Its rows are no longer one {grain} each. Say what they are, so questions that count each {grain}
            {" "}once go to the new dataset, and link the two.</p>
          {differ.length > 0 && <p className="small">Rows with the same {listOf(fields.map((f: any) => f.label))} differ
            in <b>{listOf(differ.map(x => fieldLabel(x.field)))}</b>.</p>}
          <Field>New name<input value={p.label} onChange={e => setParentLabel(e.target.value)} /></Field>
          <Field label="One row is…" hint={completing ? `Each of those rows has its own ${fieldLabel(completing)}.` : undefined}>
            {hintId => <input aria-describedby={hintId} value={p.meaning} placeholder="e.g. one recorded status of a license"
              onChange={e => setParentMeaning(e.target.value)} />}
          </Field>
          <div className="field">
            <span className="field-label">Identified by</span>
            <Tokens label="Key fields of the records" values={p.key} onChange={setParentKey} placeholder="Add a field…"
              options={ds.fields.map((f: any) => ({ value: f.name, label: f.label }))} />
            <p className="small" role="status" aria-label="Records key check">
              {!p.key.length ? <span className="muted">No key.</span>
                : parentCheck.loading ? <span className="muted">Checking…</span>
                : parentCheck.error ? <span className="err-text">{parentCheck.error}</span>
                : parentCheck.result?.unique ? <span className="ok-text">One row per key.</span>
                : <span className="warn-text">{count(parentCheck.result?.repeated ?? 0, "value")} still repeat.</span>}
            </p>
          </div>
          <Field label="Added to its description"><input value={p.pointer} onChange={e => setPointer(e.target.value)} /></Field>
          <p className="small muted">A relationship links each of its rows to one row of {label.trim() || "the new dataset"} on
            the {count(picked.length, "picked field")}.{dirty && ` Your unsaved edits to ${ds.label} are saved with it.`}</p>
        </>}
      </fieldset>}

      {error && <Alert tone="danger">{error}</Alert>}
      <Toolbar className="dialog-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={busy || !picked.length || !label.trim() || taken}>
          {update && repeats ? "Create and update" : "Create dataset"}</Button>
      </Toolbar>
    </form>
  </Dialog>;
}
