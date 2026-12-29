import { Button, Field, IconButton, Link, Toolbar } from "./ui";
import { X } from "./ui/icons";
import { Dialog } from "./ui/Dialog";
import { useState } from "react";
import { api } from "./api";
import { useApp, useWhole } from "./state";
import { datasetOf, freeName, relationshipJoining, slug } from "./model";
import { ModelPicker, nameOption } from "./ModelPicker";
import { DeleteButton } from "./DeleteObject";

/** A relationship in plain words: how rows of the two datasets match and what the cardinality means. */
export function relationshipSentence(model: any, r: any): string {
  const from = datasetOf(model, r.from), to = datasetOf(model, r.to);
  const fl = from?.label || r.from, tl = to?.label || r.to;
  // Field labels where the dataset has been read whole; the index knows a field by its name only.
  const label = (ds: any, f: string) => ds?.fields?.find((x: any) => x.name === f)?.label || f;
  const pairs = r.from_columns.map((c: string, i: number) => `${label(from, c)} = ${label(to, r.to_columns[i])}`).join(" and ");
  const how = r.cardinality === "many_to_one" ? `Each ${fl} row matches at most one ${tl} row; several can share it`
    : r.cardinality === "one_to_one" ? `Each ${fl} row matches at most one ${tl} row and the other way round`
    : `${fl} and ${tl} rows can match many rows on either side`;
  const unmatched = r.join_type === "left_outer" ? "rows with no match are kept" : "rows with no match are dropped";
  return `${how}, when ${pairs}. When columns are added across it, ${unmatched}.`;
}

type FormProps = { dsId?: string; relName?: string; initial?: any; onDone: () => void; onCancel?: () => void };

export function RelationshipDialog({ dsId, relName, initial, onClose }: { dsId?: string; relName?: string; initial?: any; onClose: () => void }) {
  const { model } = useApp();
  const existing = relName ? model.elements.relationship?.[relName] : null;
  const ds = datasetOf(model, existing ? existing.from : dsId);
  return <Dialog title={existing ? `Relationship: ${existing.label}` : ds ? `New relationship from ${ds.label}` : "New relationship"} onClose={onClose} wide>
    <RelationshipForm dsId={dsId} relName={relName} initial={initial} onDone={onClose} onCancel={onClose} />
  </Dialog>;
}

/** Create or edit a relationship. In Apache Ossie `from` is the many side, so the answers to the two
 *  cardinality questions decide which dataset is `from`. */
