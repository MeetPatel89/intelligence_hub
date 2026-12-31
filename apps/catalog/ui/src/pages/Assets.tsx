// Agent assets (#/assets): the agents, skills and instructions that teams keep in Git, as the last sync read them.
// #/assets/<repository>/<key> shows one beside the list. The filters are in the address, and stay when one is opened.
import { Fragment, useState } from "react";
import { api, canMaintain, qs } from "../api";
import { ShowMore } from "../components";
import { useSearchBox } from "../lists";
import { useApp, useLoad, usePaged } from "../state";
import { Alert, Button, DataTable, Disclosure, EmptyState, Link, LoadState, Page, PageHeader, Toolbar } from "../ui";
import { Bot, Search } from "../ui/icons";
import { AssetPanel } from "./assets/AssetPanel";
import { Repositories } from "./assets/Repositories";
import { KINDS, STATES, Said, StateBadge, assetPath, shortName, type AssetRow, type Listing } from "./assets/shared";

const FILTERS = ["q", "repository", "kind", "state", "by"] as const;
type Filters = Record<typeof FILTERS[number], string>;
const GROUPS: Record<string, { label: string; of: (asset: AssetRow) => string; title: (value: string) => string }> = {
  kind: { label: "Kind", of: asset => asset.kind, title: value => KINDS[value].many },
  repository: { label: "Repository", of: asset => asset.repository, title: shortName },
  state: { label: "Status", of: asset => asset.state, title: value => STATES[value].label },
};

export function AssetsPage() {
  const { user } = useApp();
  if (!canMaintain(user)) return <Page>
    <PageHeader title="Agent assets" />
    <Alert>Agent assets are open to developers and reviewers. An investigation shows you the files it uses.</Alert>
  </Page>;
  return <Assets />;
}

