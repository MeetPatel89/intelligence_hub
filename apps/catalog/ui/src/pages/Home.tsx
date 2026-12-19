import { Alert, Badge, Button, Card, DataTable, Disclosure, EmptyState, Link, ListRow, Page, PageHeader, StatTile } from "../ui";
import { Check, CircleAlert, GitBranch, ListChecks, MessageSquare } from "../ui/icons";
import { useDialogs } from "../ui/Dialog";
import { api, qs } from "../api";
import { useApp, useLoad, usePaged } from "../state";
import { CheckedIssues, ChecksSummary, QuestionCard, ROLE_LABEL, RunChecks, ShowMore } from "../components";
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
  const { user, csId, setCsId, toast, refreshAll, model, domain, status } = useApp();
  const clinvar = status.profile === "clinvar";
  const blank = status.profile === "blank";
  // Each list asks the server for what it shows: this role's open questions, the newest live change sets and
  // reports, and this person's fixed reports they have not dismissed.
  const questions = usePaged(`/api/questions${qs({ status: "open", role: user.role === "reviewer" ? null : user.role })}`);
  const changeSets = usePaged(`/api/changesets${qs({ exclude: SET_ASIDE.join(","), limit: 8 })}`);
  const corrections = usePaged("/api/corrections?limit=8");
  const openIssues = usePaged("/api/corrections?open=true&limit=1").total;
  const fixedReports = usePaged(`/api/corrections${qs({ status: "resolved", reported_by: user.name, acknowledged: false })}`);
  const [validation] = useLoad(() => api.get("/api/validate"), []);
  const [examples] = useLoad(() => api.get(`/api/examples${qs({ domain })}`), [domain]);
  const [assistantMetrics] = useLoad(() => user.role === "viewer" ? Promise.resolve(null)
    : api.get(`/api/assistant/metrics${qs({ domain })}`), [domain, user.role]);
  // Knowledge Studio decisions still open in this domain: one count, for the notice.
  const [decisions] = useLoad(() => user.role === "viewer" ? Promise.resolve(null)
    : api.get(`/api/studio/inbox${qs({ domain, limit: 1 })}`).catch(() => null), [domain, user.role]);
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

  const waiting = (c: any) => (c.counts?.pending || 0) + (c.counts?.conflict || 0);
  const active = changeSets.items.find((c: any) => c.id === csId);
  const toReview = active ? waiting(active) : changeSets.items.filter((c: any) => c.status === "open").reduce((n: number, c: any) => n + waiting(c), 0);
  const ran = (examples || []).filter((e: any) => !e.pending);
  const passing = ran.filter((e: any) => e.passed).length;
  const domainLabel = model.elements.domain[domain]?.label;
  const noDomain = blank && !Object.keys(model.elements.domain).length;
  const quiet = !mine.length && !fixed.length && !decisions?.total;

  return (
    <Page>
      <PageHeader title="My work" meta={[user.name, ROLE_LABEL[user.role], domainLabel].filter(Boolean).join(" · ")} />
      {noDomain && ["developer", "reviewer"].includes(user.role) && (
        <Card as="div" className="stack">
          <h2>Get started</h2>
          <div className="steps-card">
            <div><span className="step-number">1</span><b>Create a domain</b>
              <span>Use <b>Domain → + New domain…</b> in the header to name the business area.</span></div>
            <div><span className="step-number">2</span><b>Add queries</b>
              <span>Open <Link path="studio/import">Knowledge Studio</Link>, run your SQL and extract proposals. Tables are in the <Link path="technical">Technical catalog</Link>.</span></div>
            <div><span className="step-number">3</span><b>Review and publish</b>
              <span>Owners answer the questions that come up; the change set is reviewed, then published.</span></div>
          </div>
        </Card>
      )}
      <div className="stat-tiles">
        <StatTile icon={MessageSquare} value={questions.total.toLocaleString()} label={questions.total === 1 ? "Question for you" : "Questions for you"}
          tone={questions.total ? "warning" : undefined} />
        <StatTile icon={GitBranch} value={toReview.toLocaleString()} label={active ? `To review in ${active.id}` : "Changes to review"}
          path={active ? `changesets/${active.id}` : "changesets"} tone={toReview ? "draft" : undefined} />
        <StatTile icon={CircleAlert} value={openIssues.toLocaleString()} label={openIssues === 1 ? "Open issue" : "Open issues"} path="issues"
          tone={openIssues ? "warning" : undefined} />
        <StatTile icon={ListChecks} value={examples ? `${passing} of ${examples.length}` : "—"} label="Verified examples passing" path="verify"
          hint={examples && ran.length < examples.length ? `${examples.length - ran.length} not run yet` : undefined}
          tone={examples?.length && passing === examples.length ? "success" : undefined} />
      </div>
      <div className="home-columns">
        <section className="stack" aria-labelledby="home-attention">
          <h2 id="home-attention">Needs your attention</h2>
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
          {decisions?.total > 0 && <Alert tone="draft" className="cluster between">
            <span>{decisions.total.toLocaleString()} modeling {decisions.total === 1 ? "decision is" : "decisions are"} open in Knowledge Studio.</span>
            <Link path="studio/inbox">Open decision inbox</Link>
          </Alert>}
          {mine.map((q: any, i: number) => <QuestionCard key={q.id} q={q} onDone={reloadQ} expanded={i < 3} />)}
          {quiet && !questions.loading && <Card as="div"><EmptyState icon={Check} title="You’re all caught up">No questions are waiting for your input.</EmptyState></Card>}
          <ShowMore list={questions} noun="questions" />
        </section>
        <div className="stack">
          <Card>
            <div className="section-heading"><h3>Change sets</h3>
              {changeSets.more && <Link className="small" path="changesets">All {changeSets.total.toLocaleString()}</Link>}</div>
            {changeSets.items.length === 0 && !changeSets.loading && <div className="muted small">No change sets yet. An edit starts one.</div>}
            {changeSets.items.map((c: any) => (
              <ListRow key={c.id}>
                <span className="row-title">
                  <Link path={`changesets/${c.id}`}>{c.title}</Link>
                  <small>{c.id} · {c.counts?.pending || 0} pending{c.counts?.conflict ? `, ${c.counts.conflict} conflict(s)` : ""}</small>
                </span>
                <Badge kind={c.status === "published" ? "ok" : "pending"}>{c.status === "published" ? `v${c.published_version}` : c.status}</Badge>
              </ListRow>
            ))}
          </Card>
          <Card>
            <div className="section-heading"><h3>Reported issues</h3>
              {corrections.more && <Link className="small" path="issues">All {corrections.total.toLocaleString()}</Link>}</div>
            {corrections.items.length === 0 && !corrections.loading && <div className="muted small">No issues reported.</div>}
            {corrections.items.map((c: any) => (
              <ListRow key={c.id}>
                <span className="row-title"><span>{c.question}</span><small><Link path="issues">{c.id}</Link></small></span>
                <Badge kind={c.status === "resolved" ? "ok" : "warn"}>{c.status}</Badge>
              </ListRow>
            ))}
          </Card>
          <Card>
            <div className="section-heading"><h3>Verified examples</h3>
              {examples?.length > 0 && <RunChecks path="/api/examples/run" body={{ domain }} label="Run tests" />}</div>
            {examples?.length === 0 && <div className="muted small">No verified examples in {domainLabel || "this domain"} yet. Save one from Verify.</div>}
            {(examples || []).map((e: any) => (
              <ListRow key={e.id}>
                <span className="row-title"><span>{e.question}</span>{!e.pending && <small>{e.row_count} rows</small>}</span>
                {e.pending ? <Badge kind="pending">not run</Badge> : <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge>}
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
        <div className="page-foot">
          <Button variant="text" size="small" onClick={reset}>{blank || clinvar ? "Reset local catalog" : "Reset demo"}</Button>
        </div>
      </div>
    </Page>
  );
}
