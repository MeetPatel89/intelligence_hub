import type { ReactNode } from "react";
import { Button } from "../../ui";

/** What the server keeps of a turn (`catalog_api.conversations`): the question, its plan in a line and what came
 * of it. It never has rows: the rows a person was shown are in the turn's run, and are read from there. */
export type Kept = {
  key: string; seq: number; asked_at: string; domain: string | null; question: string;
  status: "pending" | "ok" | "unanswered"; outcome: string | null; row_count: number | null;
  plan: string | null; continued: boolean; said: string | null;
};

/** Where a turn that was read back stands. Its answer is on the page (`recorded`), can be asked for (`unread`),
 * is being read, or cannot be shown: the question had no answer, or the record of it is not there to read. */
export type Recorded = "unread" | "reading" | "recorded" | "unanswered" | "pending" | "running" | "off" | "pruned" | "missing" | "failed";

const WHY: Partial<Record<Recorded, string>> = {
  pending: "This question was stopped, or failed, before it was answered.",
  running: "This question is being answered now.",
  off: "This deployment keeps no record of what an answer returned, so the answer cannot be shown again.",
  pruned: "The record of this answer is older than records are kept for, so the answer cannot be shown again.",
  missing: "The record of this answer is not available, so the answer cannot be shown again.",
  failed: "The answer could not be read.",
};

const count = (n: number) => n.toLocaleString("en-US");

function outcome(kept: Kept): string {
  if (kept.status === "pending") return "";
  if (kept.status === "ok")
    return kept.row_count == null ? "It was answered." : `It returned ${count(kept.row_count)} ${kept.row_count === 1 ? "row" : "rows"}.`;
  if (kept.outcome === "suggestions") return "Approved questions close to this one were offered, and none was chosen.";
  if (kept.outcome === "inputs") return "The approved query for this question asked for inputs, and none were given.";
  return kept.said ? `Not answered: ${kept.said}` : "It was not answered.";
}

/** A turn of a conversation opened again, while its answer is not on the page: what the conversation keeps of
 * it, why there is no answer to show when there is none, and the ways on from here. */
export function KeptTurn({ kept, state, busy, onShow, onAgain, children }: {
  kept: Kept; state: Recorded; busy: boolean; onShow: () => void; onAgain: () => void; children?: ReactNode;
}) {
  if (state === "reading") return <p className="muted" role="status">Reading the answer…</p>;
  const said = outcome(kept);
  return <div className="kept-turn">
    {said && <p>{said}{kept.status === "ok" && kept.continued && " It was a follow-up to the turns before it."}</p>}
    {kept.plan && <p className="muted small">Planned as {kept.plan}.</p>}
    {WHY[state] && <p className="muted small">{WHY[state]}</p>}
    <div className="chat-actions pinned">
      {state === "unread" && <Button size="small" onClick={onShow}>Show the answer</Button>}
      {(state === "running" || state === "failed") && <Button size="small" onClick={onShow}>Check again</Button>}
      <Button size="small" disabled={busy} onClick={onAgain}>Ask again</Button>
      {children}
    </div>
  </div>;
}
