import { Check, CircleAlert, RefreshCw, X } from "./ui/icons";
import { useDialogs } from "./ui/Dialog";
import { useEffect, useLayoutEffect, useRef, useState, type ComponentPropsWithoutRef, type ReactNode } from "react";
import { Badge, Button, Card, CopyButton, DataTable, Disclosure, Field, Link, isPlainClick } from "./ui";
import { api, qs } from "./api";
import { withAi } from "./model";
import { useApp, useLoad, type Paged } from "./state";
import { MarkReviewed, UnreviewedBadge } from "./trust";

/** The rest of a list the server pages: how many of the total are shown, and a button for the next page. */
export function ShowMore({ list, noun }: { list: Paged; noun: string }) {
  if (!list.more) return null;
  return (
    <div className="row gap small">
      <span className="muted" role="status">Showing {list.items.length.toLocaleString()} of {list.total.toLocaleString()} {noun}</span>
      <Button size="small" disabled={list.loading} onClick={list.loadMore}>{list.loading ? "Loading…" : "Show more"}</Button>
    </div>
  );
}

export const ROLE_LABEL: Record<string, string> = {
  business_owner: "business owner",
  developer: "developer",
  reviewer: "reviewer",
  viewer: "viewer",
};

/** How an answer step used a relationship, in plain words; the mechanism is shown next to it for developers. */
export const USE_LABEL: Record<string, string> = {
  qualify: "has a match",
  exclude: "has no match",
  enrich: "adds details",
  expand: "one row per match",
};
export const USE_TECH: Record<string, string> = { qualify: "EXISTS", exclude: "NOT EXISTS", enrich: "LEFT JOIN, at most one", expand: "detail rows" };

/** Business label for an element reference such as dataset:licenses/fields/status → "Licenses › Status". */
export function refLabel(model: any, ref: string | null | undefined): string {
  if (!ref) return "";
  const [kind, rest = ""] = ref.split(":");
  const [id, section, subId] = rest.split("/");
  const el = model?.elements?.[kind]?.[id];
  // Not in the model this page holds (it may live in another change set): its name in words, not its reference.
  if (!el) return id ? `${kind.replaceAll("_", " ")} “${[id, subId].filter(Boolean).join(" › ").replaceAll("_", " ")}”` : ref;
  const base = el.label || el.question || el.text || id;
  if (section && subId) {
    const sub = (el[section] || []).find((x: any) => String(x.name ?? x.value ?? x.id) === subId);
    return `${base} › ${sub?.label || subId}`;
  }
  return base;
}

export function RefLink({ targetRef, tab, onClick, ...props }: ComponentPropsWithoutRef<"a"> & { targetRef: string; tab?: string }) {
  const { refPath, selectRef } = useApp();
  return <Link {...props} path={refPath(targetRef, tab)} onClick={event => {
    if (!isPlainClick(event)) return;
    selectRef(targetRef);
    onClick?.(event);
  }} />;
}

import { RichText } from "./chat/RichText";
export { RichText };

export function DomainNotice({ action }: { action: string }) {
  const { model, domain, user, createDomain } = useApp();
  if (!model || domain) return null;
  return <Card>
    <p>{user.role === "viewer" ? "Ask an editor to create a domain" : "Create a domain"} to {action}.</p>
    {user.role !== "viewer" && <Button onClick={createDomain}>Create domain</Button>}
  </Card>;
}

const ASPECT_ROLE: Record<string, string> = { meaning: "business_owner", contract: "reviewer", implementation: "developer" };

/**
 * Certification state of one element reference (a dataset, a field, a relationship, a value set…).
 * States from the design: Draft, Uncertified, Certified, Stale (a dependency changed after certification)
 * and Failing (a check or verified example that covers it fails), and below them Unreviewed: published by a data
 * dictionary import or written by a model, and not accepted by a person since. `compact` shows one summary badge.
 */
