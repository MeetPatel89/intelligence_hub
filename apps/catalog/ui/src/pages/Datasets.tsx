import { CertBadges, DomainNotice } from "../components";
import { useApp, useDomainDatasets } from "../state";
import { Card, EmptyState, Link, ListRow, Page, PageHeader } from "../ui";

export function Datasets() {
  const { domain, model, user } = useApp();
  const datasets = useDomainDatasets();
  return (
    <Page>
      <PageHeader title="Datasets" meta={model.elements.domain[domain]?.label} />
      {!domain ? <DomainNotice action="organize datasets" /> : datasets.length ? (
        <Card as="div" className="flush">
          {datasets.map(dataset => (
            <ListRow key={dataset.id}>
              <div>
                <Link path={`datasets/${dataset.id}`}>{dataset.label}</Link>
                {dataset.row_meaning && <small>{dataset.row_meaning}</small>}
              </div>
              <CertBadges refKey={`dataset:${dataset.id}`} allowCertify={false} compact />
            </ListRow>
          ))}
        </Card>
      ) : (
        <EmptyState className="stack">
          <div>No datasets in this domain.</div>
          {user.role !== "viewer" && <div>To add one, publish a source table from the <Link path="technical">Technical catalog</Link>.</div>}
        </EmptyState>
      )}
    </Page>
  );
}
