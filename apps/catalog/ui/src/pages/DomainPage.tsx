import { Button, Card, EmptyState, Field, Link, Page, PageHeader, SaveBar, Toolbar } from "../ui";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, qs } from "../api";
import { useApp } from "../state";
import { Badge, CertBadges, Collapsible } from "../components";
import { VocabEditor } from "../VocabEditor";

export function DomainPage() {
  const { model, edit, csId, setCsId, toast, refreshAll, domain: domainId } = useApp();
  const domain: any = model.elements.domain[domainId];
  const uploadInput = useRef<HTMLInputElement>(null);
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

  if (!domain) return <Page><EmptyState>No domain.</EmptyState></Page>;
  return (
    <Page>
      <PageHeader title={domain.label} actions={<CertBadges refKey={`domain:${domain.id}`} />} />
      <div className="stack narrow">
        <Field>Purpose<textarea rows={2} value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} /></Field>
        <div className="small">
          Owners — business: <b>{d.owners.business.join(", ")}</b> · developer: <b>{d.owners.developer.join(", ")}</b> · reviewer: <b>{d.owners.reviewer.join(", ")}</b>
        </div>
        <div className="cluster">
          <Field label="Default field for a bare identifier" hint="The answer shows when this default applies. A question that names an identifier field uses that field.">
            {hintId => <select aria-describedby={hintId} value={d.identifier_default?.field || ""}
              onChange={e => setD({ ...d, identifier_default: e.target.value ? { ...(d.identifier_default || { pattern: "", example: "" }), field: e.target.value } : null })}>
              <option value="">(no default — always ask)</option>
              {fields.map(f => <option key={f.ref} value={f.ref}>{f.label}</option>)}
            </select>}
          </Field>
          <Field label="When it matches" hint={d.identifier_default?.example && `e.g. “${d.identifier_default.example}”`}>
            {hintId => <input aria-describedby={d.identifier_default?.example ? hintId : undefined} className="mono" disabled={!d.identifier_default}
              value={d.identifier_default?.pattern || ""} onChange={e => setD({ ...d, identifier_default: { ...d.identifier_default, pattern: e.target.value } })} />}
          </Field>
        </div>
        <Field>
          Example questions (one per line)
          <textarea rows={4} value={d.example_questions.join("\n")} onChange={(e) => setD({ ...d, example_questions: e.target.value.split("\n").filter(Boolean) })} />
        </Field>
        {dirty && <SaveBar message="Unsaved edits"><Button size="small" onClick={() => setD(domain)}>Discard</Button>
          <Button variant="primary" size="small" onClick={() => edit("domain", domain.id, d)}>Save to change set</Button></SaveBar>}
      </div>

      <h3>Value sets</h3>
      <div className="muted small">Shared business vocabularies: canonical values, the source literals they map to, and the words people use.</div>
      {datasets.length === 0 && <Card as="div" className="small">This domain has no datasets yet. <Link path="technical">Publish a table from the Technical catalog</Link> — it is created in this domain.</Card>}
      {vocabIds.filter((v) => usedVocabs.has(v)).map((v) => <Card as="div" key={v}><VocabEditor vocabId={v} /></Card>)}
      {vocabIds.some((v) => !usedVocabs.has(v)) && (
        <Collapsible title={`Value sets not used by this domain (${vocabIds.filter((v) => !usedVocabs.has(v)).length}) — shared with other domains`}>
          {vocabIds.filter((v) => !usedVocabs.has(v)).map((v) => <Card as="div" key={v}><VocabEditor vocabId={v} /></Card>)}
        </Collapsible>
      )}

      <h3>Conventions (reviewed guidance memory)</h3>
      {conventions.map((c) => <ConventionRow key={c.id} c={c} />)}
      <Button variant="text" onClick={() => edit("convention", `conv_${Date.now() % 100000}`, { id: `conv_${Date.now() % 100000}`, domain: domain.id, text: "New convention" })}>+ Add convention</Button>

      <h3>Model as code</h3>
      <Toolbar>
        <Link variant="default" href={`/api/export.zip${qs({ cs: csId })}`}>Download catalog (YAML zip)</Link>
        <Button onClick={() => uploadInput.current?.click()}>Upload YAML / JSON / zip</Button>
        <input ref={uploadInput} type="file" hidden accept=".yaml,.yml,.json,.zip"
          onChange={e => e.target.files?.[0] && upload(e.target.files[0])} />
        <Link variant="default" href="/api/schema" target="_blank">JSON Schema</Link>
      </Toolbar>
      {uploaded && (
        <Card as="div" className="small">
          <b>Upload → {uploaded.change_set_id}</b> (compared with v{uploaded.base_version}): {uploaded.proposals.length} proposal(s)
          {uploaded.conflicts.length > 0 && <> · <Badge kind="err">{uploaded.conflicts.length} conflict(s)</Badge> the same attribute was changed in the catalog since that version</>}
          {uploaded.renames.map((r: any) => <div key={r.ref}><Badge kind="warn">probable rename</Badge> <span className="mono">{r.from}</span> → <span className="mono">{r.to}</span> ({r.kind})</div>)}
          <div><Link path={`changesets/${uploaded.change_set_id}`}>Review, resolve and publish</Link></div>
        </Card>
      )}
      <div className="muted small">Uploads become a change set. Long SQL is kept in <span className="mono">sql/*.sql</span> files next to the YAML. Files missing from an upload are not deleted (use <span className="mono">deleted: true</span>). Unknown keys are rejected.</div>
    </Page>
  );
}

function ConventionRow({ c }: { c: any }) {
  const { edit } = useApp();
  const [text, setText] = useState(c.text);
  useEffect(() => { setText(c.text); }, [c.text]);
  return (
    <Card as="div" className="row gap">
      <textarea className="grow" rows={2} value={text} onChange={(e) => setText(e.target.value)} />
      {text !== c.text && <Button variant="primary" size="small" onClick={() => edit("convention", c.id, { ...c, text }, undefined, { needs_confirmation_by: "reviewer" })}>Save</Button>}
    </Card>
  );
}
