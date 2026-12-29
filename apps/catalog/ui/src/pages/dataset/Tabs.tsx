import { useState } from "react";
import { Badge, Button, Card, EmptyState, Link, ListRow, LoadState, Tabs } from "../../ui";
import { CodeEditor } from "../../ui/CodeEditor";
import { Check, MessageSquare } from "../../ui/icons";
import { api, qs } from "../../api";
import { useApp, useLoad } from "../../state";
import { CertBadges, CheckedIssues, ChecksSummary, RunChecks } from "../../components";
import { ObjectCode } from "../../ObjectPanel";
import { RelationshipDialog, relationshipSentence } from "../../RelationshipDialog";
import { relationshipsOf } from "../../model";
import { CreateMappingButton, MappedValues, useCreateMapping, useProfile } from "./mappings";
import type { TabProps } from "./shared";

/** Every mapped field with its codes and the data beside them, and a way to map one more field. */
export function Values({ d, setD, kind }: TabProps) {
  const { model, routePath } = useApp();
  const { create, busy } = useCreateMapping(kind, d, setD);
  const mapped = d.fields.filter((f: any) => f.value_mapping);
  const unmapped = d.fields.filter((f: any) => !f.value_mapping);
  const [pick, setPick] = useState("");
  const target = unmapped.find((f: any) => f.name === pick) || unmapped[0];
  return (
    <div className="stack">
      <p className="muted small">Business labels for codes stored in the source. Questions use the labels and synonyms; queries use the codes.</p>
      {!mapped.length && <EmptyState>No field has a value mapping yet. A mapping shows stored codes (like 7011) to people and agents as business labels (Terminated).</EmptyState>}
      {mapped.map((f: any) => <section key={f.name} className="values-block" aria-label={`Values of ${f.label}`}>
        <div className="row between wrap gap">
          <h3>{f.label} <span className="mono small muted">{f.name}</span></h3>
          <span className="small">
            <Link path={routePath(`values/${f.value_mapping}`)}>{model.elements.value_mapping?.[f.value_mapping]?.label || f.value_mapping}</Link>{" "}
            <CertBadges refKey={`value_mapping:${f.value_mapping}`} compact allowCertify={false} />
          </span>
        </div>
        <FieldValues kind={kind} d={d} field={f} />
      </section>)}
      {unmapped.length > 0 && <div className="row gap wrap add-mapping">
        <span className="small">Map another field:</span>
        <select aria-label="Field to map" value={target?.name || ""} onChange={e => setPick(e.target.value)}>
          {unmapped.map((f: any) => <option key={f.name} value={f.name}>{f.label}</option>)}
        </select>
        {target && <CreateMappingButton field={target} busy={busy} onCreate={() => create(target)} />}
      </div>}
    </div>
  );
}

function FieldValues({ kind, d, field }: { kind: string; d: any; field: any }) {
  const { profile, error } = useProfile(kind, d, field);
  return <MappedValues field={field} profile={profile} error={error} />;
}

export function Relationships({ ds }: TabProps) {
  const { model, user, route, selection, setSelection, openAssistant } = useApp();
  const [dialog, setDialog] = useState<any>(null);
  const related = relationshipsOf(model, ds.name);
  // The same editor in Studio discusses its source query and the object being edited.
  const canAsk = route.page === "datasets" && user.role !== "viewer";
  const selected = canAsk && selection?.kind === "relationship" ? selection.id : null;
  const discuss = (id: string) => {
    setSelection({ kind: "relationship", id });
    openAssistant();
  };
  return (
    <div className="stack">
      <div className="row between wrap gap">
        <span className="muted small">How this dataset joins others. Questions follow these to combine datasets.</span>
        <Button size="small" onClick={() => setDialog({ dsId: ds.name })}>+ Relationship</Button>
      </div>
      {related.length === 0 ? <EmptyState>No relationships yet. Add one here, or drag between fields in the Model view.</EmptyState> :
        <Card as="div" className="flush">
          {related.map(({ rel: r }) => (
            <ListRow key={r.name} id={"catalog-relationships/" + r.name} tabIndex={-1}
              className="relationship-row" role="group" aria-label={r.label} aria-current={selected === r.name || undefined}>
              <div className="stack-tight">
                <div className="row wrap gap">
                  <strong>{r.label}</strong>
                  {selected === r.name && <span className="relationship-selection">
                    <Check className="inline-icon" aria-hidden="true" />Selected for assistant
                  </span>}
                </div>
                <span className="small muted">{relationshipSentence(model, r)}</span>
                {r.description && <span className="small">{r.description}</span>}
              </div>
              <div className="row wrap gap">
                <CertBadges refKey={`relationship:${r.name}`} compact allowCertify={false} />
                {canAsk && <Button size="small" aria-controls="catalog-side-panel"
                  aria-label={`Ask assistant about ${r.label}`} onClick={() => discuss(r.name)}>
                  <MessageSquare aria-hidden="true" />Ask assistant
                </Button>}
                <Button size="small" onClick={() => setDialog({ relName: r.name })}>Edit</Button>
              </div>
            </ListRow>
          ))}
        </Card>}
      {dialog && <RelationshipDialog {...dialog} onClose={() => setDialog(null)} />}
    </div>
  );
}

