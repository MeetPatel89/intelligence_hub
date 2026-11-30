import { useState } from "react";
import { api } from "./api";
import { useApp, useLoad } from "./state";
import { Alert, Button, LoadState, Toolbar } from "./ui";
import { Dialog } from "./ui/Dialog";
import { RefLink } from "./components";

const NOUNS: Record<string, [string, string]> = {
  domain: ["domain", "domains"], concept: ["concept", "concepts"], dataset: ["dataset", "datasets"],
  base_query: ["base query", "base queries"], relationship: ["relationship", "relationships"], metric: ["metric", "metrics"],
  value_mapping: ["value mapping", "value mappings"], verified_query: ["verified query", "verified queries"],
  test: ["verified example", "verified examples"],
};
const noun = (kind: string, n = 1) => (NOUNS[kind] ?? [kind, kind + "s"])[n === 1 ? 0 : 1];
type Item = { ref: string; kind: string; id: string; label: string };
type Plan = { remove: Item[]; used_by: Item[]; blocked_by_sessions: string[] };

/** "Delete …" for any object. Deleting is a proposal in the change set like any edit: it takes effect when a reviewer
 *  publishes, and the history keeps every version so the object can be restored from the Change sets page. */
export function DeleteButton({ kind, id, label, onDeleted }: {
  kind: string; id: string; label: string; onDeleted?: (changeSetId: string) => void;
}) {
  const { user } = useApp();
  const [open, setOpen] = useState(false);
  if (user.role === "viewer") return null;
  return <>
    <Button size="small" variant="text" className="danger-text" onClick={() => setOpen(true)}>Delete {noun(kind)}</Button>
    {open && <DeleteDialog kind={kind} id={id} label={label} onClose={() => setOpen(false)} onDeleted={onDeleted} />}
  </>;
}

function DeleteDialog({ kind, id, label, onClose, onDeleted }: {
  kind: string; id: string; label: string; onClose: () => void; onDeleted?: (changeSetId: string) => void;
}) {
  const { csId, setCsId, reloadModel, refreshAll, toast } = useApp();
  const [plan, , , loadError] = useLoad<Plan>(() => api.get(`/api/removal?${new URLSearchParams({ kind, id, ...(csId ? { cs: csId } : {}) })}`), [kind, id, csId]);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const others = (plan?.remove ?? []).filter(r => r.ref !== `${kind}:${id}`);
  const groups = Object.entries(others.reduce<Record<string, number>>((acc, r) => ({ ...acc, [r.kind]: (acc[r.kind] ?? 0) + 1 }), {}));
  const blocked = (plan?.blocked_by_sessions ?? []).length > 0;

  const remove = async () => {
    setBusy(true); setError("");
    try {
      const res = await api.post("/api/remove", { cs_id: csId, kind, element_id: id });
      if (res.change_set_id !== csId) setCsId(res.change_set_id);
      await reloadModel(res.change_set_id);
      refreshAll();
      toast(`Added to ${res.change_set_id}: delete ${label}${others.length ? ` and ${others.length} more` : ""}`);
      onClose();
      onDeleted?.(res.change_set_id);
    } catch (e: any) { setError(e.message); setBusy(false); }
  };

  return <Dialog title={`Delete ${label}?`} onClose={onClose}>
    <div className="stack delete-dialog">
      {!plan ? <LoadState error={loadError} label="Checking what uses it…" /> : <>
        {groups.length > 0 && <div>
          <p>{kind === "domain" ? "Everything in this domain is deleted with it:" : "Deleted with it:"}</p>
          <ul aria-label="Deleted with it">
            {kind === "domain" ? groups.map(([k, n]) => <li key={k}>{n} {noun(k, n)}</li>)
              : others.map(r => <li key={r.ref}>{r.label} <span className="muted small">({noun(r.kind)})</span></li>)}
          </ul>
        </div>}
        {plan.used_by.length > 0 && <div>
          <p>Still used by these, which will fail validation until they are changed or deleted too:</p>
          <ul aria-label="Still used by">
            {plan.used_by.map(r => <li key={r.ref}><RefLink targetRef={r.ref} onClick={onClose}>{r.label}</RefLink>
              {" "}<span className="muted small">({noun(r.kind)})</span></li>)}
          </ul>
        </div>}
        {blocked && <Alert tone="danger">Knowledge Studio sessions are still working on this domain
          ({plan.blocked_by_sessions.join(", ")}). Finish or cancel them first.</Alert>}
        <p className="small muted">This goes into {csId ? csId : "a new change set"} and takes effect when a reviewer publishes it.
          The history keeps {kind === "domain" ? "everything" : "it"}, so it can be restored from the Change sets page.</p>
      </>}
      {error && <Alert tone="danger">{error}</Alert>}
      <Toolbar className="dialog-actions">
        <Button data-dialog-focus onClick={onClose}>Cancel</Button>
        <Button variant="danger" disabled={!plan || busy || blocked} onClick={remove}>Delete {noun(kind)}</Button>
      </Toolbar>
    </div>
  </Dialog>;
}
