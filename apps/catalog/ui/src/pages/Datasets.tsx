import { CertBadges, DomainNotice } from "../components";
import { useApp, useDomainDatasets } from "../state";
import { Card, EmptyState, Link, ListRow, Page, PageHeader } from "../ui";
import { refOf } from "../model";
import { ListFilter, ListMore, useWindow } from "../lists";

export function Datasets() {
  const { domain, model, user } = useApp();
  const datasets = useDomainDatasets();
  const list = useWindow(datasets, d => [d.label, d.name, d.row_meaning, d.source]);
  return (
    <Page>
      <PageHeader title="Datasets" meta={model.elements.domain[domain]?.label}
        actions={domain && user.role !== "viewer" && <Link variant="default" size="small" path="studio/source">+ Dataset</Link>} />
      {!domain ? <DomainNotice action="organize datasets" /> : datasets.length ? (
        <div className="stack">
        <ListFilter list={list} label="Find a dataset" />
        {list.visible.length > 0 && <Card as="div" className="flush">
          {list.visible.map(dataset => (
            <ListRow key={dataset.name}>
              <div>
                <Link path={`datasets/${dataset.name}`}>{dataset.label}</Link>
                {dataset.row_meaning && <small>{dataset.row_meaning}</small>}
              </div>
              <CertBadges refKey={refOf(model, dataset.name)} allowCertify={false} compact />
            </ListRow>
          ))}
        </Card>}
        <ListMore list={list} noun="datasets" />
        </div>
      ) : (
        <EmptyState className="stack">
          <div>No datasets in this domain.</div>
          {user.role !== "viewer" && <div>To add one, publish a source table from the <Link path="technical">Technical catalog</Link>.</div>}
        </EmptyState>
      )}
    </Page>
  );
}
