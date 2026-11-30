import { DomainNotice } from "../components";
import { useApp } from "../state";
import { EmptyState, Link, Page, PageHeader } from "../ui";
import { ObjectPanel, ObjectTable } from "../ObjectPanel";

/** List pages for the logical objects that are not datasets: one route per kind, the selected object beside the list. */
export const OBJECT_PAGES = {
  relationships: { kind: "relationship", title: "Relationships", empty: "No relationships yet. Drag between fields in the Model view to relate two datasets.",
    create: { path: "model", label: "Relate in Model view" } },
  metrics: { kind: "metric", title: "Metrics", empty: "No metrics yet. Create one, or let Knowledge Studio propose them from reviewed SQL.",
    create: { path: "studio/create?type=metric", label: "+ Metric" } },
  values: { kind: "value_mapping", title: "Value mappings", empty: "No value mappings yet. They translate stored codes into business labels.",
    create: { path: "studio/create?type=value_mapping", label: "+ Value mapping" } },
  queries: { kind: "verified_query", title: "Verified queries", empty: "No verified queries yet. Add reviewed SQL in Knowledge Studio.",
    create: { path: "studio/import", label: "+ Add queries" } },
} as const;

export function ObjectsPage({ page }: { page: keyof typeof OBJECT_PAGES }) {
  const { domain, model, route, user } = useApp();
  const { kind, title, empty, create } = OBJECT_PAGES[page];
  const rows = Object.values<any>(model.elements[kind] || {})
    .filter(b => b.domain === domain)
    .sort((a, b) => String(a.label || a.question).localeCompare(String(b.label || b.question)));
  const selected = route.parts[1] && model.elements[kind]?.[route.parts[1]] ? route.parts[1] : undefined;
  return <Page width="wide">
    <PageHeader title={title} meta={model.elements.domain[domain]?.label}
      actions={user.role !== "viewer" && <Link variant="default" size="small" path={create.path}>{create.label}</Link>} />
    {!domain ? <DomainNotice action={`see ${title.toLowerCase()}`} /> : !rows.length ? <EmptyState>{empty}</EmptyState> :
      <div className={`object-browser ${selected ? "has-selection" : ""}`}>
        <div className="object-list"><ObjectTable kind={kind} rows={rows} selected={selected} path={name => `${page}/${name}`} /></div>
        {selected ? <ObjectPanel key={selected} kind={kind} id={selected} />
          : <EmptyState className="object-hint">Select one to see its properties, YAML and JSON.</EmptyState>}
      </div>}
  </Page>;
}
