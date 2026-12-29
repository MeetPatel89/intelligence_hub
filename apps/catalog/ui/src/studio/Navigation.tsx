import { useLayoutEffect, type ReactNode } from "react";
import { qs } from "../api";
import { EditorScope, selectionFromRef, useApp, type Route } from "../state";
import { Link, PageNavigation } from "../ui";
import { ChevronRight } from "../ui/icons";

export const FILTERS = { "In progress": "active", "Needs attention": "attention", "All": "all" } as const;
export const sessionFilters = Object.keys(FILTERS) as (keyof typeof FILTERS)[];
export function landingView(query: URLSearchParams) {
  const filter = sessionFilters.find(f => FILTERS[f] === query.get("filter")) || "In progress";
  const offset = Number(query.get("offset"));
  return { filter, offset: Number.isSafeInteger(offset) && offset > 0 && offset % 30 === 0 ? offset : 0 };
}
export function landingPath(filter: keyof typeof FILTERS, offset: number) {
  return "studio" + qs({ filter: filter === "In progress" ? null : FILTERS[filter], offset: offset || null });
}

const sections: Record<string, [string, string?]> = {
  datasets: ["Datasets", "dataset"], metrics: ["Metrics", "metric"], queries: ["Verified queries", "verified_query"],
  values: ["Value mappings", "value_mapping"], relationships: ["Relationships", "relationship"],
  changesets: ["Change sets"], domain: ["Domain & concepts"], technical: ["Technical catalog"],
  model: ["Model view"], ask: ["Ask"],
};

// Only carry the landing page's filter and page number. An editor's own "from" still points at its finding.
function studioOrigin(route: Route) {
  if (route.page === "studio" && !route.parts[1]) {
    const { filter, offset } = landingView(route.query);
    return landingPath(filter, offset);
  }
  const [page, query] = (route.query.get("via") || "").split("?");
  if (page !== "studio") return null;
  const { filter, offset } = landingView(new URLSearchParams(query));
  return landingPath(filter, offset);
}

function Trail({ title }: { title: ReactNode }) {
  const { model, route } = useApp();
  const [page, id, item] = route.parts;
  const section = sections[page];
  let parent: string | undefined;
  let current = title;
  if (section && id) {
    parent = page;
    const object = section[1] && model.elements[section[1]]?.[id];
    // A conversation is called by its first question, which is the page's title.
    current = object?.label || object?.question || (page === "ask" ? title : id);
  } else if (page === "studio" && id === "library" && item) {
    parent = "studio/library";
    const ref = selectionFromRef(decodeURIComponent(item));
    const object = ref && model.elements[ref.kind]?.[ref.id];
    current = object?.label || object?.question || ref?.id || title;
  } else if (section) current = section[0];

  return <nav aria-label="Breadcrumb" className="page-back breadcrumbs">
    <Link path="studio">Knowledge Studio</Link>
    {parent && <><ChevronRight aria-hidden="true" /><Link path={parent}>{section?.[0] || "Query library and catalog"}</Link></>}
    <ChevronRight aria-hidden="true" /><span aria-current="page">{current}</span>
  </nav>;
}

/** Scope both real links and programmatic navigation to main content, leaving the sidebar and search independent. */
export function StudioNavigation({ children }: { children: ReactNode }) {
  const { route, go, user } = useApp();
  const origin = user.role !== "viewer" && studioOrigin(route);
  const [page, id, sub] = route.parts;
  const studio = page === "studio";
  const catalog = Object.hasOwn(sections, page);
  const active = origin && (studio || catalog);
  const editor = ["object", "source", "evidence"].includes(id) || (id === "create" && sub);
  const show = active && (catalog || (id && !editor));
  const path = (destination: string) => {
    if (!active) return destination;
    if (destination === "studio") return origin;
    const [target, query] = destination.split("?");
    if (!target.startsWith("studio/") && !Object.hasOwn(sections, target.split("/")[0])) return destination;
    return destination + (query ? "&" : "?") + "via=" + encodeURIComponent(origin);
  };
  // The same main element scrolls across pages, including long lists of sessions.
  useLayoutEffect(() => {
    if (show) document.querySelector("main")?.scrollTo(0, 0);
  }, [page, id, !!show]);

  return <PageNavigation.Provider value={{ path, breadcrumbs: show ? title => <Trail title={title} /> : undefined }}>
    <EditorScope overrides={{ go: (destination, replace) => go(path(destination), replace) }}>{children}</EditorScope>
  </PageNavigation.Provider>;
}
