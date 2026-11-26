import { useState } from "react";
import { api } from "../api";
import { useApp, useLoad } from "../state";
import { Badge, Collapsible, ProposalCards, RichText, refLabel } from "../components";

const TRIAGE = ["model_defect", "agent_misuse", "ambiguity", "data_defect", "not_a_defect", "needs_review"];

export function IssuesPage() {
  const { go, setCsId, toast, refreshAll, user, openRef, model } = useApp();
  const [list, reload] = useLoad(() => api.get("/api/corrections"), []);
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
    <div className="page">
      <h2>Issues and corrections</h2>
      <div className="muted small">
        Reported wrong answers. The fix goes into the model through a change set, and every fix adds a verified example so the mistake cannot come back.
      </div>
      {(list || []).length === 0 && <div className="muted pad">No issues yet. Report one from a step on the Verify page.</div>}
      {(list || []).map((c: any) => (
        <section key={c.id} className="card">
          <div className="row between">
            <h3>{c.id}: {c.question}</h3>
            <span>
              <Badge kind={c.status === "resolved" ? "ok" : "warn"}>{c.status.replaceAll("_", " ")}</Badge> {c.triage && <Badge>{c.triage.replaceAll("_", " ")}</Badge>}
            </span>
          </div>
          <div className="small muted">
            Reported by {c.reported_by} · {c.category.replaceAll("_", " ")} · on{" "}
            {c.element ? <a title={c.element} onClick={() => openRef(c.element)}>{refLabel(model, c.element)}</a> : "the whole answer"}
          </div>
          <div><b>Saw:</b> {c.observed}</div>
          <div><b>Expected:</b> {c.expected}</div>
          <Collapsible title="Trace">
            <ol className="steps">
              {(c.trace?.steps || []).map((s: any, i: number) => (
                <li key={i} className={i === c.step_index ? "flagged" : ""}>{s.text}</li>
              ))}
            </ol>
            <div className="small">Result: {c.trace?.row_count} rows, model v{c.trace?.model_version ?? "draft"}</div>
          </Collapsible>
          {c.status !== "resolved" && (
            <div className="row gap">
              <button className="btn primary small" disabled={busy === c.id || user.role === "viewer"} onClick={() => draftFix(c.id)}>
                {busy === c.id ? "Triaging…" : "Draft fix with assistant"}
              </button>
              <select disabled={user.role === "viewer"} value={c.triage || ""} onChange={(e) => triage(c.id, e.target.value)}>
                <option value="">manual triage…</option>
                {TRIAGE.map((t) => <option key={t} value={t}>{t.replaceAll("_", " ")}</option>)}
              </select>
              {c.change_set_id && <button className="btn small" onClick={() => go(`changesets/${c.change_set_id}`)}>Open {c.change_set_id}</button>}
            </div>
          )}
          {c.status === "resolved" && c.change_set_id && (
            <div className="small">Fixed via <a onClick={() => go(`changesets/${c.change_set_id}`)}>{c.change_set_id}</a>; regression tests: {c.tests_added.join(", ")}</div>
          )}
          {fix[c.id] && (
            <div className="assistant-reply">
              <RichText text={fix[c.id].reply} />
              <ProposalCards proposals={fix[c.id].proposals} />
            </div>
          )}
        </section>
      ))}
    </div>
  );
}