function Assets() {
  const { route, go } = useApp();
  const filters = Object.fromEntries(FILTERS.map(key => [key, route.query.get(key) || ""])) as Filters;
  const repository = route.parts[1] && decodeURIComponent(route.parts[1]), id = route.parts[2];
  const open = repository && id ? { repository, id } : null;
  // Counts the syncs that ended while the page is open: each part of the page is read again after one.
  const [version, setVersion] = useState(0);
  const [listing, reload, , error] = useLoad<Listing>(() => api.get("/api/repositories"), [version]);
  const known = !!listing?.items.some(row => row.usable);
  const list = usePaged<AssetRow>(known ? "/api/assets" + qs(filters) : null, [version]);
  const set = (change: Partial<Filters>) => go((open ? assetPath({ repository: open.repository, key: open.id }) : "assets") + qs({ ...filters, ...change }));
  const [search, setSearch, emptySearch] = useSearchBox(filters.q, q => set({ q }));
  const clear = () => { emptySearch(); set({ q: "", repository: "", kind: "", state: "" }); };

  const header = <PageHeader title="Agent assets" meta="Agents, skills and instructions that your teams keep in Git for GitHub Copilot, as the last sync read them." />;
  if (error || !listing) return <Page width="wide">{header}<LoadState label="Reading the list of repositories…" error={error} retry={reload} /></Page>;
  if (!listing.on || !listing.items.length) return <Page width="wide">{header}
    {listing.problem ? <Alert tone="danger"><Said text={listing.problem} /> Nothing from Git is used until the file is corrected.</Alert>
      : <EmptyState icon={Bot} title={listing.on ? "The file lists no repository yet" : "No repository is set up"}>
        {listing.on ? <>Add one to the file that <span className="mono">{listing.setting}</span> names.</>
          : <>Whoever runs this app lists the repositories in a file and names it in <span className="mono">{listing.setting}</span>.</>}
        {" "}The app's guide shows one, under “Agents and skills from Git”.
      </EmptyState>}
  </Page>;

  // What there is to filter by, in the repository chosen or in all of them.
  const counts = listing.items.filter(row => !filters.repository || row.id === filters.repository).flatMap(row => row.counts);
  const count = (test: (row: typeof counts[number]) => boolean) => counts.filter(test).reduce((sum, row) => sum + row.count, 0);
  const filtered = !!(filters.q || filters.repository || filters.kind || filters.state);
  const group = GROUPS[filters.by] || GROUPS.kind;
  const groups: [string, AssetRow[]][] = [];
  for (const asset of list.items) {
    const value = group.of(asset);
    if (groups[groups.length - 1]?.[0] !== value) groups.push([value, []]);
    groups[groups.length - 1][1].push(asset);
  }
  const several = listing.items.length > 1;
  return <Page width="wide" className="assets-page">
    {header}
    <Repositories listing={listing} onSynced={() => setVersion(n => n + 1)} />
    {!known ? <EmptyState icon={Bot} title="Nothing has been read yet">Sync a repository to see what it holds.</EmptyState> : <>
      <Toolbar className="asset-filters" role="search" aria-label="Filter agent assets">
        <label className="catalog-filter"><Search aria-hidden="true" />
          <input type="search" aria-label="Search names, paths and descriptions" placeholder="Search names, paths and descriptions…"
            value={search} onChange={event => setSearch(event.target.value)} /></label>
        {several && <select aria-label="Repository" value={filters.repository} onChange={event => set({ repository: event.target.value })}>
          <option value="">All repositories</option>
          {listing.items.map(row => <option key={row.id} value={row.id}>{shortName(row.id)}</option>)}
        </select>}
        <select aria-label="Kind" value={filters.kind} onChange={event => set({ kind: event.target.value })}>
          <option value="">All kinds</option>
          {Object.entries(KINDS).filter(([kind]) => kind !== "file").map(([kind, { many }]) =>
            <option key={kind} value={kind}>{many} ({count(row => row.kind === kind).toLocaleString()})</option>)}
        </select>
        <select aria-label="Status" value={filters.state} onChange={event => set({ state: event.target.value })}>
          <option value="">Any status</option>
          {Object.entries(STATES).map(([state, { label }]) =>
            <option key={state} value={state}>{label} ({count(row => row.state === state).toLocaleString()})</option>)}
        </select>
        <label className="asset-group"><span aria-hidden="true">Group by</span><select aria-label="Group by" value={filters.by || "kind"} onChange={event => set({ by: event.target.value === "kind" ? "" : event.target.value })}>
          {Object.entries(GROUPS).map(([by, { label }]) => <option key={by} value={by}>{label}</option>)}
        </select></label>
        {filtered && <Button variant="text" size="small" onClick={clear}>Clear filters</Button>}
      </Toolbar>
      <div className={`object-browser${open ? " has-selection" : ""}`}>
        <div className="object-list stack">
          <p className="small muted" role="status">{list.loading && !list.items.length ? "Loading…"
            : `${list.total.toLocaleString()} ${filtered ? "found" : list.total === 1 ? "file" : "files"}`}</p>
          {!list.items.length ? !list.loading && <EmptyState>{filtered ? "No file matches these filters."
            : "The branch holds no agent, skill or instruction where Copilot looks for them."}</EmptyState>
            : <DataTable dense tall className="asset-table" aria-label="Agent assets" aria-busy={list.loading}>
              <thead><tr><th scope="col">Name</th><th scope="col">Status</th></tr></thead>
              {groups.map(([value, assets], at) => <Fragment key={value + at}><tbody>
                <tr className="asset-group-row"><th scope="rowgroup" colSpan={2}>{group.title(value)}</th></tr>
                {assets.map(asset => <tr key={asset.repository + asset.key}
                  aria-current={open?.id === asset.key && open.repository === asset.repository ? "true" : undefined}>
                  <td><Link path={assetPath(asset, filters)}>{asset.name}</Link>
                    {group !== GROUPS.kind && <span className="muted small"> · {KINDS[asset.kind].one}</span>}
                    <small className="mono">{several && group !== GROUPS.repository && `${shortName(asset.repository)} · `}{asset.path}</small>
                    {asset.reason && <small><Said text={asset.reason} /></small>}</td>
                  <td><StateBadge state={asset.state} /></td>
                </tr>)}
              </tbody></Fragment>)}
            </DataTable>}
          <ShowMore list={list} noun="files" />
        </div>
        {open ? <AssetPanel key={open.repository + open.id} {...open} version={version} query={filters} list={"assets" + qs(filters)} />
          : <EmptyState className="object-hint">Select a file to see its text, what it asks for and what a run would give it.</EmptyState>}
      </div>
      <Disclosure title="What is read, and what is not">
        <p className="small">{listing.profile.label}, by GitHub's guides of {listing.profile.read_on}.</p>
        <dl className="facts">{listing.profile.coverage.map(([word, what]) => <div key={word}><dt>{word[0].toUpperCase() + word.slice(1)}</dt><dd>{what}</dd></div>)}</dl>
      </Disclosure>
    </>}
  </Page>;
}
