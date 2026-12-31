import { useEffect, useState } from "react";
import { DomainNotice } from "../components";
import { EditorScope, useApp } from "../state";
import { Button, EmptyState, Link, Page, PageHeader } from "../ui";
import { useDialogs } from "../ui/Dialog";
import { KIND_TITLES, ObjectPanel, ObjectTable } from "../ObjectPanel";
import { RelationshipDialog } from "../RelationshipDialog";
import { freeName, initialObject, slug } from "../model";
import { ListFilter, ListMore, useWindow } from "../lists";
import { UnreviewedFilter } from "../trust";

type Create = { mode: "new" } | { mode: "relationship" } | { mode: "link"; path: string; label: string };

/** List pages for the logical objects that are not datasets: one route per kind, the selected object beside the list,
 *  edited in place. */
export const OBJECT_PAGES: Record<string, { kind: string; title: string; empty: string; create: Create }> = {
  relationships: { kind: "relationship", title: "Relationships", empty: "No relationships yet. Add one, or drag between fields in the Model view.",
    create: { mode: "relationship" } },
  metrics: { kind: "metric", title: "Metrics", empty: "No metrics yet. Add one, or let Knowledge Studio propose them from reviewed SQL.",
    create: { mode: "new" } },
  values: { kind: "value_mapping", title: "Value mappings", empty: "No value mappings yet. They translate stored codes into business labels. "
    + "The quickest way is from a field's values, on its dataset's Fields tab.", create: { mode: "new" } },
  queries: { kind: "verified_query", title: "Verified queries", empty: "No verified queries yet. Add reviewed SQL in Knowledge Studio.",
    create: { mode: "link", path: "studio/import", label: "+ Add queries" } },
};

export function ObjectsPage({ page }: { page: string }) {
  const app = useApp();
  const { domain, setDomain, model, route, user, status, go } = app;
  const { prompt } = useDialogs();
  const { kind, title, empty, create } = OBJECT_PAGES[page];
  const [draft, setDraft] = useState<any>(null);
  const [relating, setRelating] = useState(false);
  const rows = Object.values<any>(model.elements[kind] || {})
    .filter(b => b.domain === domain)
    .sort((a, b) => String(a.label || a.question).localeCompare(String(b.label || b.question)));
  const selected = route.parts[1] && model.elements[kind]?.[route.parts[1]] ? route.parts[1] : undefined;
  const owner = selected && model.elements[kind][selected].domain;
  useEffect(() => {
    // Opening an object (by link or URL) moves you into the domain that owns it.
    if (owner && owner !== domain && model.elements.domain[owner]) setDomain(owner);
  }, [selected, owner]);
  // Those nobody has reviewed, as a filter on the list.
  const waiting = rows.filter(b => model.certifications?.[`${kind}:${b.name}`]?.state === "unreviewed");
  const [only, setOnly] = useState(route.query.get("show") === "unreviewed");
  const list = useWindow(only ? waiting : rows, b => [b.label, b.question, b.name, b.description], b => b.name === selected);
  const noun = KIND_TITLES[kind].toLowerCase();

  const start = async () => {
    if (create.mode === "relationship") return setRelating(true);
    const label = (await prompt({ title: `New ${noun}`, label: "Name", action: "Continue" }))?.trim();
    if (!label) return;
    const name = freeName(slug(label), n => !!model.elements[kind]?.[n]);
    setDraft({ ...initialObject(kind, label, domain, status.dialect), name });
  };
  useEffect(() => {
    // ?new opens the create flow straight away, for links from other pages.
    if (route.query.has("new") && domain && user.role !== "viewer") { go(page); start(); }
  }, [route.query.has("new"), domain]);
  const createDraft = async (k: string, eid: string, after: any, summary?: string, extra?: any) => {
    const res = await app.edit(k, eid, after, summary || `Create ${noun} ${after.label || eid}`, extra);
    setDraft(null);
    go(`${page}/${eid}`);
    return res;
  };

  const action = user.role === "viewer" || !domain ? null : create.mode === "link"
    ? <Link variant="default" size="small" path={create.path}>{create.label}</Link>
    : <Button size="small" onClick={start}>+ {KIND_TITLES[kind]}</Button>;
  const panel = draft
    ? <EditorScope overrides={{ model: { ...model, elements: { ...model.elements, [kind]: { ...model.elements[kind], [draft.name]: draft } } },
        edit: createDraft, proposed: "Create in change set" }}>
      <div className="stack">
        <ObjectPanel key={"new:" + draft.name} kind={kind} id={draft.name} draft />
        <div><Button variant="text" onClick={() => setDraft(null)}>Cancel</Button></div>
      </div>
    </EditorScope>
    : selected ? <ObjectPanel key={selected} kind={kind} id={selected} />
    : <EmptyState className="object-hint">Select one to see and edit its properties, YAML and JSON.</EmptyState>;

  return <Page width="wide">
    <PageHeader title={title} meta={model.elements.domain[domain]?.label} actions={action} />
    {!domain ? <DomainNotice action={`see ${title.toLowerCase()}`} /> : !rows.length && !draft ? <EmptyState>{empty}</EmptyState> :
      <div className={`object-browser ${selected || draft ? "has-selection" : ""}`}>
        <div className="object-list stack">{rows.length ? <>
          <div className="row gap wrap">
            <ListFilter list={list} label={`Find among ${title.toLowerCase()}`} />
            <UnreviewedFilter count={waiting.length} on={only} onChange={setOnly} />
          </div>
          {only && !waiting.length && <p className="muted small" role="status">Nothing left to review here.</p>}
          {list.visible.length > 0 && <ObjectTable kind={kind} rows={list.visible} selected={draft ? undefined : selected} path={name => `${page}/${name}`} />}
          <ListMore list={list} noun={title.toLowerCase()} />
        </> : <EmptyState>{empty}</EmptyState>}</div>
        {panel}
      </div>}
    {relating && <RelationshipDialog onClose={() => setRelating(false)} />}
  </Page>;
}
