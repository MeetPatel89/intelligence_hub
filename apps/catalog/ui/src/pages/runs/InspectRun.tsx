import { canObserve, qs } from "../../api";
import { useApp } from "../../state";
import { Link } from "../../ui";
import { ListTree } from "../../ui/icons";

/** A new ID for one conversation, sent with each of its turns so their recorded runs can be found together. */
export function conversationId(): string {
  // randomUUID needs a secure context; a catalog served over plain HTTP inside a network still gets an ID.
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return [...crypto.getRandomValues(new Uint8Array(16))].map(byte => byte.toString(16).padStart(2, "0")).join("");
}

/** For developers and reviewers: open the recorded run behind a turn. A turn that ended without a response
 * (stopped or failed) has no run ID to hand, so it opens its conversation's runs instead. */
export function InspectRun({ runId, session, label }: { runId?: string | null; session?: string; label?: string }) {
  const { user } = useApp();
  if (!canObserve(user) || (!runId && !session)) return null;
  return <Link className="button text small copy-button" path={runId ? `runs/${runId}` : `runs${qs({ session })}`}>
    <ListTree aria-hidden="true" />{label || (runId ? "Inspect run" : "Find this run")}</Link>;
}
