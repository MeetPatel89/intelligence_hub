import { Alert, Badge, Button, Card, DataTable, Disclosure, EmptyState, Link, ListRow, Page, PageHeader } from "../ui";
import { RefLink } from "../components";
import { useDialogs } from "../ui/Dialog";
import { api, qs } from "../api";
import { useApp, useLoad, usePaged } from "../state";
import { AnswerForm, CheckedIssues, ChecksSummary, ROLE_LABEL, RunChecks, ShowMore, refLabel } from "../components";
import { SET_ASIDE } from "./ChangeSets";

import { DomainUsage } from "../usage";

const DEMO = [
  ["Ask a question and find the mistake", "As m.chen (viewer), open Verify and ask the first example question. Five licenses come back; three have no product line. Report step 4 as “Wrong rows included”."],
  ["Triage with the assistant", "As r.kim (reviewer), open Issues and click “Draft fix”. The assistant proposes adding Qualify to the relationship and a regression example."],
  ["Review and publish", "Open the change set: business-language diff, YAML diff, and impact (5 rows → 2). Accept both proposals (the example needs a business owner or reviewer) and publish."],
  ["See that it stuck", "Back as m.chen, Home says the report was fixed and in which version, with a link to the change. The relationship's Inspector shows the decision and the regression example that now guards it."],
  ["Paste reference SQL", "As j.doe (developer), open the Knowledge Studio, load a sample variant and extract. Run previews the rows; “Accept all safe” takes the findings that need no decision. Look at the conflicts with the published model and the Holder type crosstab."],
  ["Compare the four variants", "Knowledge Studio → Compare variants → Compare. The structure table shows where the queries differ; the cases table finds the producers that tell them apart (no key, both keys). Pick the intended semantics and create counterexample tests."],
  ["Onboard a table", "In Technical catalog, publish PRODUCER_APPOINTMENTS. The assistant runs the interview and routes business questions to a.patel."],
  ["Answer as the business owner", "Switch to a.patel. Home shows the questions; an answer like “A = Active, T = Terminated” becomes a value-set proposal, a row-meaning answer becomes a row-meaning proposal. Certify meanings field by field."],
  ["Edit as code", "Open a dataset's Code tab, change YAML and save: it becomes an atomic proposal reviewed in business language. Change a field id and the review asks whether it is a rename; long SQL lives in .sql files in the exported zip."],
  ["Work in a second domain", "Switch the domain in the header to Agent Contracting: its own datasets, examples and identifier default, sharing Producers with licensing."],
  ["Adjust one answer without changing the model", "In Verify, use “For this session…” on a relationship step to drop or keep unmatched rows. It is shown in the interpretation and never saved."],
];

const CLINVAR_WALKTHROUGH = [
  ["Find a reported conflict", "In Verify, ask the first example question. Look for Variation ID 35839 and inspect how the condition and classification apply to the same RCV."],
  ["Inspect the submissions", "In Knowledge Studio, run the first two samples. The first returns one variant. The second shows the nine submissions linked to its cystic fibrosis interpretation."],
  ["Explore the mappings", "Open Interpretations and inspect Values. In Verify, compare “Show P/LP interpretations” with “Show Likely pathogenic interpretations”."],
];