export function Checks({ ds, kind, issues, checks }: TabProps) {
  const { csId } = useApp();
  // Kept results of the tests that read this dataset; they run only when asked.
  const [tests, , loading] = useLoad(() => api.get(`/api/examples${qs({ cs: csId, dataset: ds.name })}`), [csId, ds.name]);
  const ref = `${kind}:${ds.name}`;
  const mine = (issues || []).filter((i: any) => i.element === ref || i.element.startsWith(ref + "/"));
  return (
    <div className="stack">
      <h3>Validation <span className="muted small">{csId ? `draft ${csId}` : "published"}</span></h3>
      <ChecksSummary checks={checks}><RunChecks body={{ cs_id: csId, ref }} /></ChecksSummary>
      {issues === null ? <LoadState label="Loading checks…" />
        : mine.length || checks?.pending ? <CheckedIssues validation={{ checks }} issues={mine} />
        : <p className="small ok-text">No issues.</p>}
      <h3>Tests</h3>
      {loading && <LoadState label="Loading tests…" />}
      {!loading && !tests?.length && <p className="small muted">No tests use this dataset.</p>}
      {tests?.length > 0 && <div className="checks-summary small">
        <RunChecks path="/api/examples/run" body={{ cs_id: csId, dataset: ds.name }} label="Run tests" />
      </div>}
      {tests?.length > 0 && <Card as="div" className="flush">{tests.map((e: any) => (
        <ListRow key={e.id}>
          <span className="grow">
            {e.pending ? <Badge kind="pending">not run</Badge> : <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge>}{" "}
            {e.question} {!e.pending && <span className="muted small">{e.row_count} rows</span>}
            {e.failures.map((f: string, i: number) => <span key={i} className="small err-text"><br />{f}</span>)}</span>
        </ListRow>
      ))}</Card>}
    </div>
  );
}

export function DraftCode({ ds, kind }: TabProps) {
  const { edit, proposed } = useApp();
  const initial = JSON.stringify(ds, null, 2);
  const [text, setText] = useState(initial), [error, setError] = useState("");
  return <form className="stack" onSubmit={async event => {
    event.preventDefault(); setError("");
    try {
      const body = JSON.parse(text);
      if (body.name !== ds.name) throw Error("Keep the dataset name when editing this definition.");
      await edit(kind, ds.name, body);
    } catch (e: any) { setError(e.message); }
  }}><CodeEditor label="Dataset definition (JSON)" language="json" value={text} onChange={setText} minLines={16} />
    {error && <p role="alert">{error}</p>}
    <Button type="submit" variant="primary" disabled={!proposed && text === initial}>{proposed || "Save to change set"}</Button>
  </form>;
}

export function Code({ ds, kind }: TabProps) {
  const [format, setFormat] = useState<"yaml" | "json">("yaml");
  // A validation error points at a key path; the same thing can be fixed in the matching tab.
  const fixLink = (path: string = "") => {
    const head = path.split(".")[0];
    const tab = head === "fields" ? "Fields"
      : ["row_meaning", "primary_key", "unique_keys", "filter", "distinct", "source", "dialect", "label", "description", "settings"].includes(head) ? "Overview" : null;
    return tab && <> — <Link path={`datasets/${ds.name}?tab=${tab}`}>fix in the {tab} tab</Link></>;
  };
  return (
    <div className="stack">
      <div className="row between wrap">
        <span className="muted small">
          The same definition as the tabs above, as <span className="mono">catalog export</span> writes it. Saving turns your edit into
          atomic proposals, reviewed in business language. Schema: <Link href="/api/schema" target="_blank">/api/schema</Link>.
        </span>
        <Tabs label="Text format" tabs={["YAML", "JSON"]} active={format.toUpperCase()} onChange={t => setFormat(t === "JSON" ? "json" : "yaml")} />
      </div>
      <ObjectCode key={format} kind={kind} id={ds.name} format={format} fixLink={fixLink} />
    </div>
  );
}
