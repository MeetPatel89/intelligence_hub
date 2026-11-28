import { useState, type ReactNode } from "react";
import { api } from "./api";
import { useApp, useLoad } from "./state";

export const ROLE_LABEL: Record<string, string> = {
  business_owner: "business owner",
  developer: "developer",
  reviewer: "reviewer",
  viewer: "viewer",
};

export const USE_LABEL: Record<string, string> = {
  qualify: "Qualify",
  exclude: "Exclude",
  enrich: "Enrich",
  expand: "Expand",
};

/** Consequence-first wording for relationship uses; the mechanism is shown next to it for developers. */
export const USE_PLAIN: Record<string, string> = {
  qualify: "keep {base} that have a matching {target}",
  exclude: "keep {base} that have no matching {target}",
  enrich: "add {target} details to each of the {base}",
  expand: "show one row per matching {target}",
};
export const USE_TECH: Record<string, string> = { qualify: "EXISTS", exclude: "NOT EXISTS", enrich: "LEFT JOIN, at most one", expand: "detail rows" };

/** Business label for an element reference such as dataset:licenses/fields/status → "Licenses › Status". */
export function refLabel(model: any, ref: string | null | undefined): string {
  if (!ref) return "";
  const [kind, rest = ""] = ref.split(":");
  const [id, section, subId] = rest.split("/");
  const el = model?.elements?.[kind]?.[id];
  if (!el) return ref;
  const base = el.label || el.question || el.text || id;
  if (kind === "dataset" && section && subId) {
    const sub = (el[section] || []).find((x: any) => x.id === subId);
    return `${base} › ${sub?.label || subId}`;
  }
  return base;
}

/** Minimal rendering for assistant text: **bold** and *emphasis*, nothing else. */
export function RichText({ text }: { text: string }) {
  const parts = (text || "").split(/(\*\*[^*]+\*\*|\*[^*\n]+\*)/g);
  return (
    <div className="pre">
      {parts.map((p, i) =>
        p.startsWith("**") && p.endsWith("**") && p.length > 4 ? <b key={i}>{p.slice(2, -2)}</b>
        : p.startsWith("*") && p.endsWith("*") && p.length > 2 ? <i key={i}>{p.slice(1, -1)}</i>
        : p,
      )}
    </div>
  );
}

export function Badge({ kind, children, title }: { kind?: string; children: ReactNode; title?: string }) {
  return (
    <span className={`badge ${kind || ""}`} title={title}>
      {children}
    </span>
  );
}

export function DomainNotice({ action }: { action: string }) {
  const { model, domain, user, createDomain } = useApp();
  if (!model || domain) return null;
  return <div className="card">
    <p>{user.role === "viewer" ? "Ask an editor to create a domain" : "Create a domain"} to {action}.</p>
    {user.role !== "viewer" && <button className="btn" onClick={createDomain}>Create domain</button>}
  </div>;
}

const ASPECT_ROLE: Record<string, string> = { meaning: "business_owner", contract: "reviewer", implementation: "developer" };

/**
 * Certification state of one element reference (a dataset, a field, a relationship, a value set…).
 * States from the design: Draft, Uncertified, Certified, Stale (a dependency changed after certification)
 * and Failing (a check or verified example that covers it fails). `compact` shows one summary badge.
 */
