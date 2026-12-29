import { Badge, Button, Card, Disclosure, EmptyState, Link, Page, PageHeader } from "../ui";
import { RefLink } from "../components";
import { useState } from "react";
import { api } from "../api";
import { useApp, usePaged } from "../state";
import { ProposalCards, RichText, ShowMore, refLabel } from "../components";

const TRIAGE = ["model_defect", "agent_misuse", "ambiguity", "data_defect", "not_a_defect", "needs_review"];

export function IssuesPage() {
  const { setCsId, toast, refreshAll, user, model } = useApp();
  const issues = usePaged("/api/corrections");
  const { items: list, reload } = issues;
  const [fix, setFix] = useState<Record<string, any>>({});
  const [busy, setBusy] = useState<string | null>(null);

  const draftFix = async (id: string) => {
    setBusy(id);
    try {
      const res = await api.post(`/api/corrections/${id}/fix`, { cs_id: null });
      setFix({ ...fix, [id]: res });
      if (res.change_set_id) setCsId(res.change_set_id);
      reload();
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(null);
    }
  };
  const triage = async (id: string, t: string) => {
    await api.post(`/api/corrections/${id}/triage`, { triage: t, status: t === "not_a_defect" ? "wont_fix" : "triaged" });
    reload();
  };

  return (
    <Page>
      <PageHeader title="Issues and corrections" />
      <div className="muted small">
        Reported wrong answers. The fix goes into the model through a change set, and every fix adds a verified example so the mistake cannot come back.
      </div>
      {list.length === 0 && !issues.loading && <EmptyState>No issues yet. Report one from a step of an answer on the Ask page.</EmptyState>}
      {list.map((c: any) => (
        <Card key={c.id}>
          <div className="row between">
            <h3>{c.id}: {c.question}</h3>
            <span>
              <Badge kind={c.status === "resolved" ? "ok" : "warn"}>{c.status.replaceAll("_", " ")}</Badge> {c.triage && <Badge>{c.triage.replaceAll("_", " ")}</Badge>}
            </span>
          </div>
          <div className="small muted">
            Reported by {c.reported_by} · {c.category.replaceAll("_", " ")} · on{" "}
            {c.element ? <RefLink targetRef={c.element} title={c.element}>{refLabel(model, c.element)}</RefLink> : "the whole answer"}
          </div>
          <div><b>Saw:</b> {c.observed}</div>
          <div><b>Expected:</b> {c.expected}</div>
          <Disclosure title="Trace">
            <ol className="steps">
              {(c.trace?.steps || []).map((s: any, i: number) => (
                <li key={i} className={i === c.step_index ? "flagged" : ""}>{s.text}</li>
              ))}
            </ol>
            <div className="small">Result: {c.trace?.row_count} rows, model v{c.trace?.model_version ?? "draft"}</div>
          </Disclosure>
          {c.status !== "resolved" && (
            <div className="row gap">
              <Button variant="primary" size="small" disabled={busy === c.id || user.role === "viewer"} onClick={() => draftFix(c.id)}>
                {busy === c.id ? "Triaging…" : "Draft fix with assistant"}
              </Button>
              <select disabled={user.role === "viewer"} value={c.triage || ""} onChange={(e) => triage(c.id, e.target.value)}>
                <option value="">manual triage…</option>
                {TRIAGE.map((t) => <option key={t} value={t}>{t.replaceAll("_", " ")}</option>)}
              </select>
              {c.change_set_id && <Link size="small" variant="default" path={`changesets/${c.change_set_id}`}>Open {c.change_set_id}</Link>}
            </div>
          )}
          {c.status === "resolved" && c.change_set_id && (
            <div className="small">Fixed via <Link path={`changesets/${c.change_set_id}`}>{c.change_set_id}</Link>; regression tests: {c.tests_added.join(", ")}</div>
          )}
          {fix[c.id] && (
            <div className="assistant-reply">
              <RichText text={fix[c.id].reply} />
              <ProposalCards proposals={fix[c.id].proposals} />
            </div>
          )}
        </Card>
      ))}
      <ShowMore list={issues} noun="issues" />
    </Page>
  );
}
