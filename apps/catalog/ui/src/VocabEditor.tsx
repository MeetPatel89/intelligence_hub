import { Button, DataTable, Field, IconButton, LoadState, SaveBar, Toolbar } from "./ui";
import { X } from "./ui/icons";
import { Tokens } from "./ui/Tokens";
import { useEffect, useState } from "react";
import { useApp, useWhole } from "./state";
import { CertBadges } from "./components";

type Seen = { value: any; count: number };

/** A value mapping: one row per stored code, with its business label and the words people use for it.
 *  Codes that share a label are answered together when a question names the label.
 *
 *  `unmapped` lists codes seen in the data but not listed (with row counts when known), `counts` gives the rows per
 *  code. `embedded` drops the heading and saves with an inline button, for use inside another object's page. */
export function VocabEditor({ vocabId, unmapped = [], counts, standalone = false, embedded = false }: {
  vocabId: string; unmapped?: (string | Seen)[]; counts?: Record<string, number>; standalone?: boolean; embedded?: boolean;
}) {
  const { model, edit, user, proposed } = useApp();
  const mapping = useWhole("value_mapping", vocabId);
  const [edited, setDraft] = useState<any>(mapping);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setDraft(mapping); }, [JSON.stringify(mapping)]);
  if (mapping === undefined) return <LoadState label="Loading values…" />;
  if (!mapping) return <div className="muted">Value mapping {vocabId} not found.</div>;
  // The mapping can arrive after the first render (for example when an option creates it).
  const draft = edited?.name === mapping.name ? edited : mapping;
  const dirty = JSON.stringify(draft) !== JSON.stringify(mapping);
  const setVal = (i: number, patch: any) => setDraft({ ...draft, values: draft.values.map((v: any, j: number) => (j === i ? { ...v, ...patch } : v)) });
  const add = (...codes: any[]) => setDraft({ ...draft, values: [...draft.values,
    ...(codes.length ? codes : [""]).map(code => ({ value: code, label: String(code), description: "", synonyms: [] }))] });
  const codes = draft.values.map((v: any) => String(v.value));
  const duplicate = codes.find((c: string, i: number) => c && codes.indexOf(c) !== i);
  const seen: Seen[] = unmapped.map(u => (typeof u === "object" ? u : { value: u, count: NaN }))
    .filter(u => !codes.includes(String(u.value)));
  const save = async () => {
    setBusy(true);
    try {
      await edit("value_mapping", vocabId, draft, undefined, { needs_confirmation_by: user.role === "business_owner" ? null : "business_owner" });
    } finally { setBusy(false); }
  };
  const canSave = !busy && !!draft.label.trim() && !duplicate;
  const rows = (code: any) => counts?.[String(code)];

  return (
    <div className="vocab">
      {standalone && <div className="stack narrow"><Field>Name<input value={draft.label} onChange={e => setDraft({ ...draft, label: e.target.value })} /></Field>
        <Field>Description<textarea value={draft.description} onChange={e => setDraft({ ...draft, description: e.target.value })} /></Field></div>}
      {/* Standalone, the page or panel around it already names the mapping. */}
      {!embedded && !standalone && <div className="row between">
        <h4>
          {mapping.label} <span className="muted small mono">{mapping.name}</span>
        </h4>
        <CertBadges refKey={`value_mapping:${vocabId}`} />
      </div>}
      {standalone && <div><CertBadges refKey={`value_mapping:${vocabId}`} /></div>}
      <DataTable editable dense tall aria-label={`Codes of ${mapping.label}`}>
        <thead>
          <tr>
            <th>Stored code</th>
            <th>Business label</th>
            <th>Synonyms people use</th>
            {counts && <th className="numeric">Rows</th>}
            <th />
          </tr>
        </thead>
        <tbody>
          {draft.values.map((v: any, i: number) => (
            <tr key={i}>
              <td><input aria-label="Stored code" value={String(v.value)} className="mono"
                onChange={(e) => setVal(i, { value: typeof v.value === "number" && /^-?\d+(\.\d+)?$/.test(e.target.value) ? Number(e.target.value) : e.target.value })} /></td>
              <td><input aria-label={`Business label for ${v.value}`} value={v.label} onChange={(e) => setVal(i, { label: e.target.value })} /></td>
              <td><Tokens label={`Synonyms for ${v.value}`} free values={v.synonyms || []} onChange={synonyms => setVal(i, { synonyms })} placeholder="add a word" /></td>
              {counts && <td className="numeric muted">{rows(v.value)?.toLocaleString() ?? "—"}</td>}
              <td><IconButton label="Remove value" variant="text" size="small" onClick={() => setDraft({ ...draft, values: draft.values.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton></td>
            </tr>
          ))}
          {!draft.values.length && <tr><td colSpan={counts ? 5 : 4} className="muted">No codes yet.</td></tr>}
        </tbody>
      </DataTable>
      <div className="row gap wrap">
        <Button variant="text" onClick={() => add()}>+ Add code</Button>
        {seen.slice(0, 12).map((u) => (
          <Button key={String(u.value)} className="chip warn" onClick={() => add(u.value)} title="Seen in the data but not mapped">
            + map “{String(u.value)}”{Number.isFinite(u.count) && <span className="muted"> {u.count.toLocaleString()} rows</span>}
          </Button>
        ))}
        {seen.length > 1 && <Button variant="text" onClick={() => add(...seen.map(u => u.value))}>Map all {seen.length}</Button>}
      </div>
      {duplicate && <div className="small err-text">Code {duplicate} is listed twice.</div>}
      {embedded ? (dirty && <Toolbar className="inline-save">
        <span className="grow small">Unsaved changes to {mapping.label}</span>
        <Button size="small" onClick={() => setDraft(mapping)}>Discard</Button>
        <Button variant="primary" size="small" disabled={!canSave} onClick={save}>Save mapping</Button>
      </Toolbar>) : (dirty || proposed) && (
        <SaveBar message={dirty ? "Unsaved edits" : undefined}>
          <Button size="small" onClick={() => setDraft(mapping)}>Discard</Button>
          <Button variant="primary" size="small" disabled={!canSave} onClick={save}>{proposed || "Save to change set"}</Button>
        </SaveBar>
      )}
    </div>
  );
}
