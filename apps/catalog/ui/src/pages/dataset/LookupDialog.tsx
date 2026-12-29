import { useState, type FormEvent } from "react";
import { Button, Field, Link, LoadState, Toolbar } from "../../ui";
import { Dialog } from "../../ui/Dialog";
import { useApp, useWhole } from "../../state";
import { freeName, lookupPaths, slug, TIME_TYPES } from "../../model";

/** Add a lookup field, or point an existing one somewhere else: pick the related dataset, then the field to read.
 *  A lookup follows relationships that each reach one row, so only those are offered. The new field takes its
 *  label, data type and value mapping from the field it reads. */
export function LookupDialog({ d, current, taken, onPick, onClose }: {
  d: any; current?: any; taken: (name: string) => boolean; onPick: (field: any) => void; onClose: () => void;
}) {
  const { model, routePath } = useApp();
  const paths = lookupPaths(model, d.name);
  const key = (via: string[]) => via.join("/");
  const [picked, setPicked] = useState<string>(current ? key(current.lookup.via) : paths[0] ? key(paths[0].via) : "");
  const [name, setName] = useState<string>(current?.lookup.field ?? "");
  const path = paths.find(p => key(p.via) === picked);
  const end = useWhole("dataset", path?.end);
  const read = end?.fields?.find((f: any) => f.name === name);
  const title = current ? `Change where “${current.label}” is looked up` : "Add a lookup field";

  if (!paths.length) return <Dialog title={title} onClose={onClose}>
    <p>A lookup field reads a value from the one row of another dataset that each {d.label} row belongs to.</p>
    <p>No relationship from {d.label} reaches one row of another dataset yet. Add a relationship that is many-to-one
      from {d.label} (or one-to-one) on its <Link path={routePath(`datasets/${d.name}?tab=Relationships`)}>Relationships</Link> tab,
      then add the field.</p>
    <Toolbar className="dialog-actions"><Button data-dialog-focus onClick={onClose}>Close</Button></Toolbar>
  </Dialog>;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!path || !read) return;
    const lookup = { via: path.via, field: read.name };
    const copied = { datatype: read.datatype ?? null, value_mapping: read.value_mapping ?? null };
    onPick(current ? { lookup, ...copied } : {
      name: freeName(slug(`${end.name}_${read.name}`), taken), label: `${end.label} › ${read.label}`,
      description: `${read.label} of the ${end.label} row this row belongs to.`, lookup,
      ...(read.datatype && { datatype: read.datatype, ...(TIME_TYPES.includes(read.datatype) && { dimension: { is_time: true } }) }),
      ...(read.value_mapping && { value_mapping: read.value_mapping }),
    });
  };
  const steps = path ? path.via.map(v => model.elements.relationship?.[v]?.label || v) : [];

  return <Dialog title={title} onClose={onClose}>
    <form onSubmit={submit} className="stack">
      <p className="small muted">Each {d.label} row reads the value from the one row it belongs to. Nothing is copied: the
        value is read when a question uses the field.</p>
      <Field label="Look up from" hint={path && `Follows ${steps.join(", then ")}.`}>
        {hintId => <select data-dialog-focus aria-describedby={hintId} value={picked}
          onChange={e => { setPicked(e.target.value); setName(""); }}>
          {paths.map(p => <option key={key(p.via)} value={key(p.via)}>{p.label}</option>)}
        </select>}
      </Field>
      {end === undefined ? <LoadState label="Loading fields…" />
        : !end ? <p className="err-text small">That dataset is not in this change set.</p>
        : <Field label="Field to read">
          <select required value={name} onChange={e => setName(e.target.value)}>
            <option value="">Choose a field of {end.label}…</option>
            {end.fields.map((f: any) => <option key={f.name} value={f.name}>{f.label}</option>)}
          </select>
        </Field>}
      {read && <p className="small" role="status">{current ? current.label : `${end.label} › ${read.label}`} will show{" "}
        <b>{read.label}</b> of {end.label}{read.datatype ? `, as ${read.datatype}` : ""}
        {read.value_mapping ? ", with its value labels" : ""}.</p>}
      <Toolbar className="dialog-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={!read}>{current ? "Change lookup" : "Add lookup field"}</Button>
      </Toolbar>
    </form>
  </Dialog>;
}