export function RelationshipForm({ dsId, relName, initial, onDone, onCancel }: FormProps) {
  const { model, edit, csId, toast, domain, proposed } = useApp();
  const existing = relName ? model.elements.relationship?.[relName] : null;
  const [chosen, setChosen] = useState(dsId || "");
  const baseName = existing ? existing.from : chosen;
  const ds = datasetOf(model, baseName);
  const fields = useWhole("dataset", baseName)?.fields || [];
  const [other, setOther] = useState<string>(existing ? existing.to : initial?.to || "");
  const [pairs, setPairs] = useState<[string, string][]>(existing
    ? existing.from_columns.map((c: string, i: number) => [c, existing.to_columns[i]])
    : initial?.match || [["", ""]]);
  const initialCard = existing?.cardinality || "many_to_one";
  const [manyHere, setManyHere] = useState(initialCard === "many_to_many");  // one base row can match many others
  const [shared, setShared] = useState(initialCard !== "one_to_one");        // several base rows can share one other
  const [keep, setKeep] = useState(existing ? existing.join_type === "left_outer" : true);
  const [label, setLabel] = useState(existing?.label || "");
  const [description, setDescription] = useState(existing?.description || "");
  const [stats, setStats] = useState<any>(null);
  const target = datasetOf(model, other);
  const targetFields = useWhole("dataset", other)?.fields || [];
  const t = (s: string) => s.replaceAll("{base}", (ds?.label || baseName).toLowerCase()).replaceAll("{target}", (target?.label || "related rows").toLowerCase());
  const datasetLabel = (name: string) => datasetOf(model, name)?.label || name;
  if (!ds) return <div className="stack">
    <div className="field"><span className="field-label">From dataset</span>
      <ModelPicker label="From dataset" focus kinds="dataset" domain={domain} empty="choose…" option={nameOption}
        chosenLabel={datasetLabel} value={chosen} onChange={setChosen} /></div>
    {onCancel && <Toolbar><Button onClick={onCancel}>Cancel</Button></Toolbar>}
  </div>;

  // Ossie shape from the answers: many base rows to one other row keeps the base as `from`;
  // one base row to many others puts the other dataset in `from`.
  const shape = () => {
    const mine = pairs.map(p => p[0]), theirs = pairs.map(p => p[1]);
    if (manyHere && !shared) return { from: other, to: baseName, from_columns: theirs, to_columns: mine, cardinality: "many_to_one" };
    const cardinality = manyHere ? "many_to_many" : shared ? "many_to_one" : "one_to_one";
    return { from: baseName, to: other, from_columns: mine, to_columns: theirs, cardinality };
  };
  const setObserved = (observed: string) => {
    setManyHere(observed === "one_to_many" || observed === "many_to_many");
    setShared(observed === "many_to_one" || observed === "many_to_many");
  };
  const check = async () => {
    try {
      setStats(await api.post("/api/technical/cardinality", { dataset: baseName, target: other, match: pairs, cs_id: csId }));
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const save = async () => {
    const s = shape();
    // One relationship per set of matched fields: a new one on the fields of an existing relationship replaces it.
    const same = existing ? null : relationshipJoining(model, s.from, s.to, s.from_columns.map((c, i) => [c, s.to_columns[i]]));
    const kept = existing || same;
    const relationships = model.elements.relationship || {};
    const name = kept?.name || freeName(slug(`${s.from}_to_${s.to}`), (n) => n in relationships);
    const fromDs = datasetOf(model, s.from), toDs = datasetOf(model, s.to);
    const body = { ...(kept || {}), name, domain: kept?.domain || ds.domain, ...s,
      label: label || kept?.label || `${fromDs?.label} to ${toDs?.label}`, description: description || kept?.description || "",
      join_type: keep ? "left_outer" : "inner" };
    const summary = same ? `Update relationship “${same.label}”, which matches the same fields` : undefined;
    await edit("relationship", name, body, summary, { needs_confirmation_by: "reviewer" });
    onDone();
  };
  const complete = !!other && pairs.length > 0 && pairs.every(p => p[0] && p[1]);

  return (
      <div className="stack relationship-form">
        {/* Any dataset but this one, this domain's first. */}
        <div className="field"><span className="field-label">Related dataset</span>
          <ModelPicker label="Related dataset" kinds="dataset" prefer={ds.domain} exclude={[baseName]} empty="choose…" option={nameOption}
            chosenLabel={datasetLabel} value={other} onChange={setOther} disabled={!!existing} /></div>
        <div>
          <b>Rows match when (all must hold)</b>
          {pairs.map((pair, i) => (
            <Toolbar key={i}>
              <select aria-label={`${ds.label} field`} value={pair[0]} onChange={(e) => setPairs(pairs.map((p, j) => (j === i ? [e.target.value, p[1]] : p)))}>
                <option value="">{ds.label} field…</option>
                {fields.map((f: any) => <option key={f.name} value={f.name}>{f.label}</option>)}
              </select>
              =
              <select aria-label={`${target?.label || "Related"} field`} value={pair[1]} onChange={(e) => setPairs(pairs.map((p, j) => (j === i ? [p[0], e.target.value] : p)))}>
                <option value="">{target?.label || "target"} field…</option>
                {targetFields.map((f: any) => <option key={f.name} value={f.name}>{f.label}</option>)}
              </select>
              <IconButton label="Remove condition" variant="text" onClick={() => setPairs(pairs.filter((_, j) => j !== i))}><X aria-hidden="true" /></IconButton>
            </Toolbar>
          ))}
          <Button variant="text" onClick={() => setPairs([...pairs, ["", ""]])}>+ Add condition</Button>
          <div className="muted small">
            A relationship matches equal fields, as in Apache Ossie. Logic involving a third dataset, a filter, or a non-equality rule?{" "}
            <Link path="studio/import" onClick={onCancel}>Save the SQL as a verified query</Link> instead.
          </div>
        </div>
        <div>
          <b>{t("How many {target} can one of the {base} match?")}</b>
          <div className="row gap wrap">
            <label className="check"><input type="radio" name="per" checked={!manyHere} onChange={() => setManyHere(false)} /> at most one</label>
            <label className="check"><input type="radio" name="per" checked={manyHere} onChange={() => setManyHere(true)} /> any number</label>
          </div>
          <b>{t("Can several {base} match the same {target} row?")}</b>
          <div className="row gap wrap">
            <label className="check"><input type="radio" name="shared" checked={shared} onChange={() => setShared(true)} /> yes</label>
            <label className="check"><input type="radio" name="shared" checked={!shared} onChange={() => setShared(false)} /> no, each is matched by one only</label>
            <Button size="small" onClick={check} disabled={!complete}>Check with data</Button>
          </div>
          {complete && <div className="muted small">Stored as <span className="mono">from: {shape().from}</span> (the many side), <span className="mono">to: {shape().to}</span>, {shape().cardinality.replaceAll("_", " ")}.</div>}
          {stats && (
            <div className="evidence">
              Observed: <b>{stats.observed_cardinality.replaceAll("_", " ")}</b> · {stats.unmatched_left} of {stats.left_rows} rows have no match (
              {(stats.unmatched_share * 100).toFixed(0)}%) · matches per row min {stats.matches_per_left.min}, avg {stats.matches_per_left.avg}, max{" "}
              {stats.matches_per_left.max}.{" "}
              {(stats.left_truncated || stats.right_truncated) && <>Measured on the first {stats.rows_limit.toLocaleString()} rows of each side.{" "}</>}
              <Button variant="text" onClick={() => setObserved(stats.observed_cardinality)}>Use observed</Button>
              <div className="muted small">Observed data is evidence; the cardinality you choose is your assertion and becomes a check.</div>
            </div>
          )}
        </div>
        <label className="check">
          <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
          When a question adds the related dataset's columns, keep rows with no match
        </label>
        <div className="muted small">
          Questions decide how to use a relationship: keep rows that have a match, keep rows that have none, or show the related rows.
          The answer's steps say when showing related rows changes what one row means.
        </div>
        <Field>
          Name
          <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={`${ds.label} to ${target?.label || "…"}`} />
        </Field>
        <Field>
          Business description
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} />
        </Field>
        <Toolbar>
          <Button variant="primary" onClick={save} disabled={!complete}>{proposed || (existing ? "Save to change set" : "Add to change set")}</Button>
          {existing && <DeleteButton kind="relationship" id={existing.name} label={existing.label || existing.name} onDeleted={() => onDone()} />}
          {onCancel && <Button onClick={onCancel}>Cancel</Button>}
        </Toolbar>
      </div>
  );
}
