import { Check, Search, X } from "../ui/icons";
import { Alert, Badge, Button, Card, DataTable, Disclosure, EmptyState, Link, LoadState, Page, PageHeader, Tabs, Toolbar } from "../ui";
import { DiffView } from "../ui/CodeEditor";
import { ProposalSource } from "./runs/RunProposal";
import { useDialogs } from "../ui/Dialog";
import { useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, qs } from "../api";
import { useApp, useLoad, usePaged } from "../state";
import { CheckedIssues, ChecksSummary, ConflictView, Issues, ProposalCard, RefLink, ROLE_LABEL, RunChecks, ShowMore, mayAccept, proposalPath, refLabel } from "../components";
import { count } from "./dataset/shared";
import { kindsText } from "./dictionary/shared";

/** Change sets set aside (abandoned here, or superseded and cancelled by Knowledge Studio) are kept, but listed only on
 *  request. */
export const SET_ASIDE = ["abandoned", "superseded", "cancelled"];

function FindProposal() {
  const { go, route } = useApp();
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef(0);
  // Navigating away while the lookup runs must not send the person back to the review.
  useLayoutEffect(() => {
    setBusy(false);
    return () => { request.current++; };
  }, [route]);
  const find = async (event: FormEvent) => {
    event.preventDefault();
    const id = value.trim();
    if (!/^P-[\w-]+$/.test(id)) return setError("Enter a complete proposal ID starting with P-.");
    const current = ++request.current;
    setError("");
    setBusy(true);
    try {
      const match = await api.get(`/api/proposals/${encodeURIComponent(id)}/location`);
      if (current === request.current) go(proposalPath(match.change_set_id, match.id));
    } catch (e: any) {
      if (current === request.current) setError(e.status === 404 ? `No proposal found for ${id}.` : e.message);
    } finally {
      if (current === request.current) setBusy(false);
    }
  };
  return <form className="proposal-search" role="search" aria-label="Find proposal" onSubmit={find}>
    <div className="cluster">
      <label htmlFor="proposal-lookup">Find by proposal ID</label>
      <div className="row gap">
        <span className="catalog-filter"><Search aria-hidden="true" />
          <input id="proposal-lookup" type="search" placeholder="P-…" autoComplete="off" spellCheck={false}
            value={value} onChange={e => { request.current++; setValue(e.target.value); setError(""); setBusy(false); }} />
        </span>
        <Button type="submit" disabled={busy || !value.trim()}>{busy ? "Finding…" : "Find"}</Button>
      </div>
    </div>
    {error && <div className="small err-text" role="alert">{error}</div>}
  </form>;
}

