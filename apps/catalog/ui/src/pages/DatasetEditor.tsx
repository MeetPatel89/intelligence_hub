import { useEffect, useState } from "react";
import { Badge, Button, EmptyState, Link, LoadState, Page, PageHeader, SaveBar, TabNav } from "../ui";
import { api, qs } from "../api";
import { useApp, useLoad, useWhole } from "../state";
import { CertBadges } from "../components";
import { relationshipsOf } from "../model";
import { Overview } from "./dataset/Overview";
import { Fields } from "./dataset/Fields";
import { Checks, Code, DraftCode, Relationships, Values } from "./dataset/Tabs";
import { DistinctDialog } from "./dataset/DistinctDialog";
import { DeleteButton } from "../DeleteObject";
import { useSourceColumns, withSourceTypes, type TabProps } from "./dataset/shared";

const TABS = ["Overview", "Fields", "Relationships", "Values", "Checks", "Code"];

/** One page per dataset. The page keeps a single draft, so switching tabs never loses an edit. */
export function DatasetEditor({ id, tab, focus, scoped }: { id: string; tab: string; focus?: string; scoped?: boolean }) {
  const { model, selection, setSelection, routePath, domain: currentDomain, setDomain, csId, edit, proposed, user, go } = useApp();
  const ds = useWhole("dataset", id);  // undefined while its fields are read
  const kind = "dataset";
  const [edited, setDraft] = useState<any>(ds);
  const [distinctFields, setDistinctFields] = useState<string[] | null>(null);
  const columns = useSourceColumns(kind, ds);
  useEffect(() => { setDraft(ds); }, [JSON.stringify(ds)]);
  // A draft of another dataset (just navigated away from) never shows on this one.
  const d = edited?.name === ds?.name ? edited : ds;
  const dirty = !!ds && JSON.stringify(d) !== JSON.stringify(ds);
  // Only this dataset's issues: the server runs its own cheap checks and keeps the rest for "Run checks".
  const [validation] = useLoad(() => api.get(`/api/validate${qs({ cs: csId, ref: `${kind}:${id}`, limit: 500 })}`), [csId, id, JSON.stringify(ds)]);
  const issues = validation ? validation.issues : null;

  useEffect(() => {
    if (focus && ds) document.getElementById("catalog-" + focus)?.focus();
  }, [id, tab, focus, !!ds]);
  useEffect(() => {
    // Opening a dataset (by link or URL) moves you into the domain that owns it.
    if (ds && ds.domain !== currentDomain && model.elements.domain[ds.domain]) setDomain(ds.domain);
  }, [id, ds?.domain]);
  useEffect(() => {
    // Keep a more specific selection (a field or relationship of this dataset) when arriving via a link.
    if (ds && !(selection?.kind === kind && selection.id === id)) setSelection({ kind, id });
  }, [id, !!ds]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  if (ds === undefined) return <Page><LoadState label="Loading dataset…" /></Page>;
  if (!ds) return <Page><EmptyState>Dataset {id} not found in this change set.</EmptyState></Page>;

  const domain = model.elements.domain[ds.domain];
  const ref = `${kind}:${id}`;
  const open = (issues || []).filter((i: any) => (i.element === ref || i.element.startsWith(ref + "/")) && i.level !== "info");
  // The server counts every issue, including those past the page it sent.
  const openCount: number = validation?.issue_counts ? validation.issue_counts.error + validation.issue_counts.warning : open.length;
  const counts: Record<string, number | undefined> = {
    Fields: d.fields.length, Relationships: relationshipsOf(model, id).length,
    Values: d.fields.filter((f: any) => f.value_mapping).length, Checks: openCount,
  };
  const props: TabProps = { ds, d, kind, dirty, issues, checks: validation?.checks, columns, openDistinct: setDistinctFields, setD: setDraft,
    set: (patch: any) => setDraft((cur: any) => ({ ...cur, ...patch })) };
  const meta = <>
    <span>{d.row_meaning || <i>Row meaning not set</i>}</span>
    <span className="mono">{kind === "dataset" ? ds.source : "reviewed SQL"}</span>
    {domain && <span>{domain.label}</span>}
  </>;
  return (
    <Page width={tab === "Fields" ? "wide" : undefined} className="dataset-page">
      <PageHeader title={ds.label} heading={scoped ? "h2" : "h1"} meta={<span className="meta-line">{meta}</span>} actions={<>
        {d.distinct && <Badge title="One row per distinct combination of the fields">Distinct rows</Badge>}
        <CertBadges refKey={ref} />
        {kind === "dataset" && !scoped && user.role !== "viewer" &&
          <Button size="small" onClick={() => setDistinctFields([])}>New dataset of distinct rows</Button>}
        {!scoped && !proposed && <DeleteButton kind={kind} id={ds.name} label={ds.label} onDeleted={() => go("datasets")} />}
      </>} />
      <TabNav aria-label="Dataset tabs">{TABS.map(name => <Link key={name} className="tab"
        path={routePath(`datasets/${id}?tab=${name}`)} aria-current={tab === name ? "page" : undefined}>
        {name}{!!counts[name] && <span className="tab-count">{counts[name]}</span>}</Link>)}</TabNav>
      {tab === "Overview" && <Overview {...props} />}
      {tab === "Fields" && <Fields {...props} focus={focus} />}
      {tab === "Relationships" && <Relationships {...props} />}
      {tab === "Values" && <Values {...props} />}
      {tab === "Checks" && <Checks {...props} />}
      {tab === "Code" && (scoped ? <DraftCode key={JSON.stringify(ds)} {...props} /> : <Code {...props} />)}
      {(dirty || proposed) && tab !== "Code" && <SaveBar message={dirty ? "Unsaved edits to " + ds.label : "Proposed dataset"}>
        <Button size="small" disabled={!dirty} onClick={() => setDraft(ds)}>Discard</Button>
        {/* Fields without a type are saved with their source column's type, the default the page already shows. */}
        <Button variant="primary" size="small" onClick={() => edit(kind, ds.name, withSourceTypes(d, columns))}>{proposed || "Save to change set"}</Button>
      </SaveBar>}
      {distinctFields && <DistinctDialog ds={withSourceTypes(d, columns)} initial={distinctFields} dirty={dirty} onClose={() => setDistinctFields(null)} />}
    </Page>
  );
}
