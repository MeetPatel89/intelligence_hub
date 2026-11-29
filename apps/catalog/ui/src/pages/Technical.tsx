import { Check } from "../ui/icons";
import { Alert, Badge, Button, Card, DataTable, EmptyState, Link, LoadState, Page, PageHeader } from "../ui";
import { useState } from "react";
import { api, qs } from "../api";
import { useApp, useLoad } from "../state";
import { DomainNotice, ResultTable } from "../components";

export function Technical({onCreated}: {onCreated?: (id: string, cs: string) => void} = {}) {
  const { csId, setCsId, go, toast, refreshAll, setAssistantSeed, setRightTab, status, domain } = useApp();
  const [tables, reloadTables, loading, error] = useLoad(() => api.get(`/api/technical/tables${qs({ cs: csId, domain })}`), [csId, domain]);
  const [sel, setSel] = useState<string | null>(null);
  const [sample, setSample] = useState<any>(null);
  const [profile, setProfile] = useState<any>(null);
  const t = (tables || []).find((x: any) => x.name === sel);

  const open = async (name: string) => {
    setSel(name);
    setProfile(null);
    setSample(await api.get(`/api/technical/tables/${name}/sample`));
  };
  const prof = async (column: string) => setProfile(await api.post("/api/technical/profile", { table: sel, column }));
  const publish = async () => {
    try {
      const r = await api.post("/api/technical/publish", { table: sel, cs_id: csId, domain });
      setCsId(r.change_set_id);
      toast(`Draft dataset ${r.dataset_id} added to ${r.change_set_id}`);
      refreshAll();
      if (onCreated) { onCreated(r.dataset_id, r.change_set_id); return; }
      go(`datasets/${r.dataset_id}`);
      setRightTab("assistant");
      setTimeout(() => setAssistantSeed(status?.llm?.tools ? "Model this dataset with me" : "interview"), 400);
    } catch (e: any) {
      toast(e.message, "err");
    }
  };

  return (
    <Page>
      <PageHeader title="Technical catalog" />
      <DomainNotice action="publish a source table as a draft dataset" />
      <div className="muted small">{status.profile === "blank" ? "Configured source" : status.profile === "clinvar" ? "ClinVar · October 2026" : "Producer licensing demo"} · {status.source === "azure-sql" ? "Azure SQL" : "SQLite"}{status.schema && ` · ${status.schema}`}</div>
      {error && (
        <Alert tone="danger">
          <h3>Could not load source tables</h3>
          <p className="err-text">{error}</p>
          <Button onClick={reloadTables}>Retry connection</Button>
        </Alert>
      )}
      {loading && <LoadState label="Loading source tables…" />}
      {!error && !loading && tables?.length === 0 && <EmptyState>No tables found in the configured schema.</EmptyState>}
      {!error && <div className="split">
        <DataTable dense tall>
          <thead><tr><th>Table</th><th>Rows</th><th>Published as</th></tr></thead>
          <tbody>
            {(tables || []).map((x: any) => (
              <tr key={x.name} className={x.name === sel ? "selected" : ""} onClick={() => open(x.name)}>
                <td className="mono"><Button variant="text" onClick={event => { event.stopPropagation(); open(x.name); }}>{x.name}</Button></td>
                <td>{x.row_count}</td>
                <td>{x.dataset ? <Link path={`datasets/${x.dataset}`} onClick={e => e.stopPropagation()}>{x.dataset}</Link> : <Badge kind="warn">not published</Badge>}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
        {t && (
          <div>
            <div className="row between">
              <h3 className="mono">{t.name}</h3>
              {!t.dataset && <Button variant="primary" disabled={!domain} onClick={publish}>Publish as dataset</Button>}
            </div>
            <DataTable dense tall>
              <thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th>PK</th>{t.foreign_keys.length > 0 && <th>References</th>}<th /></tr></thead>
              <tbody>
                {t.columns.map((c: any) => (
                  <tr key={c.name}>
                    <td className="mono">{c.name}</td><td>{c.type}</td><td>{c.nullable ? "yes" : "no"}</td><td>{c.pk && <Check className="inline-icon" role="img" aria-label="Primary key" />}</td>
                    {t.foreign_keys.length > 0 && <td className="mono">{t.foreign_keys.filter((fk: any) => fk.column === c.name)
                      .map((fk: any) => `${fk.ref_table}.${fk.ref_column}`).join(", ")}</td>}
                    <td><Button variant="text" size="small" onClick={() => prof(c.name)}>profile</Button></td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
            {profile && (
              <Card as="div" className="small">
                <b className="mono">{profile.column}</b>: {profile.rows} rows, {profile.nulls} empty, {profile.distinct} distinct. Top:{" "}
                {profile.top_values.map((v: any) => `${v.value} (${v.count})`).join(", ")}
              </Card>
            )}
            {sample && <><h4>Sample</h4><ResultTable columns={sample.columns} rows={sample.rows} /></>}
          </div>
        )}
      </div>}
    </Page>
  );
}