export function ChangeSets() {
  const { go, setCsId, toast, csId, user, status } = useApp();
  const [showAside, setShowAside] = useState(false);
  // The server leaves the set-aside ones out unless asked, and says how many there are.
  const list = usePaged(`/api/changesets${qs({ exclude: showAside ? null : SET_ASIDE.join(",") })}`);
  const aside = usePaged(`/api/changesets${qs({ status: SET_ASIDE.join(","), limit: 1 })}`).total;
  const versions = usePaged("/api/versions");
  const [deleted] = useLoad(() => api.get("/api/deleted"), []);
  const shown = list.items;
  const revert = async (v: number) => {
    const cs = await api.post(`/api/versions/${v}/revert`);
    setCsId(cs.id);
    toast(`Created ${cs.id} to restore v${v}`);
    go(`changesets/${cs.id}`);
  };
  const restore = async (d: any) => {
    try {
      const res = await api.post("/api/restore", { cs_id: csId, kind: d.kind, element_id: d.id });
      setCsId(res.change_set_id);
      toast(`Added to ${res.change_set_id}: restore ${d.label}${res.proposals.length > 1 ? ` and ${res.proposals.length - 1} more` : ""}`);
      go(`changesets/${res.change_set_id}`);
    } catch (e: any) { toast(e.message, "err"); }
  };
  return (
    <Page>
      <PageHeader title="Change sets" actions={status.identity?.role !== "viewer" && <FindProposal />} />
      {aside > 0 && <label className="check small">
        <input type="checkbox" checked={showAside} onChange={e => setShowAside(e.target.checked)} /> Show abandoned ({aside})</label>}
      <div className="muted small">Every edit — UI, YAML, extracted SQL, assistant — lands in a change set as proposals. Only reviewed change sets are published.</div>
      <DataTable dense tall aria-label="Change sets">
        <thead><tr><th>ID</th><th>Title</th><th>Status</th><th>Proposals</th><th>By</th><th>Created</th></tr></thead>
        <tbody>
          {shown.map((c: any) => (
            <tr key={c.id}>
              <td><Link path={`changesets/${c.id}`}>{c.id}</Link></td>
              <td>{c.title}</td>
              <td><Badge kind={c.status === "published" ? "ok" : c.status === "open" ? "pending" : ""}>{c.status === "published" ? `published v${c.published_version}` : c.status}</Badge></td>
              <td className="small">{Object.entries(c.counts || {}).map(([k, v]) => `${v} ${k}`).join(", ")}</td>
              <td>{c.created_by}</td>
              <td className="small">{c.created_at.slice(0, 16)}</td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      <ShowMore list={list} noun="change sets" />
      <h2>Published versions</h2>
      <DataTable dense tall aria-label="Published versions">
        <thead><tr><th>Version</th><th>Title</th><th>Change set</th><th>By</th><th>At</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {versions.items.map((v: any, i: number) => (
            <tr key={v.version}>
              <td>v{v.version}</td>
              <td>{v.title}</td>
              <td><Link path={`changesets/${v.change_set_id}`}>{v.change_set_id}</Link></td>
              <td>{v.published_by}</td>
              <td className="small">{v.published_at.slice(0, 16)}</td>
              <td>{i > 0 && <Button size="small" onClick={() => revert(v.version)}>Revert to this</Button>}</td>
            </tr>
          ))}
        </tbody>
      </DataTable>
      <ShowMore list={versions} noun="versions" />
      {(deleted || []).length > 0 && <>
        <h2>Deleted</h2>
        <div className="muted small">Published deletions. Restoring proposes the object as it was just before, with what was deleted
          with it (a domain's objects, a dataset's relationships), in a change set for review.</div>
        <DataTable dense tall aria-label="Deleted objects">
          <thead><tr><th>Object</th><th>Domain</th><th>Deleted in</th><th>By</th><th>At</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {deleted.map((d: any) => (
              <tr key={`${d.kind}:${d.id}`}>
                <td>{d.label} <span className="muted small">{d.kind.replace("_", " ")}</span></td>
                <td>{d.kind === "domain" ? "" : d.domain}</td>
                <td><Link path={`changesets/${d.change_set_id}`}>v{d.version}</Link></td>
                <td>{d.deleted_by}</td>
                <td className="small">{d.deleted_at.slice(0, 16)}</td>
                <td>{user.role !== "viewer" && <Button size="small" onClick={() => restore(d)}>Restore</Button>}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      </>}
    </Page>
  );
}

/** Accept what waits on this page in one step, where more than one proposal does. It accepts what the person was
 *  shown and their role may accept, as each card's own button would, and says so before it does. */
function AcceptAll({ cs, pending, loading }: { cs: string; pending: any[]; loading: boolean }) {
  const { user, toast, refreshAll } = useApp();
  const { confirm } = useDialogs();
  const [busy, setBusy] = useState(false);
  const mine = pending.filter(p => mayAccept(p, user.role));
  if (user.role === "viewer" || mine.length < 2) return null;
  const others = pending.length - mine.length;
  const accept = async () => {
    const objects: Record<string, number> = {};
    for (const ref of new Set<string>(mine.map(p => `${p.kind}:${p.element_id}`))) {
      const kind = ref.split(":")[0];
      objects[kind] = (objects[kind] || 0) + 1;
    }
    const deleted = mine.filter(p => p.after === null).length;
    const confirmed = mine.filter(p => p.needs_confirmation_by).length;
    if (!await confirm({ title: `Accept ${count(mine.length, "proposal")}?`, action: `Accept ${mine.length.toLocaleString()}`,
      message: [`They cover ${kindsText(objects)}.`,
        deleted && `${deleted.toLocaleString()} of them ${deleted === 1 ? "deletes" : "delete"} something.`,
        confirmed && `${confirmed.toLocaleString()} of them ${confirmed === 1 ? "asks" : "ask"} for a confirmation, which you give by accepting.`,
        others && `${others.toLocaleString()} more ${others === 1 ? "needs" : "need"} the confirmation of another role and ${others === 1 ? "stays" : "stay"} pending.`,
        "Accepting publishes nothing, and each can be reopened until the change set is published."].filter(Boolean).join(" ") })) return;
    setBusy(true);
    try {
      const done = await api.post(`/api/changesets/${encodeURIComponent(cs)}/accept`, { proposals: mine.map(p => p.id) });
      toast(`Accepted ${count(done.accepted, "proposal")}`);
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };
  return <div className="row between">
    <span className="muted">{count(pending.length, "proposal")} to decide</span>
    <Button variant="primary" disabled={busy || loading} onClick={accept}>
      {busy ? "Accepting…" : `Accept ${others ? "" : "all "}${mine.length.toLocaleString()}…`}</Button>
  </div>;
}

export function ChangeSetReview({ id }: { id: string }) {
  const { prompt } = useDialogs();
  const { user, toast, refreshAll, csId, setCsId, go, model: draftModel, route } = useApp();
  const [data, reload, loading, error] = useLoad(() => api.get(`/api/changesets/${id}`), [id]);
  const proposal = route.query.get("proposal");
  const [tab, setTab] = useState("Business view");
  useLayoutEffect(() => { if (proposal) setTab("Business view"); }, [route]);
  const [publishErr, setPublishErr] = useState<any>(null);
  const back = <Link path="changesets">Change sets</Link>;
  if (!data) return <Page><PageHeader title={id} back={back} />
    {proposal && <ProposalSource cs={id} id={proposal} showExcerpt={!!error} />}
    <LoadState error={error} retry={reload} /></Page>;
  const cs = data.change_set;
  const waiting: any[] = data.proposals.filter((p: any) => p.status === "pending");
  const pending = waiting.length;
  const unresolved = data.proposals.filter((p: any) => p.status === "conflict").length + (data.conflicts || []).length;
  const log: any[] = cs.reviews || [];
  const reviews = log.filter((r: any) => r.decision === "approve" || r.decision === "request_changes");
  const abandoned = cs.status === "abandoned" ? [...log].reverse().find((r: any) => r.decision === "abandon") : null;
  const renames: any[] = (data.renames || []).filter((r: any) => !r.decided);
  // The first page of the draft's issues, errors first, with how many there are of each level.
  const errorCount: number = data.validation_counts?.error ?? (data.validation || []).filter((v: any) => v.level === "error").length;
  const changed = (data.impact || []).filter((r: any) => r.changed);
  const failing = (data.impact || []).filter((r: any) => r.after && !r.after.passed);
  const unchecked = (data.checks?.required_pending || []).length > 0;
  // Business view groups proposals by the element they change (design 3.6).
  const groups = new Map<string, any[]>();
  let found = false;
  for (const p of data.proposals) {
    const key = `${p.kind}:${p.element_id}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(p);
    if (p.id === proposal) found = true;
  }

  const updateMeta = async (patch: any) => {
    await api.patch(`/api/changesets/${id}`, patch);
    reload();
  };
  const abandon = async () => {
    const reason = await prompt({ title: `Abandon ${id}?`, label: "Why (optional)", multiline: true, action: "Abandon",
      message: "Its proposals are kept and stay readable here. It drops out of the change set lists and can be reopened." });
    if (reason === null) return;
    try {
      await api.post(`/api/changesets/${id}/abandon`, { reason });
      if (csId === id) setCsId(null);
      toast(`Abandoned ${id}`);
      go("changesets");
    } catch (e: any) { toast(e.message, "err"); }
  };
  const reopen = async () => {
    try {
      await api.post(`/api/changesets/${id}/reopen`);
      toast(`Reopened ${id}`);
      reload();
    } catch (e: any) { toast(e.message, "err"); }
  };
  const review = async (decision: string) => {
    const note = decision === "request_changes" ? await prompt({ title: "Request changes", label: "What needs to change before this can be published?", multiline: true, action: "Request changes" }) : "";
    if (note === null) return;
    try {
      await api.post(`/api/changesets/${id}/review`, { decision, note });
      toast(decision === "approve" ? "Approved" : "Changes requested — publishing is blocked until you approve or a reviewer waives it");
      reload();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const rename = async (r: any, confirm: boolean) => {
    try {
      const res = await api.post("/api/rename", { cs_id: id, ref: r.ref, new_id: r.to, confirm });
      toast(confirm ? `Rename confirmed: ${res.proposals.length} element(s) updated to use ${r.to}` : "Recorded as an intentional delete + add");
      reload();
      refreshAll();
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const publish = async (waiver?: string) => {
    try {
      const r = await api.post(`/api/changesets/${id}/publish`, { waiver });
      toast(`Published v${r.version}`);
      if (csId === id) setCsId(null);
      setPublishErr(null);
      refreshAll();
    } catch (e: any) {
      if (e instanceof ApiError && e.status === 400 && e.body?.errors) setPublishErr(e.body);
      else toast(e.message, "err");
    }
  };

  return (
    <Page>
      <PageHeader back={back}
        title={<>{cs.id} {cs.status !== "open" && cs.title}</>}
        meta={<span className="cluster">by {cs.created_by} · based on v{cs.base_version}
          <Badge kind={cs.status}>{cs.status === "published" ? `published v${cs.published_version}` : cs.status}</Badge>
        </span>} />
      {proposal && !found && <Alert role="alert">Proposal {proposal} was not found in {id}.</Alert>}
      {proposal && (!found || tab !== "Business view") && <ProposalSource cs={id} id={proposal} showExcerpt={!found} />}
      {cs.status === "open" && <input aria-label="Change set title" className="title-input" defaultValue={cs.title}
        onBlur={e => e.target.value !== cs.title && updateMeta({ title: e.target.value })} />}
      {cs.status === "open" ? (
        <textarea aria-label="Why is this change needed?" className="grow" rows={2} placeholder="Why is this change needed? (becomes part of every touched element's decision log)" defaultValue={cs.description}
          onBlur={(e) => e.target.value !== cs.description && updateMeta({ description: e.target.value })} />
      ) : (
        cs.description && <div className="muted">{cs.description}</div>
      )}
      {cs.status === "open" && <Card as="div" className="stack">
        <div className="cluster" role="group" aria-label="Change set checks">
          {loading ? <LoadState label="Validating…" /> : (
            <>
              {/* Until the checks this change affects have run, a clean result is not yet known. */}
              <Badge kind={errorCount ? "err" : unchecked ? "pending" : "ok"}>{errorCount ? `${errorCount.toLocaleString()} validation error(s)` : unchecked ? "validation" : <><Check aria-hidden="true" />validation</>}</Badge>
              <Badge kind={failing.length ? "err" : unchecked ? "pending" : "ok"}>{failing.length ? `${failing.length} failing example(s)` : unchecked ? "verified examples" : <><Check aria-hidden="true" />verified examples</>}</Badge>
              <Badge kind={changed.length ? "warn" : unchecked ? "pending" : "ok"}>{changed.length} example result(s) change</Badge>
              {data.checks?.required_pending?.length > 0 && <Badge kind="pending">{data.checks.required_pending.length} affected check(s) not run</Badge>}
              <Badge kind={pending ? "pending" : "ok"}>{pending} pending proposal(s)</Badge>
              {unresolved > 0 && <Badge kind="err">{unresolved} conflict(s) to resolve</Badge>}
              {renames.length > 0 && <Badge kind="warn">{renames.length} probable rename(s)</Badge>}
              {reviews.map((r) => (
                <Badge key={r.by} kind={r.decision === "approve" ? "ok" : "err"} title={r.note || ""}>
                  {r.decision === "approve" ? <><Check aria-hidden="true" />approved</> : <><X aria-hidden="true" />changes requested</>} by {r.by} ({ROLE_LABEL[r.role]})
                </Badge>
              ))}
            </>
          )}
        </div>
        <Toolbar className="review-actions">
          {user.role !== "viewer" && (
            <>
              <Button size="small" onClick={() => review("request_changes")}>Request changes</Button>
              <Button size="small" onClick={() => review("approve")}>Approve</Button>
            </>
          )}
          {cs.status === "open" && csId !== id && <Button size="small" onClick={() => setCsId(id)}>Make active</Button>}
          <Button variant="primary" disabled={pending + unresolved> 0 || user.role !== "reviewer"}
            title={user.role !== "reviewer" ? "Switch to r.kim (reviewer) to publish" : unresolved ? "Resolve the conflicts first" : pending ? "Decide all proposals first" : ""}
            onClick={() => publish()}>
            Publish
          </Button>
          {user.role !== "viewer" && <Button size="small" variant="text" className="danger-text" onClick={abandon}>Abandon…</Button>}
        </Toolbar>
      </Card>}
      {abandoned && <Alert>
        <div>Abandoned by {abandoned.by} on {abandoned.at.slice(0, 10)}{abandoned.note ? `: ${abandoned.note}` : "."}</div>
        {user.role !== "viewer" && <div><Button size="small" onClick={reopen}>Reopen</Button></div>}
      </Alert>}
      {publishErr && (
        <Alert tone="danger">
          <b>{publishErr.detail}</b>
          {publishErr.errors.length > 0 && <Issues issues={publishErr.errors} />}
          {publishErr.error_count > publishErr.errors.length && <div className="small">
            The first {publishErr.errors.length} of {publishErr.error_count.toLocaleString()} errors. The Validation tab lists them all.</div>}
          {(publishErr.changes_requested || []).map((r: any) => <div key={r.by}><X className="inline-icon" aria-hidden="true" /> {r.by} requested changes: {r.note || "(no note)"}</div>)}
          {publishErr.failing_examples.map((f: any) => <div key={f.id}><X className="inline-icon" aria-hidden="true" /> {f.question}: {f.after.failures.join("; ")}</div>)}
          {(publishErr.pending_checks || []).length > 0 && <div>
            <X className="inline-icon" aria-hidden="true" /> {publishErr.pending_checks.length} affected check(s) did not finish in the time allowed:{" "}
            {publishErr.pending_checks.slice(0, 10).map((r: string) => refLabel(draftModel, r)).join(", ")}{publishErr.pending_checks.length > 10 && ", …"}
          </div>}
          <Button size="small" onClick={async () => {
            const waiver = await prompt({ title: "Publish with waiver", label: "Waiver reason (recorded)", multiline: true, action: "Publish" });
            if (waiver) publish(waiver);
          }}>Publish with waiver…</Button>
        </Alert>
      )}
      <Tabs tabs={["Business view", "YAML diff", "Impact", "Validation"]} active={tab} onChange={setTab} />
      {tab === "Business view" && (
        <div className="stack">
          {data.proposals.length === 0 && <EmptyState>No proposals yet.</EmptyState>}
          {renames.map((r: any) => (
            <Alert key={r.ref}>
              <b>Probable rename:</b> {r.kind} “{r.label}”{r.container ? ` of ${r.container}` : ""} was removed and an identical one added with id{" "}
              <span className="mono">{r.to}</span> (was <span className="mono">{r.from}</span>). IDs are stable, so in a file a changed id looks like delete + add.
              {r.dangling.length > 0 && <div className="small">Still pointing at <span className="mono">{r.from}</span>: {r.dangling.join("; ")}.</div>}
              <div className="row gap">
                <Button variant="primary" size="small" onClick={() => rename(r, true)}>Treat as rename (update references)</Button>
                <Button size="small" onClick={() => rename(r, false)}>Keep as delete + add</Button>
              </div>
            </Alert>
          ))}
          {(data.conflicts || []).map((c: any) => (
            <Alert tone="danger" key={c.proposal}>
              <b>Conflict with what is published now.</b>
              <ConflictView pid={c.proposal} onChange={reload}
                items={c.conflicts.map((x: any) => ({ path: x.path, base: x.before, theirs: x.after, current: x.current, base_version: cs.base_version }))} />
            </Alert>
          ))}
          {cs.status === "open" && <AcceptAll cs={id} pending={waiting} loading={loading} />}
          {[...groups].map(([key, items]) => (
            <Card key={key}>
              <div className="row between">
                <h2><RefLink targetRef={key} title={key}>{refLabel(draftModel, key)}</RefLink></h2>
                <span className="muted small">{items[0].kind.replaceAll("_", " ")}</span>
              </div>
              {items.map(p => <ProposalCard key={p.id} p={p} onChange={reload}
                selected={p.id === proposal} readOnly={cs.status !== "open"}>
                {p.id === proposal && <ProposalSource cs={id} id={p.id} showExcerpt />}
              </ProposalCard>)}
            </Card>
          ))}
        </div>
      )}
      {tab === "YAML diff" && (
        <div className="stack">
          {(data.yaml_diff || []).length === 0 && <EmptyState>No object text changes.</EmptyState>}
          {(data.yaml_diff || []).map((d: any) => (
            <section key={d.kind + d.id} className="stack">
              <h2 className="diff-title"><RefLink targetRef={`${d.kind}:${d.id}`}>{refLabel(draftModel, `${d.kind}:${d.id}`)}</RefLink>{" "}
                <span className="muted small">{!d.before ? "added" : !d.after ? "deleted" : "changed"} · published ← → this change set</span></h2>
              <DiffView before={d.before ?? ""} after={d.after ?? ""} label={`Changes to ${d.kind} ${d.id}`} />
              <Disclosure title="Unified diff (text)">
                <pre className="diff">
                  {d.diff.split("\n").map((l: string, i: number) => (
                    <div key={i} className={l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : ""}>{l}</div>
                  ))}
                </pre>
              </Disclosure>
            </section>
          ))}
        </div>
      )}
      {cs.status === "open" && (tab === "Impact" || tab === "Validation") && (
        <ChecksSummary checks={data.checks}>
          {data.checks?.required?.length > 0 && <RunChecks body={{ cs_id: id, affected: true }} label="Run affected checks" />}
        </ChecksSummary>
      )}
      {tab === "Impact" && (
        <DataTable dense tall>
          <thead><tr><th>Verified example</th><th>Published</th><th>With this change</th><th /></tr></thead>
          <tbody>
            {(data.impact || []).map((r: any) => (
              <tr key={r.id} className={r.changed ? "changed" : ""}>
                <td>{r.question}{r.new && <Badge kind="pending">new</Badge>}</td>
                <td><ImpactCell r={r.before} /></td>
                <td><ImpactCell r={r.after} /></td>
                <td>{r.pending ? <Badge kind="pending">not run</Badge> : r.changed ? <Badge kind="warn">changed</Badge> : <span className="muted small">same</span>}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
      {tab === "Validation" && <CheckedIssues query={{ cs: id }}
        validation={{ issues: data.validation || [], issue_counts: data.validation_counts }} />}
    </Page>
  );
}

function ImpactCell({ r }: { r: any }) {
  if (!r) return <span className="muted">—</span>;
  return (
    <div>
      <Badge kind={r.passed ? "ok" : "err"}>{r.passed ? "pass" : "fail"}</Badge> {r.row_count ?? "?"} rows
      {r.failures?.map((f: string, i: number) => <div key={i} className="tiny err-text">{f}</div>)}
      {r.steps && <div className="tiny muted">{r.steps.filter((s: string) => s.includes("via")).join(" ")}</div>}
    </div>
  );
}
