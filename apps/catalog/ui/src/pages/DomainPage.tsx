import { useEffect, useState } from "react";
import { api, ApiError, qs } from "../api";
import { useApp } from "../state";
import { Badge, CertBadges, Collapsible } from "../components";
import { VocabEditor } from "../VocabEditor";

export function DomainPage() {
  const { model, edit, csId, setCsId, toast, refreshAll, domain: domainId, go } = useApp();
  const domain: any = model.elements.domain[domainId];
  const [uploaded, setUploaded] = useState<any>(null);
  const [d, setD] = useState<any>(domain);
  useEffect(() => { setD(domain); }, [JSON.stringify(domain)]);
  const dirty = JSON.stringify(d) !== JSON.stringify(domain);
  const datasets: any[] = Object.values(model.elements.dataset).filter((ds: any) => ds.domain === domainId);
  const fields = datasets.flatMap((ds: any) => ds.fields.map((f: any) => ({ ref: `${ds.id}.${f.id}`, label: `${ds.label} › ${f.label}` })));
  const conventions: any[] = Object.values(model.elements.convention).filter((c: any) => !c.domain || c.domain === domainId);
  // Value sets are shared; show the ones this domain's fields use, the rest collapsed below.
  const usedVocabs = new Set(datasets.flatMap((ds: any) => ds.fields.map((f: any) => f.values).filter(Boolean)));
  const vocabIds = Object.keys(model.elements.vocabulary);

  const upload = async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    if (model.published_version) fd.append("base_version", String(model.published_version));
    try {
      const r = await api.post("/api/import", fd);
      setCsId(r.change_set_id);
      setUploaded(r);
      toast(`${r.proposals.length} proposal(s), ${r.conflicts.length} conflict(s) in ${r.change_set_id}`);
      refreshAll();
    } catch (e: any) {
      toast(e instanceof ApiError && e.body?.errors ? e.body.errors.map((x: any) => `${x.file}: ${x.message}`).join("; ") : e.message, "err");
    }
  };

  if (!domain) return <div className="page muted">No domain.</div>;
  return (
    <div className="page">
      <div className="row between">
        <h2>{domain.label}</h2>
        <CertBadges refKey={`domain:${domain.id}`} />
      </div>
      <div className="form narrow">
        <label>Purpose<textarea rows={2} value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} /></label>
        <div className="small">
          Owners — business: <b>{d.owners.business.join(", ")}</b> · developer: <b>{d.owners.developer.join(", ")}</b> · reviewer: <b>{d.owners.reviewer.join(", ")}</b>
        </div>
        <label>
          Default field for a bare identifier {d.identifier_default?.example && <span>(e.g. “{d.identifier_default.example}”)</span>}
          <div className="row gap">
            <select value={d.identifier_default?.field || ""} onChange={(e) => setD({ ...d, identifier_default: e.target.value ? { ...(d.identifier_default || { pattern: "", example: "" }), field: e.target.value } : null })}>
              <option value="">(no default — always ask)</option>
              {fields.map((f) => <option key={f.ref} value={f.ref}>{f.label}</option>)}
            </select>
            <span className="small">when it matches</span>
            <input className="mono" disabled={!d.identifier_default} value={d.identifier_default?.pattern || ""} onChange={(e) => setD({ ...d, identifier_default: { ...d.identifier_default, pattern: e.target.value } })} />
          </div>
          <span className="muted small">The answer shows when this default applies. A question that names an identifier field uses that field.</span>
        </label>
        <label>
          Example questions (one per line)
          <textarea rows={4} value={d.example_questions.join("\n")} onChange={(e) => setD({ ...d, example_questions: e.target.value.split("\n").filter(Boolean) })} />
        </label>
        {dirty && <div className="savebar">Unsaved edits <button className="btn small" onClick={() => setD(domain)}>Discard</button>
          <button className="btn small primary" onClick={() => edit("domain", domain.id, d)}>Save to change set</button></div>}
      </div>

      <h3>Value sets</h3>
      <div className="muted small">Shared business vocabularies: canonical values, the source literals they map to, and the words people use.</div>
      {datasets.length === 0 && <div className="card small">This domain has no datasets yet. <a onClick={() => go("technical")}>Publish a table from the Technical catalog</a> — it is created in this domain.</div>}
      {vocabIds.filter((v) => usedVocabs.has(v)).map((v) => <div key={v} className="card"><VocabEditor vocabId={v} /></div>)}
      {vocabIds.some((v) => !usedVocabs.has(v)) && (
        <Collapsible title={`Value sets not used by this domain (${vocabIds.filter((v) => !usedVocabs.has(v)).length}) — shared with other domains`}>
          {vocabIds.filter((v) => !usedVocabs.has(v)).map((v) => <div key={v} className="card"><VocabEditor vocabId={v} /></div>)}
        </Collapsible>
      )}

      <h3>Conventions (reviewed guidance memory)</h3>
      {conventions.map((c) => <ConventionRow key={c.id} c={c} />)}
      <button className="link" onClick={() => edit("convention", `conv_${Date.now() % 100000}`, { id: `conv_${Date.now() % 100000}`, domain: domain.id, text: "New convention" })}>+ Add convention</button>

      <h3>Model as code</h3>
      <div className="row gap">
        <a className="btn" href={`/api/export.zip${qs({ cs: csId })}`}>Download catalog (YAML zip)</a>
        <label className="btn">
          Upload YAML / JSON / zip
          <input type="file" hidden accept=".yaml,.yml,.json,.zip" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        </label>
        <a className="btn" href="/api/schema" target="_blank">JSON Schema</a>
      </div>
      {uploaded && (
        <div className="card small">
          <b>Upload → {uploaded.change_set_id}</b> (compared with v{uploaded.base_version}): {uploaded.proposals.length} proposal(s)
          {uploaded.conflicts.length > 0 && <> · <Badge kind="err">{uploaded.conflicts.length} conflict(s)</Badge> the same attribute was changed in the catalog since that version</>}
          {uploaded.renames.map((r: any) => <div key={r.ref}><Badge kind="warn">probable rename</Badge> <span className="mono">{r.from}</span> → <span className="mono">{r.to}</span> ({r.kind})</div>)}
          <div><a onClick={() => go(`changesets/${uploaded.change_set_id}`)}>Review, resolve and publish</a></div>
        </div>
      )}
      <div className="muted small">Uploads become a change set. Long SQL is kept in <span className="mono">sql/*.sql</span> files next to the YAML. Files missing from an upload are not deleted (use <span className="mono">deleted: true</span>). Unknown keys are rejected.</div>
    </div>
  );
}

function ConventionRow({ c }: { c: any }) {
  const { edit } = useApp();
  const [text, setText] = useState(c.text);
  useEffect(() => { setText(c.text); }, [c.text]);
  return (
    <div className="row gap card">
      <textarea className="grow" rows={2} value={text} onChange={(e) => setText(e.target.value)} />
      {text !== c.text && <button className="btn small primary" onClick={() => edit("convention", c.id, { ...c, text }, undefined, { needs_confirmation_by: "reviewer" })}>Save</button>}
    </div>
  );
}