export function CertBadges({ refKey, allowCertify = true, compact = false }: { refKey: string; kind?: string; id?: string; allowCertify?: boolean; compact?: boolean }) {
  const { model, user, toast, refreshAll, failing } = useApp();
  const [kind, id] = [refKey.slice(0, refKey.indexOf(":")), refKey.slice(refKey.indexOf(":") + 1)];
  const cert = model?.certifications?.[refKey];
  const drafted = model?.drafted?.includes(refKey);
  // A dataset is failing when it or any of its fields/relationships is.
  const failures = [...new Set(Object.entries(failing).filter(([k]) => k === refKey || (!refKey.includes("/") && k.startsWith(refKey + "/"))).flatMap(([, v]) => v))];
  const failBadge = failures.length > 0 && (
    <Badge kind="err" title={failures.join("\n")}>✗ failing{failures.length > 1 ? ` (${failures.length})` : ""}</Badge>
  );
  if (!cert) return drafted || failBadge ? <span className="cert-badges">{drafted && <Badge kind="draft">Draft</Badge>}{failBadge}</span> : null;
  const certify = async (aspect: string) => {
    try {
      await api.post("/api/certify", { kind, element_id: id, aspect });
      toast(`${aspect} certified`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const can = (aspect: string) => allowCertify && (user.role === ASPECT_ROLE[aspect] || user.role === "reviewer");
  const entries: [string, any][] = Object.entries(cert.aspects);
  if (compact) {
    const missing = entries.filter(([, v]) => !v).map(([a]) => a);
    const stale = entries.filter(([, v]) => v?.stale?.length);
    const mine = entries.find(([a, v]) => (!v || v.stale?.length) && can(a));
    return (
      <span className="cert-badges">
        {drafted && <Badge kind="draft" title="Changed in the active change set">Draft</Badge>}
        {failBadge}
        {stale.length > 0 ? (
          <Badge kind="warn" title={stale.map(([a, v]) => `${a}: changed since certification — ${v.stale.join(", ")}`).join("\n")}>⟳ stale</Badge>
        ) : missing.length === 0 ? (
          <Badge kind="ok" title={entries.map(([a, v]) => `${a}: ${v.by}`).join("\n")}>✓ certified</Badge>
        ) : (
          <Badge kind="warn" title={`Not certified: ${missing.join(", ")}`}>! {missing.length === entries.length ? "uncertified" : `${entries.length - missing.length}/${entries.length}`}</Badge>
        )}
        {mine && <button className="link tiny" title={`Certify ${mine[0]} as ${ROLE_LABEL[user.role]}`} onClick={() => certify(mine[0])}>{mine[1] ? "re-certify" : "certify"} {mine[0]}</button>}
      </span>
    );
  }
  return (
    <span className="cert-badges">
      {drafted && <Badge kind="draft" title="Changed in the active change set">Draft</Badge>}
      {failBadge}
      {entries.map(([aspect, v]) => {
        const stale: string[] = v?.stale || [];
        const title = !v ? `Not certified (${ROLE_LABEL[ASPECT_ROLE[aspect]]})`
          : stale.length ? `Certified by ${v.by}, but something it relies on changed since: ${stale.join(", ")}. Re-certify to confirm it still holds.`
          : `Certified by ${v.by} at ${v.at}`;
        return (
          <Badge key={aspect} kind={v && !stale.length ? "ok" : "warn"} title={title}>
            {!v ? "!" : stale.length ? "⟳" : "✓"} {aspect}{stale.length > 0 && " stale"}
            {(!v || stale.length > 0) && can(aspect) && (
              <button className="link tiny" onClick={() => certify(aspect)}>
                {v ? "re-certify" : "certify"}
              </button>
            )}
          </Badge>
        );
      })}
      {cert.parts?.total > 0 && (
        <span className="muted tiny" title="Fields and relationships are certified one by one">
          {cert.parts.certified}/{cert.parts.total} parts certified{cert.parts.stale ? `, ${cert.parts.stale} stale` : ""}
        </span>
      )}
    </span>
  );
}

const show = (v: any) => (v === null || v === undefined ? "(none)" : typeof v === "string" ? v : JSON.stringify(v));
const pathText = (path: any[]) => path.map((s) => (typeof s === "string" ? s.replaceAll("_", " ") : s.id)).join(" › ") || "whole element";

/** Base / proposed / current side by side, with the two ways to resolve (design 4.5 conflict rules). */
export function ConflictView({ pid, items, onChange, resolvable = true }: { pid: string; items: { path: any[]; base: any; theirs: any; current: any; base_version?: number }[]; onChange?: () => void; resolvable?: boolean }) {
  const { toast, refreshAll } = useApp();
  const resolve = async (choice: string) => {
    try {
      await api.post(`/api/proposals/${pid}/resolve`, { choice });
      toast(choice === "theirs" ? "Using the proposed value — it is now a normal pending proposal" : "Kept the current value");
      onChange?.();
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  return (
    <div className="conflict-view">
      {items.map((c, i) => (
        <div key={i}>
          <div className="small"><b>{pathText(c.path)}</b> was changed by someone else after this change was written.</div>
          <div className="three">
            <div><h5>Base{c.base_version ? ` (v${c.base_version})` : ""}</h5><div className="pre">{show(c.base)}</div></div>
            <div className="theirs"><h5>Proposed</h5><div className="pre">{show(c.theirs)}</div></div>
            <div className="current"><h5>Current</h5><div className="pre">{show(c.current)}</div></div>
          </div>
        </div>
      ))}
      <div className="row gap">
        <button className="btn small primary" disabled={!resolvable} title={resolvable ? "" : "The element this applies to no longer exists"} onClick={() => resolve("theirs")}>Use proposed</button>
        <button className="btn small" onClick={() => resolve("current")}>Keep current</button>
      </div>
    </div>
  );
}

/** Answer a routed question. Where the answer has an obvious home in the model it becomes a proposal. */
export function AnswerForm({ q, onDone }: { q: any; onDone?: () => void }) {
  const { toast, refreshAll, setCsId, csId, user } = useApp();
  const section = (q.about.split(":")[1] || "").split("/")[1];
  const targets: [string, string][] = !q.about.includes(":") || user.role === "viewer" ? []
    : section ? [["description", "the description"]]
    : q.about.startsWith("dataset:") ? [["row_meaning", "the row meaning"], ["description", "the description"]]
    : [];
  const becomes = q.action?.type === "value_set" ? "a value set (write: CODE = business name, CODE = business name)"
    : q.action?.path ? `the ${q.action.path.replaceAll("_", " ")}` : null;
  const close = async () => {
    const reason = window.prompt("Why is this question no longer needed?");
    if (!reason?.trim()) return;
    try {
      await api.post(`/api/questions/${q.id}/close`, { reason });
      toast("Question closed; the reason is in the decision log");
      onDone?.();
      refreshAll();
    } catch (error: any) { toast(error.message, "err"); }
  };
  const submit = async (e: any) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api.post(`/api/questions/${q.id}/answer`, { answer: fd.get("a"), apply_as: fd.get("as") || null });
      if (res.proposals?.length) {
        if (res.change_set_id !== csId) setCsId(res.change_set_id);
        toast(`Answer recorded and proposed in ${res.change_set_id}: ${res.proposals.map((p: any) => p.summary).join("; ")}`);
      } else toast("Answered — recorded in the element's decision log");
      onDone?.();
      refreshAll();
    } catch (err: any) {
      toast(err.message, "err");
    }
  };
  return (
    <form className="answer" onSubmit={submit}>
      <div className="row gap">
        <input name="a" className="grow" list={`o-${q.id}`} placeholder="Answer…" required />
        <datalist id={`o-${q.id}`}>
          {q.options.map((o: string) => <option key={o} value={o} />)}
        </datalist>
        <button className="btn small">Answer</button>
        {!q.blocking && user.role !== "viewer" && <button type="button" className="btn small" onClick={close}>Close without answer…</button>}
      </div>
      {becomes ? (
        <span className="muted tiny">Your answer is proposed as {becomes} in the change set, for review.</span>
      ) : targets.length > 0 && (
        <label className="check tiny muted">
          Also propose my answer as
          <select name="as" defaultValue="">
            <option value="">nothing (decision log only)</option>
            {targets.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        </label>
      )}
    </form>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className={`modal ${wide ? "wide" : ""}`} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="link" onClick={onClose}>
            ✕
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Grid({ columns, rows, max = 200 }: { columns: { key: string; label: string }[] | string[]; rows: any[][]; max?: number }) {
  const cols = columns.map((c: any) => (typeof c === "string" ? { key: c, label: c } : c));
  return (
    <div className="grid-wrap">
      <table className="grid">
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c.key}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, max).map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={v === null ? "null" : ""}>
                  {v === null ? "∅" : String(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Assistant replies retain their original text; their proposal controls follow the live review state. */
export function ProposalCards({ proposals, compact }: { proposals: any[]; compact?: boolean }) {
  const { csId } = useApp();
  const ids = [...new Set<string>(proposals.filter(Boolean).map((p) => p.change_set_id))].sort();
  const [reviews] = useLoad(async () => Object.fromEntries(await Promise.all(ids.map(async (id) =>
    [id, await api.get(`/api/changesets/${id}?full=false`)]))), [ids.join(","), csId]);
  return <>{proposals.filter(Boolean).map((original) => {
    const review = reviews?.[original.change_set_id];
    const p = review?.proposals.find((current: any) => current.id === original.id) || original;
    return <ProposalCard key={p.id} p={p} compact={compact} readOnly={!review || review.change_set.status !== "open"} />;
  })}</>;
}

export function ProposalCard({ p, onChange, compact, readOnly = false }: { p: any; onChange?: () => void; compact?: boolean; readOnly?: boolean }) {
  const { toast, refreshAll, domain, model, setCsId, csId, user } = useApp();
  const [busy, setBusy] = useState(false);
  const canAccept = !p.needs_confirmation_by || [p.needs_confirmation_by, "reviewer"].includes(user.role);
  const decide = async (decision: string) => {
    let reason = "";
    if (decision === "reject") {
      const answer = window.prompt("Why reject? (stored in the element's decision log so it is not proposed again)");
      if (answer === null) return;
      reason = answer;
    }
    setBusy(true);
    try {
      await api.post(`/api/proposals/${p.id}/decide`, { decision, reason });
      onChange?.();
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  // Design 7.5: a rejected proposal that would have changed an answer becomes a test with one click.
  const guard = async () => {
    const examples: string[] = model?.elements?.domain?.[domain]?.example_questions || [];
    const question = window.prompt("Which question would this rejected change have answered differently? It becomes a verified example that fails if the change ever comes back.", examples[0] || "");
    if (!question) return;
    try {
      const r = await api.post(`/api/proposals/${p.id}/counterexample`, { question, domain });
      if (!r.differs) return toast(r.message, "err");
      if (r.change_set_id !== csId) setCsId(r.change_set_id);
      toast(`Counterexample proposed in ${r.change_set_id}: ${r.now} row(s) now, ${r.error || r.with_rejected_change + " row(s)"} with the rejected change`);
      onChange?.();
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const kind = p.status === "accepted" ? "ok" : p.status === "rejected" || p.status === "conflict" ? "err" : "pending";
  return (
    <div className={`proposal ${p.status}`}>
      <div className="proposal-head">
        <Badge kind={kind}>{p.status}</Badge>
        <span className="muted small">
          {p.channel} · {p.author}
        </span>
        {p.needs_confirmation_by && <Badge kind="warn">needs {ROLE_LABEL[p.needs_confirmation_by]}</Badge>}
      </div>
      <ul className="changes">
        {p.descriptions.map((d: string, i: number) => (
          <li key={i}>{d}</li>
        ))}
      </ul>
      {p.status === "conflict" && <ConflictView pid={p.id} items={[p.conflict]} onChange={onChange} resolvable={!readOnly && user.role !== "viewer" && p.conflict.resolvable !== false} />}
      {p.evidence?.length > 0 && (
        <div className={`evidence ${compact ? "small" : ""}`}>
          <b>Evidence</b>
          <ul>
            {p.evidence.map((e: any, i: number) => (
              <li key={i}>{typeof e === "string" ? e : JSON.stringify(e)}</li>
            ))}
          </ul>
        </div>
      )}
      {p.reason && <div className="muted small">Reason: {p.reason}</div>}
      {p.status !== "conflict" && !readOnly && user.role !== "viewer" && (
        <div className="row gap">
          {p.status === "pending" ? (
            <>
              <button className="btn small primary" disabled={busy || !canAccept}
                title={!canAccept ? `Needs confirmation by a ${ROLE_LABEL[p.needs_confirmation_by]} or reviewer` : ""} onClick={() => decide("accept")}>
                Accept
              </button>
              <button className="btn small" disabled={busy} onClick={() => decide("reject")}>
                Reject…
              </button>
            </>
          ) : (
            <button className="btn small" disabled={busy} onClick={() => decide("reopen")}>
              Reopen
            </button>
          )}
          {p.status === "rejected" && p.kind !== "verified_example" && (
            <button className="btn small" onClick={guard} title="Add a verified example that would fail if this rejected change were made later">
              Add a test that guards this
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export function Tabs({ tabs, active, onChange }: { tabs: string[]; active: string; onChange: (t: string) => void }) {
  return (
    <div className="tabs">
      {tabs.map((t) => (
        <button key={t} className={`tab ${t === active ? "active" : ""}`} onClick={() => onChange(t)}>
          {t}
        </button>
      ))}
    </div>
  );
}

export function Issues({ issues }: { issues: any[] }) {
  const { model, openRef } = useApp();
  if (!issues?.length) return <div className="muted">No issues.</div>;
  return (
    <ul className="issues">
      {issues.map((i, n) => (
        <li key={n} className={i.level}>
          <Badge kind={i.level === "error" ? "err" : "warn"}>{i.level}</Badge>{" "}
          <a title={`${i.element} — open where this is fixed`} onClick={() => openRef(i.element, i.check === "values" ? "Values" : undefined)}>
            {refLabel(model, i.element)}
          </a>{" "}
          — {i.message}
        </li>
      ))}
    </ul>
  );
}

export function Collapsible({ title, children, open = false }: { title: ReactNode; children: ReactNode; open?: boolean }) {
  const [isOpen, setOpen] = useState(open);
  return (
    <div className="collapsible">
      <button className="link" aria-expanded={isOpen} onClick={() => setOpen(!isOpen)}>
        {isOpen ? "▾" : "▸"} {title}
      </button>
      {isOpen && <div className="collapsible-body">{children}</div>}
    </div>
  );
}

export function SqlView({ sql, spans, activeSpans, onMarkClick }: { sql: string; spans?: number[][]; activeSpans?: number[][]; onMarkClick?: (span: number[]) => void }) {
  const marks = (activeSpans?.length ? activeSpans : spans || []).slice().sort((a, b) => a[0] - b[0]);
  const parts: ReactNode[] = [];
  let pos = 0;
  marks.forEach(([s, e], i) => {
    if (s < pos) return;
    parts.push(sql.slice(pos, s));
    parts.push(
      <mark key={i} className={activeSpans?.length ? "active" : ""} onClick={() => onMarkClick?.([s, e])} title={onMarkClick ? "Show what was derived from this" : undefined}>
        {sql.slice(s, e)}
      </mark>,
    );
    pos = e;
  });
  parts.push(sql.slice(pos));
  return <pre className="sql">{parts}</pre>;
}

export function datasetLabel(model: any, id: string) {
  return model?.elements?.dataset?.[id]?.label || id;
}
