import { Check, Search } from "../ui/icons";
import { Alert, Badge, Button, DataTable, EmptyState, Link, LoadState, Page, PageHeader, Pager, Tabs } from "../ui";
import { Fragment, useEffect, useRef, useState } from "react";
import { api, qs } from "../api";
import { useApp } from "../state";
import { DomainNotice, ResultTable } from "../components";
import { importPath } from "./dictionary/shared";
import { PublishTables } from "./PublishTables";

const TABS = ["Columns", "Sample data"];
// Tables per page of the list. The server searches and pages the schema, which can hold thousands of tables.
const PAGE = 50;
// Tables one request may name (`PICKED` of /api/technical/datasets). The catalog's own room is usually less.
const PICK_MAX = 2000;
const count = (n: unknown) => (typeof n === "number" ? n.toLocaleString() : "—");
// Large sources report the row count their engine records rather than counting rows; mark those as estimates.
const ESTIMATED = "Estimated from database statistics";
const rows = (t: any) => (t.row_count_estimated ? `~${count(t.row_count)}` : count(t.row_count));
const rowsLabel = (t: any) => `${t.row_count_estimated ? "about " : ""}${count(t.row_count)} rows`;
// Collation is storage detail; keep it in the tooltip so the type column stays scannable.
const shortType = (type: string) => type.replace(/\s+COLLATE\s+\S+/i, "");

