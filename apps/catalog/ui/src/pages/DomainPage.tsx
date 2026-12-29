import { Badge, Button, Card, Disclosure, EmptyState, Field, Link, ListRow, Page, PageHeader, SaveBar, Toolbar } from "../ui";
import { useEffect, useId, useRef, useState } from "react";
import { api, ApiError, qs } from "../api";
import { useApp } from "../state";
import { CertBadges } from "../components";
import { DeleteButton } from "../DeleteObject";
import { datasetsOf, valueCount } from "../model";
import { ModelPicker } from "../ModelPicker";
import type { SearchHit } from "../search";
import { ListFilter, ListMore, useWindow } from "../lists";
import { ReviewBanner, useReview } from "../trust";
import { count } from "./dataset/shared";
import { DescribeButton } from "./dictionary/Fill";

/** The lists of a domain's objects that are not datasets, each with its page, for what is left to review. */
const REVIEWED_ON: [kind: string, page: string, one: string, many: string][] = [
  ["relationship", "relationships", "relationship", "relationships"], ["metric", "metrics", "metric", "metrics"],
  ["value_mapping", "values", "value mapping", "value mappings"], ["verified_query", "queries", "verified query", "verified queries"],
];

export function DomainPage() {
  const { model, edit, csId, setCsId, toast, refreshAll, domain: domainId, go, status } = useApp();
  const review = useReview()?.domains.find(one => one.name === domainId);
  const domain: any = model.elements.domain[domainId];
  const uploadInput = useRef<HTMLInputElement>(null);
  const [uploaded, setUploaded] = useState<any>(null);
  const [d, setD] = useState<any>(domain);
  const idHint = useId();
  const [exampleQuestions, setExampleQuestions] = useState<string | null>(null);
  const resetDraft = () => {
    setD(domain);
    setExampleQuestions(null);
  };
  useEffect(resetDraft, [JSON.stringify(domain)]);
  const ai = d?.ai_context || {};
  const savedExamples: string[] = ai.examples ?? [];
  const savedExamplesText = savedExamples.join("\n");
  const draftExamples = exampleQuestions !== null && exampleQuestions !== savedExamplesText
    ? exampleQuestions.split("\n").filter(question => question.trim())
    : savedExamples;
  const draft = JSON.stringify(draftExamples) === JSON.stringify(savedExamples)
    ? d
    : { ...d, ai_context: { ...ai, examples: draftExamples } };
  const dirty = JSON.stringify(draft) !== JSON.stringify(domain);
  const datasets: any[] = datasetsOf(model, domainId);
  // Value mappings belong to a domain. Show this domain's and any other domain's mapping its fields use.
  const usedVocabs = new Set(datasets.flatMap((ds: any) => model.summary?.dataset?.[ds.name]?.value_mappings || []));
  // The default field is stored as dataset.field and chosen from a searched list of the domain's fields.
  const fieldOption = (hit: SearchHit) => ({ value: hit.ref.slice("dataset:".length).replace("/fields/", "."), label: hit.label });
  const fieldLabel = (value: string) => {
    const [dataset, field] = value.split(".");
    return `${model.elements.dataset?.[dataset]?.label || dataset} › ${field}`;
  };
  const mappings: any[] = Object.values(model.elements.value_mapping || {});
  const vocabIds = mappings.filter((v: any) => v.domain === domainId || usedVocabs.has(v.name)).map((v: any) => v.name);
  const otherIds = mappings.filter((v: any) => !vocabIds.includes(v.name)).map((v: any) => v.name);
  const setAi = (patch: any) => setD({ ...d, ai_context: { instructions: "", synonyms: [], examples: [], ...ai, ...patch } });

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

  if (!domain || !d) return <Page><PageHeader title="Domain & concepts" /><EmptyState>No domain.</EmptyState></Page>;
  return (
    <Page>
      <PageHeader title={domain.label} actions={<>
        <CertBadges refKey={`domain:${domain.name}`} />
        {status.llm?.configured && datasets.length > 0 && <DescribeButton scope={{ domains: [domain.name] }} where={domain.label} />}
        <DeleteButton kind="domain" id={domain.name} label={domain.label} onDeleted={cs => go(`changesets/${cs}`)} />
      </>} />
      {review && <ReviewBanner unreviewed={review.unreviewed} total={review.total} origins={review.origins} where={domain.label}>
        {review.datasets.unreviewed > 0 && <Link variant="default" size="small" path="datasets?show=unreviewed">
          Review {count(review.datasets.unreviewed, "dataset")}</Link>}
        {REVIEWED_ON.map(([kind, page, one, many]) => {
          const waiting = Object.values<any>(model.elements[kind] || {})
            .filter(body => body.domain === domainId && model.certifications?.[`${kind}:${body.name}`]?.state === "unreviewed").length;
          return waiting > 0 && <Link key={kind} variant="default" size="small" path={`${page}?show=unreviewed`}>Review {count(waiting, one, many)}</Link>;
        })}
      </ReviewBanner>}
      <div className="stack narrow">
        <Field>Purpose<textarea rows={2} value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} /></Field>
        <div className="small">
          Owners — business: <b>{d.owners.business.join(", ")}</b> · developer: <b>{d.owners.developer.join(", ")}</b> · reviewer: <b>{d.owners.reviewer.join(", ")}</b>
        </div>
        <div className="field">
          <span className="field-label">Default field for IDs in questions</span>
          <ModelPicker label="Default field for IDs in questions" describedBy={idHint} kinds="field" domain={domainId} empty="No default field"
            option={fieldOption} chosenLabel={fieldLabel} value={d.identifier_default?.field || ""}
            onChange={(field: string) => setD({ ...d, identifier_default: field ? { ...(d.identifier_default || { pattern: "", example: "" }), field } : null })} />
          <small id={idHint} className="muted">Choose which field to look up when a question gives an ID without naming its field, as in “Fetch licenses for 10000049.”</small>
        </div>
        <Field label="ID pattern (regular expression)" hint={<>
          The whole ID must match for the default to apply. For example, <code>{"\\d{8}"}</code> matches <code>10000049</code>.
          {d.identifier_default?.example && <> This domain’s example ID is <code>{d.identifier_default.example}</code>.</>}
        </>}>
          {hintId => <input aria-describedby={hintId} className="mono" disabled={!d.identifier_default}
            value={d.identifier_default?.pattern || ""} onChange={e => setD({ ...d, identifier_default: { ...d.identifier_default, pattern: e.target.value } })} />}
        </Field>
        <Field label="Example questions (one per line)" hint="AI context: questions people ask in this domain.">
          {hintId => <textarea aria-describedby={hintId} rows={4} value={exampleQuestions ?? savedExamplesText}
            onChange={e => setExampleQuestions(e.target.value)} />}
        </Field>
        <Field label="Instructions for agents" hint="AI context: reviewed guidance agents follow when they answer questions in this domain.">
          {hintId => <textarea aria-describedby={hintId} rows={4} value={ai.instructions || ""}
            onChange={(e) => setAi({ instructions: e.target.value })} />}
        </Field>
        {dirty && <SaveBar message="Unsaved edits"><Button size="small" onClick={resetDraft}>Discard</Button>
          <Button variant="primary" size="small" onClick={() => edit("domain", domain.name, draft, undefined, { needs_confirmation_by: "reviewer" })}>Save to change set</Button></SaveBar>}
      </div>

      <div className="section-heading"><h3>Value mappings</h3>
        <Link variant="default" size="small" path="values?new=1">+ Value mapping</Link></div>
      <div className="muted small">Business labels for stored codes, and the words people use for them. Several codes can share a label.
        The quickest way to add one is from a field's values, on its dataset's Fields tab.</div>
      {datasets.length === 0 && <Card as="div" className="small">This domain has no datasets yet. <Link path="technical">Publish a table from the Technical catalog</Link> — it is created in this domain.</Card>}
      {vocabIds.length > 0 && <MappingList ids={vocabIds} />}
      {otherIds.length > 0 && (
        <Disclosure title={`Value mappings of other domains (${otherIds.length})`}>
          <MappingList ids={otherIds} />
        </Disclosure>
      )}

      <h3>Model as code</h3>
      <Toolbar>
        <Link variant="default" href={`/api/export.zip${qs({ cs: csId })}`}>Download catalog (YAML zip)</Link>
        {Object.values<any>(model.elements.dataset || {}).some(ds => ds.domain === domainId) &&
          <Link variant="default" href={`/api/ossie/${encodeURIComponent(domainId)}${qs({ cs: csId })}`}
            title="One strict Apache Ossie semantic model; catalog-only keys travel in nonportable_extensions">Download as Apache Ossie</Link>}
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

function MappingList({ ids }: { ids: string[] }) {
  const { model } = useApp();
  const first = (id: string): any[] => model.summary?.value_mapping?.[id]?.first_values || [];
  const list = useWindow(ids, id => [model.elements.value_mapping[id]?.label, id]);
  return <div className="stack"><ListFilter list={list} label="Find a value mapping" />
  {list.visible.length > 0 && <Card as="div" className="flush">{list.visible.map(id => {
    const m = model.elements.value_mapping[id];
    return <ListRow key={id}>
      <span className="grow"><Link path={`values/${id}`}>{m.label}</Link>{" "}
        <span className="small muted">{first(id).map((v: any) => `${v.value} = ${v.label}`).join(" · ")}{valueCount(model, m) > first(id).length ? ` · ${valueCount(model, m) - first(id).length} more` : ""}</span></span>
      <CertBadges refKey={`value_mapping:${id}`} compact allowCertify={false} />
    </ListRow>;
  })}</Card>}
  <ListMore list={list} noun="value mappings" /></div>;
}
