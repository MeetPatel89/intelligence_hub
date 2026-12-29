import { CertBadges, DomainNotice } from "../components";
import { useApp, useDomainDatasets } from "../state";
import { Button, Card, EmptyState, Link, ListRow, Page, PageHeader } from "../ui";
import { refOf } from "../model";
import { ListFilter, ListMore, useWindow } from "../lists";
import { datasetReview, ReviewBanner, UnreviewedFilter } from "../trust";

export function Datasets() {
  const { domain, model, user, route, go } = useApp();
  const datasets = useDomainDatasets();
  // What nobody has reviewed of these datasets and their fields: one notice, and a filter on the list
  // (?show=unreviewed). The index counts each dataset's, so nothing more is read.
  const reviews = datasets.map(dataset => datasetReview(model, dataset.name));
  const review = { unreviewed: reviews.reduce((n, one) => n + one.unreviewed, 0), total: reviews.reduce((n, one) => n + one.total, 0) };
  const waiting = datasets.filter((_, at) => reviews[at].unreviewed > 0);
  const only = route.query.get("show") === "unreviewed";
  const list = useWindow(only ? waiting : datasets, d => [d.label, d.name, d.row_meaning, d.source]);
  const label = model.elements.domain[domain]?.label;
  return (
    <Page>
      <PageHeader title="Datasets" meta={label}
        actions={domain && user.role !== "viewer" && <Link variant="default" size="small" path="studio/source">+ Dataset</Link>} />
      {!domain ? <DomainNotice action="organize datasets" /> : datasets.length ? (
        <div className="stack">
        <ReviewBanner unreviewed={review.unreviewed} total={review.total} where={`the datasets of ${label || "this domain"}`} />
        <div className="row gap wrap">
          <ListFilter list={list} label="Find a dataset" />
          <UnreviewedFilter count={waiting.length} on={only} onChange={on => go(on ? "datasets?show=unreviewed" : "datasets")} />
        </div>
        {only && !waiting.length && <EmptyState title="Nothing left to review here"
          action={<Button size="small" onClick={() => go("datasets")}>Show all datasets</Button>}>
          Every dataset of this domain and each of its fields has been reviewed.</EmptyState>}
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
        <ListMore list={list} noun={only ? "datasets to review" : "datasets"} />
        </div>
      ) : (
        <EmptyState className="stack">
          <div>No datasets in this domain.</div>
          {user.role !== "viewer" && <div>To add one, publish a source table from the <Link path="technical">Technical catalog</Link>,
            or <Link path="dictionary">import a data dictionary</Link>.</div>}
        </EmptyState>
      )}
    </Page>
  );
}