export function Technical({onCreated}: {onCreated?: (id: string, cs: string) => void} = {}) {
  const { csId, setCsId, go, toast, refreshAll, setRightTab, status, domain, bump } = useApp();
  const [sel, setSel] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [list, setList] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reading, setReading] = useState<any>(null);
  const [detail, setDetail] = useState<{ name: string; data?: any; error?: string } | null>(null);
  const [tab, setTab] = useState(TABS[0]);
  const [samples, setSamples] = useState<Record<string, any>>({});
  const [profile, setProfile] = useState<{ column: string; data?: any; error?: string } | null>(null);
  // The tables ticked to become datasets together, by name. They stay ticked while other names are searched and paged.
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [pickNote, setPickNote] = useState<string | null>(null);
  const [publishing, setPublishing] = useState(false);
  const lastTicked = useRef<number | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const shownKey = useRef("");
  const items: any[] = list?.tables || [];
  // Until the first read of the schema finishes, the list holds the tables read so far.
  const progress = reading || (list?.discovery?.state === "reading" ? list.discovery : null);
  const t = detail?.name === sel ? detail?.data : null;
  const sample = sel ? samples[sel] : null;

  // Search runs on the server, a moment after typing stops, from the first page of matches.
  useEffect(() => {
    const timer = window.setTimeout(() => { setQuery(filter.trim()); setOffset(0); }, 250);
    return () => window.clearTimeout(timer);
  }, [filter]);
  useEffect(() => {
    let live = true, timer: number | undefined;
    setLoading(true);
    api.get(`/api/technical/tables${qs({ cs: csId, domain, q: query, offset, limit: PAGE })}`)
      .then(page => {
        if (!live) return;
        setList(page); setError(null); setReading(null);
        // A new search or page starts at the top; a refresh of the same page keeps its place.
        if (shownKey.current !== `${query}\u0000${offset}`) listRef.current?.scrollTo(0, 0);
        shownKey.current = `${query}\u0000${offset}`;
        if (page.discovery?.state === "reading") timer = window.setTimeout(() => setAttempt(n => n + 1), 5000);
      })
      .catch((e: any) => {
        if (!live) return;
        if (e.status === 503 && e.body?.discovery) {
          // The source schema is still being read: show how far it has got and ask again shortly.
          setReading(e.body.discovery);
          timer = window.setTimeout(() => setAttempt(n => n + 1), 5000);
        } else {
          setError(e.message);
          toast(e.message, "err");
        }
      })
      .finally(() => live && setLoading(false));
    return () => { live = false; window.clearTimeout(timer); };
  }, [csId, domain, query, offset, attempt, bump]);

  // Keep a table selected so the detail pane is never blank. It stays selected while searching other names.
  useEffect(() => { if (!sel && items.length) setSel(items[0].name); }, [list]);
  // Which tables have a dataset depends on the domain and the change set, so what was ticked for another is let go.
  useEffect(() => { setPicked(new Set()); setPickNote(null); lastTicked.current = null; }, [domain, csId]);
  // A table that got a dataset meanwhile is no longer one to tick.
  useEffect(() => {
    const taken = items.filter(x => x.dataset && picked.has(x.name)).map(x => x.name);
    if (taken.length) setPicked(now => new Set([...now].filter(name => !taken.includes(name))));
    lastTicked.current = null;
  }, [list]);
  const tick = (index: number, on: boolean, range: boolean) => {
    // With Shift held, every table between this one and the one ticked before it follows.
    const from = range && lastTicked.current !== null ? Math.min(lastTicked.current, index) : index;
    const to = range && lastTicked.current !== null ? Math.max(lastTicked.current, index) : index;
    const names = items.slice(from, to + 1).filter(x => !x.dataset).map(x => x.name);
    const next = new Set(picked);
    for (const name of names) { if (on) next.add(name); else next.delete(name); }
    lastTicked.current = index;
    if (next.size > PICK_MAX) { toast(`At most ${PICK_MAX.toLocaleString()} tables can be selected together.`, "err"); return; }
    setPicked(next);
    setPickNote(null);
  };
  /** Tick every table the search finds that has no dataset yet, on every page: as many as the catalog has room for. */
  const pickAll = async () => {
    try {
      const found = await api.get(`/api/technical/table-names${qs({ cs: csId, domain, q: query })}`);
      const next = new Set([...picked, ...found.names].slice(0, PICK_MAX));
      setPicked(next);
      setPickNote(!found.total ? (query ? "Every table that matches already has a dataset." : "Every table already has a dataset.")
        : found.total > found.names.length
        ? `Ticked the first ${found.names.length.toLocaleString()} of ${found.total.toLocaleString()}: this catalog has room for ${found.room.toLocaleString()} more ${found.room === 1 ? "dataset" : "datasets"}.`
        : null);
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const published = (done: any) => {
    setPublishing(false);
    setPicked(new Set());
    setPickNote(null);
    refreshAll();
    if (done.fill_error) toast(`The model did not start on the missing text: ${done.fill_error}`, "err");
    const made: string[] = done.datasets || [];
    if (done.version) {
      toast(`${made.length.toLocaleString()} ${made.length === 1 ? "dataset" : "datasets"} published as v${done.version}, marked Unreviewed`);
      go(importPath(done.import));
    } else if (done.change_set) {
      setCsId(done.change_set);
      toast(`${made.length.toLocaleString()} draft ${made.length === 1 ? "dataset" : "datasets"} added to ${done.change_set}`);
      if (onCreated && made.length) onCreated(made[0], done.change_set);
      else go(`changesets/${done.change_set}`);
    }
  };
  // Columns and keys load for the selected table only.
  useEffect(() => {
    if (!sel) return;
    let live = true;
    const name = sel;
    setDetail(d => (d?.name === name ? d : { name }));
    api.get(`/api/technical/tables/${encodeURIComponent(name)}${qs({ cs: csId, domain })}`)
      .then(data => live && setDetail({ name, data }))
      .catch((e: any) => live && setDetail({ name, error: e.message }));
    return () => { live = false; };
  }, [sel, csId, domain, bump]);
  // Sample rows cost a source query, so fetch them only when asked for, once per table.
  useEffect(() => {
    if (tab !== "Sample data" || !sel || samples[sel]) return;
    const name = sel;
    setSamples(s => ({ ...s, [name]: { loading: true } }));
    api.get(`/api/technical/tables/${encodeURIComponent(name)}/sample`)
      .then(r => setSamples(s => ({ ...s, [name]: r })))
      .catch((e: any) => setSamples(s => ({ ...s, [name]: { error: e.message } })));
  }, [tab, sel]);

  // Only the latest profile request may update the view; a late reply must not reopen a closed row.
  const profileRequest = useRef(0);
  useEffect(() => { profileRequest.current++; setProfile(null); }, [sel]);
  const prof = async (column: string) => {
    const request = ++profileRequest.current;
    if (profile?.column === column) { setProfile(null); return; }
    setProfile({ column });
    const settle = (next: { column: string; data?: any; error?: string }) => {
      if (request === profileRequest.current) setProfile(next);
    };
    try { settle({ column, data: await api.post("/api/technical/profile", { table: sel, column }) }); }
    catch (e: any) { settle({ column, error: e.message }); }
  };
  const publish = async () => {
    try {
      const r = await api.post("/api/technical/publish", { table: sel, cs_id: csId, domain });
      setCsId(r.change_set_id);
      const related = r.relationships?.length || 0;
      toast(`Draft dataset ${r.dataset_id} added to ${r.change_set_id}` + (related
        ? ` with ${related} relationship${related === 1 ? "" : "s"} from the source's foreign keys` : ""));
      refreshAll();
      if (onCreated) { onCreated(r.dataset_id, r.change_set_id); return; }
      go(`datasets/${r.dataset_id}`);
      // Open the assistant beside the new dataset, but send nothing: only the user starts a conversation.
      setRightTab("assistant");
    } catch (e: any) {
      toast(e.message, "err");
    }
  };

  const source = [
    status.profile === "blank" ? "Configured source" : status.profile === "clinvar" ? "ClinVar · October 2026" : "Producer licensing demo",
    status.source === "azure-sql" ? "Azure SQL" : "SQLite",
    status.schema,
  ].filter(Boolean).join(" · ");
  const refs = (column: string) => (t?.foreign_keys || []).filter((fk: any) => fk.column === column);

  return (
    <Page width="wide">
      <PageHeader title="Technical catalog" meta={<span className="muted small">{source}</span>} />
      <DomainNotice action="make datasets of source tables" />
      {error && (
        <Alert tone="danger">
          <h3>Could not load source tables</h3>
          <p className="err-text">{error}</p>
          <Button onClick={() => setAttempt(n => n + 1)}>Retry connection</Button>
        </Alert>
      )}
      {progress && (
        <Alert tone="neutral" role="status">
          <h3>Reading the source schema</h3>
          <p>{progress.total
            ? `${count(progress.done)} of ${count(progress.total)} tables read.`
            : "Listing the source's tables."} {reading
            ? "The tables appear here as they are read; this page checks again every few seconds."
            : "The list shows the tables read so far and updates every few seconds."}</p>
        </Alert>
      )}
      {list?.discovery?.state === "partial" && (
        <Alert tone="warning">
          <p>Part of the source schema could not be read
            {list.discovery.skipped > 0 ? `: ${count(list.discovery.skipped)} tables timed out` : " within the discovery time budget"}.
            The list shows the tables that were read; the next refresh tries the rest.</p>
        </Alert>
      )}
      {loading && !list && !reading && <LoadState label="Loading source tables…" />}
      {!error && list?.total === 0 && !query && <EmptyState>No tables found in the configured schema.</EmptyState>}
      {!error && list && (list.total > 0 || query) && (
        <div className="catalog-browser">
          <aside className="catalog-list" aria-label="Source tables">
            <label className="catalog-filter">
              <Search aria-hidden="true" />
              <input type="search" aria-label="Filter tables" placeholder="Filter tables or columns…" value={filter}
                onChange={e => setFilter(e.target.value)} />
            </label>
            <div className="catalog-tools">
              <div className="catalog-count">
                <span className="muted tiny">
                  {query ? `${count(list.total)} ${list.total === 1 ? "table matches" : "tables match"}`
                    : <>{count(list.total)} tables · {count(list.published_count)} published{list.draft_count > 0 && ` · ${count(list.draft_count)} in draft`}</>}
                </span>
                {domain && list.total > 0 && <Button variant="text" size="small" onClick={pickAll}>{query ? "Select all that match" : "Select all"}</Button>}
              </div>
              {(picked.size > 0 || pickNote) && <div className="catalog-selection" role="region" aria-label="Selected tables">
                {picked.size > 0 && <div className="catalog-selection-row">
                  <strong role="status">{picked.size.toLocaleString()} selected</strong>
                  <Button variant="text" size="small" onClick={() => { setPicked(new Set()); setPickNote(null); }}>Clear</Button>
                </div>}
                {pickNote && <p className="small muted" role="status">{pickNote}</p>}
                {picked.size > list.room && <p className="small warn-text">This catalog has room for {count(list.room)} more {list.room === 1 ? "dataset" : "datasets"}.</p>}
                {picked.size > 0 && <Button variant="primary" disabled={!domain} onClick={() => setPublishing(true)}>
                  Create {picked.size.toLocaleString()} {picked.size === 1 ? "dataset" : "datasets"}…</Button>}
              </div>}
            </div>
            <ul ref={listRef} aria-busy={loading || undefined}>
              {items.map((x, index) => (
                <li key={x.name} className="catalog-row">
                  <input type="checkbox" className="catalog-pick" checked={picked.has(x.name)} disabled={!!x.dataset || !domain}
                    aria-label={x.dataset ? `${x.name} already has a dataset` : `Select ${x.name}`}
                    title={x.dataset ? "Already has a dataset" : !domain ? "Choose a domain first" : "Select to create several datasets at once"}
                    onChange={e => tick(index, e.target.checked, !!(e.nativeEvent as MouseEvent).shiftKey)} />
                  <button type="button" className="catalog-item" aria-current={x.name === sel || undefined}
                    onClick={() => setSel(x.name)}>
                    <span className="catalog-item-text">
                      <span className="mono catalog-item-name" title={x.name}>{x.name}</span>
                      {x.matched_columns?.length > 0 && (
                        <small className="mono catalog-item-match" title={x.matched_columns.join(", ")}>
                          <span className="sr-only">columns </span>{x.matched_columns.join(", ")}
                        </small>
                      )}
                    </span>
                    {x.draft ? <span className="dot" role="img" aria-label={`Draft dataset ${x.dataset}`} title="Draft dataset, not yet published" />
                      : x.dataset && <Check className="catalog-item-published" role="img" aria-label={`Published as ${x.dataset}`} />}
                    <span className="catalog-item-count" aria-label={rowsLabel(x)}
                      title={x.row_count_estimated ? ESTIMATED : undefined}>{rows(x)}</span>
                  </button>
                </li>
              ))}
              {items.length === 0 && <li className="muted small">No table or column matches “{query}”.</li>}
            </ul>
            <Pager offset={offset} total={list.total} set={setOffset} size={PAGE} />
          </aside>

          {sel && !t && (
            <section className="catalog-detail" aria-label={`Table ${sel}`}>
              {detail?.error ? <Alert tone="danger"><p className="err-text">{detail.error}</p></Alert>
                : <LoadState label={`Loading ${sel}…`} />}
            </section>
          )}
          {t && (
            <section className="catalog-detail" aria-label={`Table ${t.name}`}>
              <header className="catalog-detail-header">
                <div className="grow">
                  <h2 className="mono">{t.name}</h2>
                  <div className="muted small">
                    <span title={t.row_count_estimated ? ESTIMATED : undefined}>{rows(t)} rows</span> · {count(t.column_count)} columns
                  </div>
                </div>
                {t.draft
                  ? <span className="small catalog-published"><span className="dot" aria-hidden="true" />Draft dataset <Link path={`datasets/${t.dataset}`}>{t.dataset}</Link> in {csId}</span>
                  : t.dataset
                  ? <span className="small catalog-published"><Check aria-hidden="true" />Published as <Link path={`datasets/${t.dataset}`}>{t.dataset}</Link></span>
                  : <Button variant="primary" disabled={!domain} onClick={publish}
                      title="Add this table as a draft dataset and open it for editing">Create draft dataset</Button>}
              </header>
              <Tabs tabs={TABS} active={tab} onChange={setTab} label="Table detail" />

              {tab === "Columns" && (
                <DataTable dense className="catalog-columns" aria-label={`${t.name} columns`}>
                  <thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th><span className="sr-only">Profile</span></th></tr></thead>
                  <tbody>
                    {t.columns.map((c: any) => (
                      <Fragment key={c.name}>
                        <tr className={profile?.column === c.name ? "selected" : ""}>
                          <td>
                            <span className="mono">{c.name}</span>{c.pk && <Badge className="catalog-key" title="Primary key">PK</Badge>}
                            {refs(c.name).map((fk: any) => (
                              <small key={fk.ref_table + fk.ref_column} className="mono">→ {fk.ref_table}.{fk.ref_column}</small>
                            ))}
                          </td>
                          <td className="mono nowrap" title={c.type}>{shortType(c.type)}</td>
                          <td className={c.nullable ? "muted" : ""}>{c.nullable ? "yes" : "no"}</td>
                          <td className="catalog-profile-action">
                            <Button variant="text" size="small" aria-expanded={profile?.column === c.name}
                              aria-label={`Profile ${c.name}`} onClick={() => prof(c.name)}>Profile</Button>
                          </td>
                        </tr>
                        {profile?.column === c.name && (
                          <tr className="catalog-profile"><td colSpan={4}><ColumnProfile profile={profile!} /></td></tr>
                        )}
                      </Fragment>
                    ))}
                  </tbody>
                </DataTable>
              )}

              {tab === "Sample data" && (
                !sample || sample.loading ? <LoadState label="Loading sample rows…" />
                : sample.error ? <Alert tone="danger"><p className="err-text">{sample.error}</p></Alert>
                : <>
                    <div className="muted tiny">First {sample.rows.length} rows</div>
                    <div className="catalog-sample"><ResultTable columns={sample.columns} rows={sample.rows} /></div>
                  </>
              )}
            </section>
          )}
        </div>
      )}
      {publishing && <PublishTables tables={[...picked]} onClose={() => setPublishing(false)} onDone={published} />}
    </Page>
  );
}

function ColumnProfile({ profile }: { profile: { column: string; data?: any; error?: string } }) {
  if (profile.error) return <span className="err-text small">{profile.error}</span>;
  const p = profile.data;
  if (!p) return <span className="muted small">Profiling {profile.column}…</span>;
  return (
    <div className="catalog-profile-body">
      <div className="small">{p.truncated && "First "}{count(p.rows)} rows · {count(p.nulls)} empty · {count(p.distinct)} distinct
        {p.truncated && <span className="muted"> · the rows after them were not read</span>}</div>
      {p.top_values?.length > 0 && (
        <div className="chips">
          {p.top_values.slice(0, 8).map((v: any) => (
            <span key={String(v.value)} className="chip static small">
              <span className="mono">{v.value === null ? "∅" : String(v.value)}</span> <span className="muted">{count(v.count)}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
