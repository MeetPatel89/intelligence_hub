import { useDialogs } from "../ui/Dialog";
import { api, qs } from "../api";
import { useApp, useLoad } from "../state";
import { AnswerForm, Badge, Collapsible, Issues, ROLE_LABEL, refLabel } from "../components";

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
  const { user, go, setCsId, toast, refreshAll, openRef, model, domain, status } = useApp();
  const clinvar = status.profile === "clinvar";
  const blank = status.profile === "blank";
  const [questions, reloadQ] = useLoad(() => api.get(`/api/questions${qs({ status: "open" })}`), []);
  const [changeSets] = useLoad(() => api.get("/api/changesets"), []);
  const [corrections, reloadC] = useLoad(() => api.get("/api/corrections"), []);
  const [validation] = useLoad(() => api.get("/api/validate"), []);
  const [examples] = useLoad(() => api.get(`/api/examples/run${qs({ domain })}`), [domain]);
  const [assistantMetrics] = useLoad(() => user.role === "viewer" ? Promise.resolve(null)
    : api.get(`/api/assistant/metrics${qs({ domain })}`), [domain, user.role]);
  // Design 7.4: the reporter is told when their report was fixed, and by which version.
  const fixed = (corrections || []).filter((c: any) => c.reported_by === user.name && c.status === "resolved" && !c.acknowledged);
  const ack = async (id: string) => {
    await api.post(`/api/corrections/${id}/ack`);
    reloadC();
  };

  const mine = (questions || []).filter((q: any) => q.ask_role === user.role || user.role === "reviewer");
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
    <div className="page">
      <div className="row between">
        <h2>My work — {user.name} ({ROLE_LABEL[user.role]})</h2>
        <button className="btn small" onClick={reset}>{blank || clinvar ? "Reset local catalog" : "Reset demo"}</button>
      </div>
      {blank && !Object.keys(model.elements.domain).length && (
        <div className="card">
          Create a domain using <b>Domain → + New domain…</b> in the header, then open <a onClick={() => go("studio/import")}>Knowledge Studio</a> to run your SQL and extract proposals.
          You can inspect tables in the <a onClick={() => go("technical")}>Technical catalog</a>.
        </div>
      )}
      {fixed.map((c: any) => (
        <div key={c.id} className="card ok-box row between">
          <span>
            <b>Your report {c.id} was fixed</b>{c.resolved_version ? ` in v${c.resolved_version}` : ""}: “{c.question}”.{" "}
            {c.change_set_id && <a onClick={() => go(`changesets/${c.change_set_id}`)}>See what changed ({c.change_set_id})</a>}
            {c.tests_added?.length > 0 && <span className="muted small"> · {c.tests_added.length} regression example(s) now guard it</span>}
          </span>
          <span className="row gap">
            <button className="btn small" onClick={() => go("verify")}>Ask again</button>
            <button className="btn small" onClick={() => ack(c.id)}>Dismiss</button>
          </span>
        </div>
      ))}
      <div className="cards">
        <section className="card">
          <h3>Questions for me ({mine.length})</h3>
          {mine.length === 0 && <div className="muted">Nothing waiting for your input.</div>}
          {mine.map((q: any) => (
            <div key={q.id} className="question">
              <div className="small muted">
                {q.asked_by} → {ROLE_LABEL[q.ask_role]} · about{" "}
                <a title={q.about} onClick={() => openRef(q.about)}>{refLabel(model, q.about)}</a> {q.blocking && <Badge kind="err">blocking</Badge>}
              </div>
              <div>{q.text}</div>
              <AnswerForm q={q} onDone={reloadQ} />
            </div>
          ))}
        </section>
        <section className="card">
          <h3>Change sets</h3>
          {(changeSets || []).slice(0, 8).map((c: any) => (
            <div key={c.id} className="row between list-row">
              <a onClick={() => go(`changesets/${c.id}`)}>
                {c.id}: {c.title}
              </a>
              <span>
                <Badge kind={c.status === "published" ? "ok" : "pending"}>{c.status === "published" ? `v${c.published_version}` : c.status}</Badge>{" "}
                <span className="muted small">{c.counts?.pending || 0} pending{c.counts?.conflict ? `, ${c.counts.conflict} conflict(s)` : ""}</span>
              </span>
            </div>
          ))}
        </section>
        <section className="card">
          <h3>Reported issues</h3>
          {(corrections || []).length === 0 && <div className="muted">No issues reported.</div>}
          {(corrections || []).map((c: any) => (
            <div key={c.id} className="list-row">
              <a onClick={() => go("issues")}>{c.id}</a> {c.question} <Badge kind={c.status === "resolved" ? "ok" : "warn"}>{c.status}</Badge>
            </div>
          ))}
        </section>
        <section className="card">
          <h3>Verified examples (published, {model.elements.domain[domain]?.label})</h3>
          {examples?.length === 0 && <div className="muted">No verified examples in this domain yet. Save one from Verify.</div>}
          {(examples || []).map((e: any) => (
            <div key={e.id} className="list-row">
              <Badge kind={e.passed ? "ok" : "err"}>{e.passed ? "pass" : "fail"}</Badge> {e.question} <span className="muted small">{e.row_count} rows</span>
            </div>
          ))}
        </section>
        <section className="card wide">
          <h3>Published model checks</h3>
          <Issues issues={validation || []} />
        </section>
        {user.role !== "viewer" && <DomainUsage domain={domain} />}
        {user.role !== "viewer" && assistantMetrics && <section className="card wide">
          <Collapsible title="Assistant review outcomes">
            <p className="small muted">{assistantMetrics.runs} assistant turns in this domain. Acceptance uses reviewed proposals only; pending proposals are counted separately.</p>
            {assistantMetrics.proposals.length > 0 ? <div className="grid-wrap tall"><table className="grid">
              <thead><tr><th>Mode / kind</th><th>Accepted</th><th>Rejected</th><th>Pending</th><th>Accepted with edits</th><th>Acceptance</th></tr></thead>
              <tbody>{assistantMetrics.proposals.map((group: any) => <tr key={`${group.mode}/${group.kind}`}>
                <td>{group.mode} / {group.kind.replaceAll("_", " ")}</td><td>{group.accepted}</td><td>{group.rejected}</td>
                <td>{group.pending + group.conflict}</td><td>{group.edited_before_accept}</td>
                <td>{group.acceptance_rate === null ? "—" : `${Math.round(group.acceptance_rate * 100)}%`}</td>
              </tr>)}</tbody>
            </table></div> : <div className="muted small">No assistant proposals yet.</div>}
            <p className="small">Questions: {assistantMetrics.questions.answered} answered · {assistantMetrics.questions.open} open · {assistantMetrics.questions.abandoned} closed without an answer.</p>
            {assistantMetrics.proposals.flatMap((group: any) => group.rejection_reasons).map((reason: string, i: number) =>
              <div key={i} className="small muted">Rejection: {reason}</div>)}
          </Collapsible>
        </section>}
        {!blank && <section className="card wide">
          <h3>Demo walkthrough</h3>
          <ol className="demo">
            {(clinvar ? CLINVAR_WALKTHROUGH : DEMO).map(([t, d]) => (
              <li key={t}>
                <b>{t}.</b> {d}
              </li>
            ))}
          </ol>
        </section>}
      </div>
    </div>
  );
}
