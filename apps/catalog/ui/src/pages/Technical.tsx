import { Check, Search } from "../ui/icons";
import { Alert, Badge, Button, DataTable, EmptyState, Link, LoadState, Page, PageHeader, Tabs } from "../ui";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { api, qs } from "../api";
import { useApp, useLoad } from "../state";
import { DomainNotice, ResultTable } from "../components";

const TABS = ["Columns", "Sample data"];
const count = (n: unknown) => (typeof n === "number" ? n.toLocaleString() : "—");
// Large sources report the row count their engine records rather than counting rows; mark those as estimates.
const ESTIMATED = "Estimated from database statistics";
const rows = (t: any) => (t.row_count_estimated ? `~${count(t.row_count)}` : count(t.row_count));
const rowsLabel = (t: any) => `${t.row_count_estimated ? "about " : ""}${count(t.row_count)} rows`;
// Collation is storage detail; keep it in the tooltip so the type column stays scannable.
const shortType = (type: string) => type.replace(/\s+COLLATE\s+\S+/i, "");

export function Technical({onCreated}: {onCreated?: (id: string, cs: string) => void} = {}) {
  const { csId, setCsId, go, toast, refreshAll, setAssistantSeed, setRightTab, status, domain } = useApp();
  const [tables, reloadTables, loading, error] = useLoad(() => api.get(`/api/technical/tables${qs({ cs: csId, domain })}`), [csId, domain]);
  const [sel, setSel] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [tab, setTab] = useState(TABS[0]);
  const [samples, setSamples] = useState<Record<string, any>>({});
  const [profile, setProfile] = useState<{ column: string; data?: any; error?: string } | null>(null);
  const all: any[] = tables || [];
  const t = all.find(x => x.name === sel);
  const shown = useMemo(() => all.filter(x => x.name.toLowerCase().includes(filter.trim().toLowerCase())), [all, filter]);
  const published = all.filter(x => x.dataset && !x.draft).length;
  const drafts = all.filter(x => x.draft).length;
  const sample = sel ? samples[sel] : null;

  // Keep a table selected so the detail pane is never blank.
  useEffect(() => { if (all.length && !all.some(x => x.name === sel)) setSel(all[0].name); }, [tables]);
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
      setRightTab("assistant");
      setTimeout(() => setAssistantSeed(status?.llm?.tools ? "Model this dataset with me" : "interview"), 400);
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
      <DomainNotice action="publish a source table as a draft dataset" />
      {error && (
        <Alert tone="danger">
          <h3>Could not load source tables</h3>
          <p className="err-text">{error}</p>
          <Button onClick={reloadTables}>Retry connection</Button>
        </Alert>
      )}
      {loading && <LoadState label="Loading source tables…" />}
      {!error && !loading && tables?.length === 0 && <EmptyState>No tables found in the configured schema.</EmptyState>}
      {!error && all.length > 0 && (
        <div className="catalog-browser">
          <aside className="catalog-list" aria-label="Source tables">
            <label className="catalog-filter">
              <Search aria-hidden="true" />
              <input type="search" aria-label="Filter tables" placeholder="Filter tables…" value={filter}
                onChange={e => setFilter(e.target.value)} />
            </label>
            <div className="muted tiny">{all.length} tables · {published} published{drafts > 0 && ` · ${drafts} in draft`}</div>
            <ul>
              {shown.map(x => (
                <li key={x.name}>
                  <button type="button" className="catalog-item" aria-current={x.name === sel || undefined}
                    onClick={() => setSel(x.name)}>
                    <span className="mono catalog-item-name" title={x.name}>{x.name}</span>
                    {x.draft ? <span className="dot" role="img" aria-label={`Draft dataset ${x.dataset}`} title="Draft dataset, not yet published" />
                      : x.dataset && <Check className="catalog-item-published" role="img" aria-label={`Published as ${x.dataset}`} />}
                    <span className="catalog-item-count" aria-label={rowsLabel(x)}
                      title={x.row_count_estimated ? ESTIMATED : undefined}>{rows(x)}</span>
                  </button>
                </li>
              ))}
              {shown.length === 0 && <li className="muted small">No tables match “{filter}”.</li>}
            </ul>
          </aside>

          {t && (
            <section className="catalog-detail" aria-label={`Table ${t.name}`}>
              <header className="catalog-detail-header">
                <div className="grow">
                  <h2 className="mono">{t.name}</h2>
                  <div className="muted small">
                    <span title={t.row_count_estimated ? ESTIMATED : undefined}>{rows(t)} rows</span> · {t.columns.length} columns
                  </div>
                </div>
                {t.draft
                  ? <span className="small catalog-published"><span className="dot" aria-hidden="true" />Draft dataset <Link path={`datasets/${t.dataset}`}>{t.dataset}</Link> in {csId}</span>
                  : t.dataset
                  ? <span className="small catalog-published"><Check aria-hidden="true" />Published as <Link path={`datasets/${t.dataset}`}>{t.dataset}</Link></span>
                  : <Button variant="primary" disabled={!domain} onClick={publish}>Publish as dataset</Button>}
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
    </Page>
  );
}

function ColumnProfile({ profile }: { profile: { column: string; data?: any; error?: string } }) {
  if (profile.error) return <span className="err-text small">{profile.error}</span>;
  const p = profile.data;
  if (!p) return <span className="muted small">Profiling {profile.column}…</span>;
  return (
    <div className="catalog-profile-body">
      <div className="small">{count(p.rows)} rows · {count(p.nulls)} empty · {count(p.distinct)} distinct</div>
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