export function Home() {
  const { confirm } = useDialogs();
  const { user, setCsId, toast, refreshAll, model, domain, status } = useApp();
  const clinvar = status.profile === "clinvar";
  const blank = status.profile === "blank";
  // Each list asks the server for what it shows: this role's open questions, the newest live change sets and
  // reports, and this person's fixed reports they have not dismissed.
  const questions = usePaged(`/api/questions${qs({ status: "open", role: user.role === "reviewer" ? null : user.role })}`);
  const changeSets = usePaged(`/api/changesets${qs({ exclude: SET_ASIDE.join(","), limit: 8 })}`);
  const corrections = usePaged("/api/corrections?limit=8");
  const fixedReports = usePaged(`/api/corrections${qs({ status: "resolved", reported_by: user.name, acknowledged: false })}`);
  const [validation] = useLoad(() => api.get("/api/validate"), []);
  const [examples] = useLoad(() => api.get(`/api/examples${qs({ domain })}`), [domain]);
  const [assistantMetrics] = useLoad(() => user.role === "viewer" ? Promise.resolve(null)
    : api.get(`/api/assistant/metrics${qs({ domain })}`), [domain, user.role]);
  // Design 7.4: the reporter is told when their report was fixed, and by which version.
  const fixed = fixedReports.items;
  const ack = async (id: string) => {
    await api.post(`/api/corrections/${id}/ack`);
    fixedReports.reload();
  };

  const mine = questions.items;
  const reloadQ = questions.reload;
  const reset = async () => {
    const message = blank ? "Delete this workspace's local catalog history and start with an empty catalog?"
      : clinvar ? "Restore the initial ClinVar catalog and discard its local edits?" : "Reset demo data and catalog to the seeded state?";
    if (!(await confirm({ title: blank || clinvar ? "Reset local catalog" : "Reset demo", message, action: "Reset", destructive: true }))) return;
    await api.post("/api/admin/reset");
    setCsId(null);
    refreshAll();
    toast(blank ? "Local catalog cleared" : clinvar ? "ClinVar catalog reset" : "Demo reset");
  };

  return (
    <Page>
      <PageHeader title={`My work — ${user.name} (${ROLE_LABEL[user.role]})`}
        actions={<Button size="small" onClick={reset}>{blank || clinvar ? "Reset local catalog" : "Reset demo"}</Button>} />
      {blank && !Object.keys(model.elements.domain).length && (
        <Card as="div">
          Create a domain using <b>Domain → + New domain…</b> in the header, then open <Link path="studio/import">Knowledge Studio</Link> to run your SQL and extract proposals.
          You can inspect tables in the <Link path="technical">Technical catalog</Link>.
        </Card>
      )}
      {fixed.map((c: any) => (
        <Alert tone="success" key={c.id} className="cluster between">
          <span>
            <b>Your report {c.id} was fixed</b>{c.resolved_version ? ` in v${c.resolved_version}` : ""}: “{c.question}”.{" "}
            {c.change_set_id && <Link path={`changesets/${c.change_set_id}`}>See what changed ({c.change_set_id})</Link>}
            {c.tests_added?.length > 0 && <span className="muted small"> · {c.tests_added.length} regression example(s) now guard it</span>}
          </span>
          <span className="row gap">
            <Link variant="default" size="small" path="verify">Ask again</Link>
            <Button size="small" onClick={() => ack(c.id)}>Dismiss</Button>
          </span>
        </Alert>
      ))}
      <div className="home-columns">
        <Card>
          <h2>Questions for me ({questions.total})</h2>
          {mine.length === 0 && <EmptyState>Nothing waiting for your input.</EmptyState>}
          {mine.map((q: any) => (
            <div key={q.id} className="question">
              <div className="small muted">
                {q.asked_by} → {ROLE_LABEL[q.ask_role]} · about{" "}
                <RefLink targetRef={q.about} title={q.about}>{refLabel(model, q.about)}</RefLink> {q.blocking && <Badge kind="err">blocking</Badge>}
              </div>
              <div>{q.text}</div>
              <AnswerForm q={q} onDone={reloadQ} />
            </div>
          ))}
          <ShowMore list={questions} noun="questions" />
        </Card>
        <div className="stack">
        <Card>
          <h3>Change sets</h3>
          {changeSets.more && <div className="small"><Link path="changesets">All {changeSets.total.toLocaleString()} change sets</Link></div>}
          {changeSets.items.map((c: any) => (
            <ListRow key={c.id}>
              <Link path={`changesets/${c.id}`}>
                {c.id}: {c.title}
              </Link>
              <span>
                <Badge kind={c.status === "published" ? "ok" : "pending"}>{c.status === "published" ? `v${c.published_version}` : c.status}</Badge>{" "}
                <span className="muted small">{c.counts?.pending || 0} pending{c.counts?.conflict ? `, ${c.counts.conflict} conflict(s)` : ""}</span>
              </span>
            </ListRow>
          ))}
        </Card>
        <Card>
          <h3>Reported issues</h3>
          {corrections.items.length === 0 && <div className="muted">No issues reported.</div>}
          {corrections.more && <div className="small"><Link path="issues">All {corrections.total.toLocaleString()} issues</Link></div>}
          {corrections.items.map((c: any) => (
            <ListRow key={c.id}>
              <Link path="issues">{c.id}</Link> {c.question} <Badge kind={c.status === "resolved" ? "ok" : "warn"}>{c.status}</Badge>
            </ListRow>
          ))}
        </Card>
        <Card>
          <h3>Verified examples (published, {model.elements.domain[domain]?.label})</h3>
          {examples?.length === 0 && <div className="muted">No verified examples in this domain yet. Save one from Verify.</div>}
          {examples?.length > 0 && <div className="checks-summary small">
            <RunChecks path="/api/examples/run" body={{ domain }} label="Run tests" />
          </div>}
          {(examples || []).map((e: any) => (
            <ListRow key={e.id}>
              <span className="grow">
                {e.pending ? <Badge kind="pending">not run</Badge> : <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge>}{" "}
                {e.question} {!e.pending && <span className="muted small">{e.row_count} rows</span>}
              </span>
            </ListRow>
          ))}
        </Card>
        </div>
      </div>
      <div className="stack">
        <Card>
          <h3>Published model checks</h3>
          <ChecksSummary checks={validation?.checks}><RunChecks body={{}} /></ChecksSummary>
          <CheckedIssues validation={validation} query={{}} />
        </Card>
        {user.role !== "viewer" && <DomainUsage domain={domain} />}
        {user.role !== "viewer" && assistantMetrics && <Card>
          <Disclosure title="Assistant review outcomes">
            <p className="small muted">{assistantMetrics.runs} assistant turns in this domain. Acceptance uses reviewed proposals only; pending proposals are counted separately.</p>
            {assistantMetrics.proposals.length > 0 ? <DataTable dense tall>
              <thead><tr><th>Mode / kind</th><th>Accepted</th><th>Rejected</th><th>Pending</th><th>Accepted with edits</th><th>Acceptance</th></tr></thead>
              <tbody>{assistantMetrics.proposals.map((group: any) => <tr key={`${group.mode}/${group.kind}`}>
                <td>{group.mode} / {group.kind.replaceAll("_", " ")}</td><td>{group.accepted}</td><td>{group.rejected}</td>
                <td>{group.pending + group.conflict}</td><td>{group.edited_before_accept}</td>
                <td>{group.acceptance_rate === null ? "—" : `${Math.round(group.acceptance_rate * 100)}%`}</td>
              </tr>)}</tbody>
            </DataTable> : <div className="muted small">No assistant proposals yet.</div>}
            <p className="small">Questions: {assistantMetrics.questions.answered} answered · {assistantMetrics.questions.open} open · {assistantMetrics.questions.abandoned} closed without an answer.</p>
            {assistantMetrics.proposals.flatMap((group: any) => group.rejection_reasons).map((reason: string, i: number) =>
              <div key={i} className="small muted">Rejection: {reason}</div>)}
          </Disclosure>
        </Card>}
        {!blank && <Card>
          <Disclosure title="Demo walkthrough">
          <ol className="demo">
            {(clinvar ? CLINVAR_WALKTHROUGH : DEMO).map(([t, d]) => (
              <li key={t}>
                <b>{t}.</b> {d}
              </li>
            ))}
          </ol>
          </Disclosure>
        </Card>}
      </div>
    </Page>
  );
}
