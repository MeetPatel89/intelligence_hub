import { Button, DataTable, Field, IconButton, SaveBar } from "./ui";
import { X } from "./ui/icons";
import { useEffect, useState } from "react";
import { useApp } from "./state";
import { CertBadges } from "./components";

const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

/** A value mapping: one row per stored code, with its business label and the words people use for it.
 *  Codes that share a label are answered together when a question names the label. */
export function VocabEditor({ vocabId, unmapped = [], standalone = false }: { vocabId: string; unmapped?: string[]; standalone?: boolean }) {
  const { model, edit, user, proposed } = useApp();
  const mapping = model.elements.value_mapping?.[vocabId];
  const [edited, setDraft] = useState<any>(mapping);
  useEffect(() => { setDraft(mapping); }, [JSON.stringify(mapping)]);
  if (!mapping) return <div className="muted">Value mapping {vocabId} not found.</div>;
  // The mapping can arrive after the first render (for example when an option creates it).
  const draft = edited?.name === mapping.name ? edited : mapping;
  const dirty = JSON.stringify(draft) !== JSON.stringify(mapping);
  const setVal = (i: number, patch: any) => setDraft({ ...draft, values: draft.values.map((v: any, j: number) => (j === i ? { ...v, ...patch } : v)) });
  const add = (code = "") => setDraft({ ...draft, values: [...draft.values, { value: code, label: code, description: "", synonyms: [] }] });
  const codes = draft.values.map((v: any) => String(v.value));
  const duplicate = codes.find((c: string, i: number) => c && codes.indexOf(c) !== i);

  return (
    <div className="vocab">
      {standalone && <div className="stack narrow"><Field>Name<input value={draft.label} onChange={e=>setDraft({...draft,label:e.target.value})}/></Field>
        <Field>Description<textarea value={draft.description} onChange={e=>setDraft({...draft,description:e.target.value})}/></Field></div>}
      <div className="row between">
        <h4>
          {mapping.label} <span className="muted small mono">{mapping.name}</span>
        </h4>
        <CertBadges refKey={`value_mapping:${vocabId}`} kind="value_mapping" id={vocabId} />
      </div>
      <DataTable editable dense tall>
        <thead>
          <tr>
            <th>Stored code</th>
            <th>Business label</th>
            <th>Synonyms people use</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {draft.values.map((v: any, i: number) => (
            <tr key={i}>
              <td><input aria-label="Stored code" value={String(v.value)} className="mono"
                onChange={(e) => setVal(i, { value: typeof v.value === "number" && /^-?\d+(\.\d+)?$/.test(e.target.value) ? Number(e.target.value) : e.target.value })} /></td>
              <td><input aria-label="Business label" value={v.label} onChange={(e) => setVal(i, { label: e.target.value })} /></td>
              <td><input aria-label="Synonyms" value={(v.synonyms || []).join(", ")} onChange={(e) => setVal(i, { synonyms: split(e.target.value) })} /></td>
              <td><IconButton label="Remove value" variant="text" size="small" onClick={() => setDraft({ ...draft, values: draft.values.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton></td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      <div className="row gap wrap">
        <Button variant="text" onClick={() => add()}>+ Add code</Button>
        {unmapped.map((u) => (
          <Button key={u} className="chip warn" onClick={() => add(u)} title="Seen in data but not mapped">
            + map “{u}”
          </Button>
        ))}
      </div>
      {duplicate && <div className="small err-text">Code {duplicate} is listed twice.</div>}
      {(dirty || proposed) && (
          <SaveBar message={dirty ? "Unsaved edits" : undefined}>
            <Button size="small" onClick={() => setDraft(mapping)}>Discard</Button>
            <Button variant="primary" size="small" disabled={!draft.label.trim() || !!duplicate} onClick={() => edit("value_mapping", vocabId, draft, undefined,
              { needs_confirmation_by: user.role === "business_owner" ? null : "business_owner" })}>
              {proposed || "Save to change set"}
            </Button>
          </SaveBar>
        )}
    </div>
  );
}
