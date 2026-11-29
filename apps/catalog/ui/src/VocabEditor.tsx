import { useEffect, useState } from "react";
import { useApp } from "./state";
import { CertBadges } from "./components";

const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

export function VocabEditor({ vocabId, unmapped = [], standalone = false }: { vocabId: string; unmapped?: string[]; standalone?: boolean }) {
  const { model, edit, user, proposed } = useApp();
  const vocab = model.elements.vocabulary[vocabId];
  const [draft, setDraft] = useState<any>(vocab);
  useEffect(() => { setDraft(vocab); }, [JSON.stringify(vocab)]);
  if (!vocab) return <div className="muted">Value set {vocabId} not found.</div>;
  const dirty = JSON.stringify(draft) !== JSON.stringify(vocab);
  const setVal = (i: number, patch: any) => setDraft({ ...draft, values: draft.values.map((v: any, j: number) => (j === i ? { ...v, ...patch } : v)) });
  const add = (literal = "") =>
    setDraft({ ...draft, values: [...draft.values, { id: (literal || `value_${draft.values.length + 1}`).toLowerCase(), label: literal, literals: literal ? [literal] : [], aliases: [] }] });

  return (
    <div className="vocab">
      {standalone && <div className="form narrow"><label>Name<input value={draft.label} onChange={e=>setDraft({...draft,label:e.target.value})}/></label>
        <label>Description<textarea value={draft.description} onChange={e=>setDraft({...draft,description:e.target.value})}/></label></div>}
      <div className="row between">
        <h4>
          {vocab.label} <span className="muted small mono">{vocab.id}</span>
        </h4>
        <CertBadges refKey={`vocabulary:${vocabId}`} kind="vocabulary" id={vocabId} />
      </div>
      <div className="grid-wrap tall"><table className="grid edit">
        <thead>
          <tr>
            <th>Business value</th>
            <th>Source literal(s)</th>
            <th>Aliases people use</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {draft.values.map((v: any, i: number) => (
            <tr key={i}>
              <td><input value={v.label} onChange={(e) => setVal(i, { label: e.target.value })} /></td>
              <td><input value={v.literals.join(", ")} onChange={(e) => setVal(i, { literals: split(e.target.value) })} className="mono" /></td>
              <td><input value={(v.aliases || []).join(", ")} onChange={(e) => setVal(i, { aliases: split(e.target.value) })} /></td>
              <td><button className="link" onClick={() => setDraft({ ...draft, values: draft.values.filter((_: any, j: number) => j !== i) })}>✕</button></td>
            </tr>
          ))}
        </tbody>
      </table></div>
      <div className="row gap wrap">
        <button className="link" onClick={() => add()}>+ Add value</button>
        {unmapped.map((u) => (
          <button key={u} className="chip warn" onClick={() => add(u)} title="Seen in data but not mapped">
            + map “{u}”
          </button>
        ))}
        <div className="spacer" />
        {(dirty || proposed) && (
          <>
            <button className="btn small" onClick={() => setDraft(vocab)}>Discard</button>
            <button className="btn small primary" disabled={!draft.label.trim()} onClick={() => edit("vocabulary", vocabId, draft, undefined,
              { needs_confirmation_by: user.role === "business_owner" ? null : "business_owner" })}>
              {proposed || "Save to change set"}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
