// Investigations (#/investigations): questions about a published metric or dataset, answered with an agent and skills a
// team keeps in Git. #/investigations/new?about=<ref> starts one and #/investigations/<id> shows one of the person's own.
import { qs } from "../api";
import { ShowMore } from "../components";
import { useSearchBox } from "../lists";
import { useApp, usePaged } from "../state";
import { DataTable, EmptyState, Link, Page, PageHeader } from "../ui";
import { Search, SearchCheck } from "../ui/icons";
import { when } from "./assets/shared";
import { Answer } from "./investigations/Answer";
import { Start } from "./investigations/Start";
import { DefinitionLink, Status, several, startPath, type Listed } from "./investigations/shared";

export function InvestigationsPage() {
  const { route } = useApp();
  const id = route.parts[1];
  if (id === "new") return <Start />;
  return id ? <Answer key={id} id={id} /> : <Own />;
}

/** What one person asked, the latest first. Nobody else's is ever listed. */
function Own() {
  const { route, go, status } = useApp();
  const about = route.query.get("about") || "", q = route.query.get("q") || "";
  const list = usePaged<Listed>("/api/investigations" + qs({ ref: about, q }));
  const [search, setSearch] = useSearchBox(q, text => go("investigations" + qs({ about, q: text }), true));
  const days = status?.conversations?.retention_days;
  const named = list.items.find(item => item.ref === about)?.label;
  const none = !list.items.length && !list.loading;
  return <Page>
    <PageHeader title="Investigations" meta={<>Your own.{days ? ` One is kept for ${several(days, "day")}.` : ""} Developers and reviewers can open the record of each run.</>}
      actions={status?.repositories && <Link variant="primary" path={startPath(about ? { about } : {})}>New investigation</Link>} />
    {about && <p className="small">Only those about {named || about}. <Link path={"investigations" + qs({ q })}>Show all</Link></p>}
    {(!none || q) && <label className="catalog-filter investigation-search"><Search aria-hidden="true" />
      <input type="search" aria-label="Search your investigations" placeholder="Search questions and definitions…" value={search}
        onChange={event => setSearch(event.target.value)} /></label>}
    {none ? q ? <EmptyState>None of them has “{q}” in its question or in the name of its definition.</EmptyState>
      : <EmptyState icon={SearchCheck} title="Nothing asked yet">
        {status?.repositories ? "Open a metric or a dataset and press Investigate, or start here." : "Investigations are not set up in this app."}</EmptyState>
      : <DataTable tall aria-label="Your investigations" aria-busy={list.loading}>
        <thead><tr><th scope="col">Question</th><th scope="col">Status</th></tr></thead>
        <tbody>{list.items.map(item => <tr key={item.id}>
          <td className="investigation-asked"><Link path={`investigations/${item.id}`}>{item.question}</Link>
            <div className="meta-line muted"><span><DefinitionLink id={item.ref} label={item.label} /></span>
              <span>{item.agent ?? "Its repository is no longer open to you"}</span>
              <span><time dateTime={item.asked_at}>{when(item.asked_at)}</time></span></div></td>
          <td><Status status={item.status} /></td>
        </tr>)}</tbody>
      </DataTable>}
    <ShowMore list={list} noun="investigations" />
  </Page>;
}