export function CertBadges({ refKey, allowCertify = true, compact = false, markReviewed = true }: {
  refKey: string; kind?: string; id?: string; allowCertify?: boolean; compact?: boolean;
  /** Offer "Mark reviewed" beside an unreviewed definition. Off where the page offers it for more at once. */
  markReviewed?: boolean;
}) {
  const { model, user, toast, refreshAll, failing, nested } = useApp();
  const [kind, id] = [refKey.slice(0, refKey.indexOf(":")), refKey.slice(refKey.indexOf(":") + 1)];
  // The index has each element's state; what is nested in one (a field) comes with the whole element.
  const cert = model?.certifications?.[refKey] ?? nested.certifications[refKey];
  const drafted = model?.drafted?.includes(refKey) || nested.drafted.includes(refKey);
  // A dataset is failing when it or any of its fields/relationships is.
  const failures = [...new Set(Object.entries(failing).filter(([k]) => k === refKey || (!refKey.includes("/") && k.startsWith(refKey + "/"))).flatMap(([, v]) => v))];
  const failBadge = failures.length > 0 && (
    <Badge kind="err" title={failures.join("\n")}><X aria-hidden="true" />failing{failures.length > 1 ? ` (${failures.length})` : ""}</Badge>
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
  // Nobody has reviewed it, or (a dataset) some of its fields.
  const mark = cert.state === "unreviewed" ? cert.unreviewed : null;
  const unreviewedParts: number = mark ? 0 : cert.parts?.unreviewed || 0;
  if (compact) {
    const missing = entries.filter(([, v]) => !v).map(([a]) => a);
    const stale = entries.filter(([, v]) => v?.stale?.length);
    const mine = entries.find(([a, v]) => (!v || v.stale?.length) && can(a));
    return (
      <span className="cert-badges">
        {drafted && <Badge kind="draft" title="Changed in the active change set">Draft</Badge>}
        {failBadge}
        {mark || unreviewedParts ? <UnreviewedBadge mark={mark} parts={unreviewedParts} compact /> : stale.length > 0 ? (
          <Badge kind="warn" title={stale.map(([a, v]) => `${a}: changed since certification — ${v.stale.join(", ")}`).join("\n")}><RefreshCw aria-hidden="true" />stale</Badge>
        ) : missing.length === 0 ? (
          <Badge kind="ok" title={entries.map(([a, v]) => `${a}: ${v.by}`).join("\n")}><Check aria-hidden="true" />certified</Badge>
        ) : (
          <Badge kind="warn" title={`Not certified: ${missing.join(", ")}`}>! {missing.length === entries.length ? "uncertified" : `${entries.length - missing.length}/${entries.length}`}</Badge>
        )}
        {mine && <Button variant="text" size="small" title={`Certify ${mine[0]} as ${ROLE_LABEL[user.role]}`} onClick={() => certify(mine[0])}>{mine[1] ? "re-certify" : "certify"} {mine[0]}</Button>}
      </span>
    );
  }
  return (
    <span className="cert-badges">
      {drafted && <Badge kind="draft" title="Changed in the active change set">Draft</Badge>}
      {failBadge}
      {mark && <UnreviewedBadge mark={mark} />}
      {mark && allowCertify && markReviewed && <MarkReviewed refs={[refKey]} variant="text" />}
      {entries.map(([aspect, v]) => {
        const stale: string[] = v?.stale || [];
        const title = !v ? `Not certified (${ROLE_LABEL[ASPECT_ROLE[aspect]]})`
          : stale.length ? `Certified by ${v.by}, but something it relies on changed since: ${stale.join(", ")}. Re-certify to confirm it still holds.`
          : `Certified by ${v.by} at ${v.at}`;
        return (
          <Badge key={aspect} kind={v && !stale.length ? "ok" : "warn"} title={title}>
            {!v ? <CircleAlert aria-hidden="true" /> : stale.length ? <RefreshCw aria-hidden="true" /> : <Check aria-hidden="true" />}{aspect}{stale.length > 0 && " stale"}
            {(!v || stale.length > 0) && can(aspect) && (
              <Button variant="text" size="small" onClick={() => certify(aspect)}>
                {v ? "re-certify" : "certify"}
              </Button>
            )}
          </Badge>
        );
      })}
      {cert.parts?.total > 0 && (
        <span className="muted tiny" title="Fields and relationships are certified one by one">
          {cert.parts.certified}/{cert.parts.total} parts certified{cert.parts.stale ? `, ${cert.parts.stale} stale` : ""}
          {cert.parts.unreviewed ? `, ${cert.parts.unreviewed} unreviewed` : ""}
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
        <Button variant="primary" size="small" disabled={!resolvable} title={resolvable ? "" : "The element this applies to no longer exists"} onClick={() => resolve("theirs")}>Use proposed</Button>
        <Button size="small" onClick={() => resolve("current")}>Keep current</Button>
      </div>
    </div>
  );
}

/** Answer a routed question. Where the answer has an obvious home in the model it becomes a proposal. */
export function AnswerForm({ q, onDone }: { q: any; onDone?: () => void }) {
  const { toast, refreshAll, setCsId, csId, user } = useApp();
  const { prompt } = useDialogs();
  const [answer, setAnswer] = useState("");
  const section = (q.about.split(":")[1] || "").split("/")[1];
  const targets: [string, string][] = !q.about.includes(":") || user.role === "viewer" ? []
    : section ? [["description", "the description"]]
    : q.about.startsWith("dataset:") ? [["row_meaning", "the row meaning"], ["description", "the description"]]
    : [];
  const mapping = ["value_set", "value_mapping"].includes(q.action?.type);
  const becomes = mapping ? "a value mapping (write: CODE = business name, CODE = business name)"
    : q.action?.path ? `the ${q.action.path.replaceAll("_", " ")}` : null;
  // An option is text or {label, effect}. For a value mapping the options are the stored codes, not answers.
  const offered: { label: string; effect?: string }[] = (q.options || []).map((o: any) => typeof o === "string" ? { label: o } : o);
  const choices = mapping ? [] : offered;
  const close = async () => {
    const reason = await prompt({ title: "Close question", label: "Why is this question no longer needed?", multiline: true, action: "Close question" });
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
      const res = await api.post(`/api/questions/${q.id}/answer`, { answer, apply_as: fd.get("as") || null });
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
    <form className="question-form" onSubmit={submit}>
      <h4>Your answer</h4>
      {choices.length > 0 && <div className="question-options" role="group" aria-label="Suggested answers">
        {choices.map(o => <button type="button" key={o.label} className="question-option" aria-pressed={answer === o.label}
          onClick={() => setAnswer(o.label)}><strong>{o.label}</strong>{o.effect && <span>{o.effect}</span>}</button>)}
      </div>}
      {mapping && offered.length > 0 && <div className="muted small">Stored values: {offered.map(o => o.label).join(", ")}</div>}
      <textarea name="a" rows={choices.length ? 1 : 2} aria-label="Your answer" required value={answer} onChange={e => setAnswer(e.target.value)}
        placeholder={choices.length ? "Choose an answer above or write your own…" : "Answer…"} />
      <div className="question-actions">
        {becomes ? (
          <span className="muted tiny grow">Your answer is proposed as {becomes} in the change set, for review.</span>
        ) : targets.length > 0 ? (
          <label className="check tiny muted grow">
            Also propose my answer as
            <select name="as" defaultValue="">
              <option value="">nothing (decision log only)</option>
              {targets.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
        ) : <span className="grow" />}
        {!q.blocking && user.role !== "viewer" && <Button size="small" type="button" onClick={close}>Close without answer…</Button>}
        <Button type="submit" variant="primary" size="small">Answer</Button>
      </div>
    </form>
  );
}

/** The proposals that wait on a question's answer: the first of them by ID, never a whole change set. */
function LinkedProposals({ q }: { q: any }) {
  const [linked, reload] = useLoad(() => api.get(`/api/questions/${q.id}/proposals`), [q.id]);
  if (!linked) return <div className="muted small" role="status">Loading…</div>;
  return <>
    {linked.items.map((p: any) => <ProposalCard key={p.id} p={p} compact quiet readOnly={!p.open} onChange={reload} />)}
    {linked.total > linked.items.length && q.change_set_id && <Link className="small" path={`changesets/${q.change_set_id}`}>
      All {linked.total} proposed changes in {q.change_set_id}</Link>}
  </>;
}

/** A question routed to a role, written for whoever answers it: the question, why it is asked, what was found,
 *  the changes that wait on it and the answers to choose from. Physical names stay behind "Technical detail". */
export function QuestionCard({ q, onDone, compact, expanded = true }: {
  q: any; onDone?: () => void; compact?: boolean;
  /** Whether the proposals that wait on the answer are read and shown at once. A long list opens only its first cards. */
  expanded?: boolean;
}) {
  const { model, user, csId } = useApp();
  const assistant = /^assistant \(for (.+)\)$/.exec(q.asked_by);
  const asker = assistant ? `Modeling assistant, for ${assistant[1]}` : q.asked_by;
  const waiting = q.proposal_total || 0;
  const elsewhere = q.change_set_id && q.change_set_id !== csId;
  const open = q.status === "open";
  const mine = user.role === q.ask_role || user.role === "reviewer";
  return (
    <article className={`question-card ${q.blocking && open ? "blocking" : ""} ${compact ? "compact" : ""}`}>
      <header>
        <div className="question-meta">
          <span className="question-by">
            <span>{asker} asked the {ROLE_LABEL[q.ask_role]}</span>
            {q.created_at && <span>{new Date(q.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })}</span>}
            <span>About <RefLink targetRef={q.about} title={q.about}>{refLabel(model, q.about)}</RefLink></span>
            {elsewhere && <span>In <Link path={`changesets/${q.change_set_id}`}>{q.change_set_id}</Link></span>}
          </span>
          {open ? q.blocking && <Badge kind="warn" title="This question cannot be closed without an answer">Answer required</Badge>
            : <Badge kind={q.status === "answered" ? "ok" : "neutral"}>{q.status}</Badge>}
        </div>
        <h3 className="question-title">{q.text}</h3>
      </header>
      {q.background && <section><h4>Background</h4><RichText text={q.background} /></section>}
      {q.evidence?.length > 0 && <section><h4>What was found</h4>
        <ul className="question-found">{q.evidence.map((e: string, i: number) => <li key={i}>{e}</li>)}</ul></section>}
      {waiting > 0 && (expanded
        ? <section><h4>Proposed changes that wait on this answer</h4><LinkedProposals q={q} /></section>
        : <Disclosure title={<span className="small">{waiting} proposed {waiting === 1 ? "change waits" : "changes wait"} on this answer</span>}>
          <LinkedProposals q={q} /></Disclosure>)}
      {q.technical && <Disclosure title={<span className="small">Technical detail</span>}><pre className="code-block">{q.technical}</pre></Disclosure>}
      {open ? mine && <AnswerForm q={q} onDone={onDone} />
        : <div className="question-answer"><span className="muted small">{q.status === "answered" ? "Answered" : "Closed"} by {q.answered_by}</span><div>{q.answer}</div></div>}
    </article>
  );
}

export function ResultTable({ columns, rows, max = 200, label }: { columns: { key: string; label: string }[] | string[]; rows: any[][]; max?: number; label?: string }) {
  const cols = columns.map((c: any) => (typeof c === "string" ? { key: c, label: c } : c));
  return (
    <DataTable dense aria-label={label}>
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
      </DataTable>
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
    if (!p.descriptions) return null;  // named by id only, and its change set has not loaded yet
    return <ProposalCard key={p.id} p={p} compact={compact} readOnly={!review || review.change_set.status !== "open"} />;
  })}</>;
}

export type ProposalOrigin = { run: string; step?: number; call?: number };
/** Where a proposal came from, for the channels whose name is not already what a person would say. */
const CHANNELS: Record<string, string> = { dictionary: "Data dictionary import", technical: "Added from the Technical catalog", describe: "Written by AI" };

export function proposalPath(cs: string, id: string, source?: ProposalOrigin) {
  return `changesets/${encodeURIComponent(cs)}${qs({ proposal: id, ...source })}`;
}

/** Whether this role may accept the proposal, which can ask for another role's confirmation. */
export const mayAccept = (p: any, role: string) => !p.needs_confirmation_by || [p.needs_confirmation_by, "reviewer"].includes(role);

export function ProposalCard({ p, onChange, compact, readOnly = false, quiet = false, selected, children }: {
  p: any; onChange?: () => void; compact?: boolean; readOnly?: boolean; selected?: boolean;
  children?: ReactNode;
  /** Beside a question: evidence stays folded, and a role that cannot accept sees who decides instead of buttons. */
  quiet?: boolean;
}) {
  const { toast, refreshAll, domain, model, setCsId, csId, user } = useApp();
  const [busy, setBusy] = useState(false);
  const { prompt } = useDialogs();
  const card = useRef<HTMLDivElement>(null);
  // Only the target in Business view should move focus. The same proposal can be in the assistant beside it.
  useLayoutEffect(() => {
    if (!selected) return;
    card.current?.focus({ preventScroll: true });
    card.current?.scrollIntoView({ block: "start" });
  }, [selected, p.id]);
  const canAccept = mayAccept(p, user.role);
  const decide = async (decision: string) => {
    let reason = "";
    if (decision === "reject") {
      const answer = await prompt({ title: "Reject proposal", label: "Reason", multiline: true, action: "Reject",
        message: "The reason is stored in the element's decision log so the change is not proposed again." });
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
    const examples: string[] = model?.elements?.domain?.[domain]?.ai_context?.examples || [];
    const question = await prompt({ title: "Add counterexample", label: "Which question would this rejected change have answered differently?",
      message: "It becomes a verified example that fails if the change ever comes back.", initial: examples[0], action: "Add counterexample" });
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
  const kind = p.status;
  return (
    <div className={`proposal ${p.status}`} role="group" aria-label={`Proposal ${p.id}`}
      ref={card} aria-current={selected || undefined} tabIndex={selected ? -1 : undefined}>
      {children}
      <div className="proposal-head">
        {selected && <span className="proposal-selected small"><Check aria-hidden="true" />Selected</span>}
        <Badge kind={kind}>{p.status}</Badge>
        <span className="muted small">
          {/^assistant \(for (.+)\)$/.test(p.author) ? p.author.replace(/^assistant \(for (.+)\)$/, "Modeling assistant, for $1") : `${CHANNELS[p.channel] || p.channel} · ${p.author}`}
        </span>
        {p.needs_confirmation_by && <Badge kind="warn">needs {ROLE_LABEL[p.needs_confirmation_by]}</Badge>}
        <span className="proposal-id">
          <Link className="small mono" path={proposalPath(p.change_set_id, p.id)} title="Open proposal in change set">{p.id}</Link>
          <CopyButton text={p.id} label={`Copy proposal ID ${p.id}`} />
        </span>
      </div>
      <ul className="changes">
        {p.descriptions.map((d: string, i: number) => (
          <li key={i}>{d}</li>
        ))}
      </ul>
      {p.status === "conflict" && <ConflictView pid={p.id} items={[p.conflict]} onChange={onChange} resolvable={!readOnly && user.role !== "viewer" && p.conflict.resolvable !== false} />}
      {p.evidence?.length > 0 && quiet && <Disclosure title={<span className="small">Evidence ({p.evidence.length})</span>}>
        <ul className="evidence small">{p.evidence.map((e: any, i: number) => <li key={i}>{typeof e === "string" ? e : JSON.stringify(e)}</li>)}</ul>
      </Disclosure>}
      {p.evidence?.length > 0 && !quiet && (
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
      {quiet && !readOnly && p.status === "pending" && !canAccept && user.role !== "viewer" &&
        <div className="muted small">A {ROLE_LABEL[p.needs_confirmation_by]} decides this change. Your answer is what they wait for.</div>}
      {p.status !== "conflict" && !readOnly && user.role !== "viewer" && !(quiet && p.status === "pending" && !canAccept) && (
        <div className="row gap">
          {p.status === "pending" ? (
            <>
              <Button variant="primary" size="small" disabled={busy || !canAccept}
                title={!canAccept ? `Needs confirmation by a ${ROLE_LABEL[p.needs_confirmation_by]} or reviewer` : ""} onClick={() => decide("accept")}>
                Accept
              </Button>
              <Button size="small" disabled={busy} onClick={() => decide("reject")}>
                Reject…
              </Button>
            </>
          ) : (
            <Button size="small" disabled={busy} onClick={() => decide("reopen")}>
              Reopen
            </Button>
          )}
          {p.status === "rejected" && p.kind !== "test" && (
            <Button size="small" onClick={guard} title="Add a verified example that would fail if this rejected change were made later">
              Add a test that guards this
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** How many checks have a kept result, and when they last ran: the `checks` of /api/health, /api/validate and a
 * change set review. Pages never run a whole model's checks themselves; `children` holds the button that does. */
export function ChecksSummary({ checks, children }: { checks: any; children?: ReactNode }) {
  if (!checks) return null;
  const n = (v: number) => v.toLocaleString();
  return (
    <div className="checks-summary small">
      <Badge kind={checks.pending ? "pending" : "ok"}>
        {checks.pending ? `${n(checks.pending)} of ${n(checks.total)} checks not run` : `${n(checks.total)} checks run`}
      </Badge>
      {checks.newest && <span className="muted">last run {checks.newest.slice(0, 16).replace("T", " ")} UTC</span>}
      {children}
    </div>
  );
}

/** Runs checks on request, showing the one running, then refreshes the page. `path` is /api/checks/run or
 * /api/examples/run; checks that do not fit in CATALOG_CHECK_BUDGET_S stay pending until the next run. */
export function RunChecks({ path = "/api/checks/run", body, label = "Run checks" }: { path?: string; body: any; label?: string }) {
  const { toast, refreshAll } = useApp();
  const [running, setRunning] = useState<string | null>(null);
  const run = async () => {
    setRunning("Starting…");
    try {
      const result = await api.stream(path, body, {
        onEvent: e => { if (e.type === "step" && e.state === "start") setRunning(e.label); },
      });
      const left = Array.isArray(result?.pending) ? result.pending.length : 0;
      if (left) toast(`${left.toLocaleString()} checks did not fit in the time allowed; run again to continue`, "err");
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setRunning(null);
    }
  };
  return running ? <span className="muted" role="status">{running}…</span> : <Button size="small" onClick={run}>{label}</Button>;
}

/**
 * The issues of a /api/validate answer, saying when checks that have not run could still find some. The server
 * sends a page, errors first; with `query` (the cs and ref the answer is for) the rest can be shown.
 */
export function CheckedIssues({ validation, issues = validation?.issues, query }: { validation: any; issues?: any[]; query?: Record<string, any> }) {
  const { toast } = useApp();
  const [later, setLater] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const first = validation?.issues;
  useEffect(() => setLater([]), [first]);
  if (!validation) return null;
  if (!issues?.length && validation.checks?.pending) {
    return <div className="muted small">No issues found so far. Data checks that have not run may still find some.</div>;
  }
  const counts = validation.issue_counts;
  const shown = (issues || []).length + later.length;
  const left = counts && issues === first ? counts.matching - shown : 0;
  const more = () => {
    setLoading(true);
    api.get(`/api/validate${qs({ ...query, offset: shown })}`)
      .then((page) => setLater((seen) => [...seen, ...page.issues]), (e) => toast(e.message, "err"))
      .finally(() => setLoading(false));
  };
  return <>
    <Issues issues={[...(issues || []), ...later]} />
    {left > 0 && <div className="row gap small">
      <span className="muted" role="status">
        Showing {shown.toLocaleString()} of {counts.matching.toLocaleString()} issues, errors first
        {counts.error > 0 && ` (${counts.error.toLocaleString()} errors)`}
      </span>
      {query && <Button size="small" disabled={loading} onClick={more}>{loading ? "Loading…" : "Show more"}</Button>}
    </div>}
  </>;
}

export function Issues({ issues }: { issues: any[] }) {
  const { model } = useApp();
  if (!issues?.length) return <div className="muted">No issues.</div>;
  return (
    <ul className="issues">
      {issues.map((i, n) => (
        <li key={n} className={i.level}>
          <Badge kind={i.level === "error" ? "err" : i.level === "info" ? "info" : "warn"}>{i.level}</Badge>{" "}
          <RefLink targetRef={i.element} tab={i.check === "values" ? "Values" : undefined} title={`${i.element} — open where this is fixed`}>
            {refLabel(model, i.element)}
          </RefLink>{" "}
          — {i.message}
        </li>
      ))}
    </ul>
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

/** Agent instructions for an object, kept in its AI context. */
export function AiContextField({ body, onChange, hint, label = "AI context" }: {
  body: any; onChange: (body: any) => void; hint?: ReactNode; label?: ReactNode;
}) {
  return <Field label={label} hint={hint ?? "Guidance agents read when they find, choose and explain this object. Editing it keeps approvals."}>
    {hintId => <textarea aria-describedby={hintId} rows={3} maxLength={4000} value={body.ai_context?.instructions || ""}
      onChange={e => onChange(withAi(body, e.target.value))} />}
  </Field>;
}
