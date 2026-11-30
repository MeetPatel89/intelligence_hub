import { CertBadges, DomainNotice } from "../components";
import { useApp, useDomainDatasets } from "../state";
import { Badge, Card, EmptyState, Link, ListRow, Page, PageHeader } from "../ui";
import { refOf } from "../model";

export function Datasets() {
  const { domain, model, user } = useApp();
  const datasets = useDomainDatasets();
  return (
    <Page>
      <PageHeader title="Datasets" meta={model.elements.domain[domain]?.label}
        actions={domain && user.role !== "viewer" && <Link variant="default" size="small" path="studio/create?type=base_query">+ Base query</Link>} />
      {!domain ? <DomainNotice action="organize datasets" /> : datasets.length ? (
        <Card as="div" className="flush">
          {datasets.map(dataset => (
            <ListRow key={dataset.name}>
              <div>
                <Link path={`datasets/${dataset.name}`}>{dataset.label}</Link>
                {model.elements.base_query?.[dataset.name] && <> <Badge title="A reviewed SELECT queried like a dataset">base query</Badge></>}
                {dataset.row_meaning && <small>{dataset.row_meaning}</small>}
              </div>
              <CertBadges refKey={refOf(model, dataset.name)} allowCertify={false} compact />
            </ListRow>
          ))}
        </Card>
      ) : (
        <EmptyState className="stack">
          <div>No datasets in this domain.</div>
          {user.role !== "viewer" && <div>To add one, publish a source table from the <Link path="technical">Technical catalog</Link>,
            or create a <Link path="studio/create?type=base_query">base query</Link> from a SELECT.</div>}
        </EmptyState>
      )}
    </Page>
  );
}
