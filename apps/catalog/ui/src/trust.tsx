// What people are told about definitions nobody has reviewed.
//
// A data dictionary import, and tables published together from the Technical catalog, publish definitions at
// once, and a model may write the text they lack. Neither was checked by a person, so each such definition is
// "unreviewed" until someone marks it reviewed, certifies it or edits it. The same words are used at three levels: one definition (a badge), a page (a banner) and an answer
// (a notice). Each is an icon with words, never color alone.
import { useState, type CSSProperties, type ReactNode } from "react";
import { api } from "./api";
import { selectionFromRef, useApp, useLoad } from "./state";
import { Alert, Badge, Button, Link } from "./ui";
import { useDialogs } from "./ui/Dialog";
import { CircleAlert, CircleDashed, Info, Sparkles } from "./ui/icons";
import { count, listOf } from "./pages/dataset/shared";
import { importPath } from "./pages/dictionary/shared";

/** Why a published definition is unreviewed (`store.unreviewed`): where it came from, and what a model wrote of it. */
export type Mark = { origin: string; written?: string[]; given?: string[]; import_id?: string | null; at?: string };

/** Each origin in the words that follow "Unreviewed", as a count, and as a sentence. */
export const ORIGINS: Record<string, { short: string; counted: string; long: string }> = {
  dictionary: { short: "from your dictionary", counted: "from a data dictionary",
    long: "It was published from a data dictionary, and no person has checked it since." },
  ai: { short: "AI-written", counted: "written by AI",
    long: "A model wrote part of it, and no person has checked what it wrote." },
  source: { short: "named from the source", counted: "named from the source alone",
    long: "Its name was made from the source's own name for it. Nobody has described or checked it." },
};
const ORDER = ["dictionary", "ai", "source"];
const words = (name: string) => name.replaceAll("_", " ");

/** "8 from a data dictionary and 1 written by AI". */
export function originsText(origins: Record<string, number> | undefined): string {
  return listOf(ORDER.filter(origin => origins?.[origin]).map(origin => `${origins![origin].toLocaleString()} ${ORIGINS[origin].counted}`));
}

/** The state of one definition nobody has reviewed. `parts` instead says how many of a dataset's fields are. */
export function UnreviewedBadge({ mark, compact, parts }: { mark?: Mark | null; compact?: boolean; parts?: number }) {
  if (!mark) {
    return <Badge tone="warning" title={`${count(parts || 0, "field")} of this dataset ${parts === 1 ? "has" : "have"} not been reviewed by a person.`}>
      <CircleDashed aria-hidden="true" />{(parts || 0).toLocaleString()} unreviewed</Badge>;
  }
  const origin = ORIGINS[mark.origin];
  const Icon = mark.origin === "ai" ? Sparkles : CircleDashed;
  const wrote = mark.written?.length ? ` The model wrote its ${listOf(mark.written.map(words))}.` : "";
  return <Badge tone="warning" title={`${origin?.long ?? "No person has checked it."}${wrote} Answers that use it say so.`}>
    <Icon aria-hidden="true" />Unreviewed{!compact && origin && <span className="badge-detail"> · {origin.short}</span>}
  </Badge>;
}

/** How many references one request may name (`store.REVIEWED_AT_ONCE`). */
const AT_ONCE = 500;

/** Say that a person has read definitions and accepts them as published (`POST /api/review`). */
export function useMarkReviewed() {
  const { toast, refreshAll } = useApp();
  const [busy, setBusy] = useState(false);
  const mark = async (refs: string[], nested = false): Promise<boolean> => {
    setBusy(true);
    let cleared = 0;
    try {
      for (let at = 0; at < refs.length; at += AT_ONCE)
        cleared += (await api.post("/api/review", { refs: refs.slice(at, at + AT_ONCE), nested })).cleared;
      toast(cleared ? `${count(cleared, "definition")} marked reviewed` : "Nothing here was unreviewed");
      refreshAll();
      return true;
    } catch (e: any) {
      toast(e.message, "err");
      if (cleared) refreshAll();
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { mark, busy };
}

/** How much of a dataset nobody has reviewed, itself and its fields, as the model index counts it. */
export function datasetReview(model: any, name: string): { unreviewed: number; total: number } {
  const cert = model?.certifications?.[`dataset:${name}`];
  return { unreviewed: (cert?.state === "unreviewed" ? 1 : 0) + (cert?.parts?.unreviewed || 0), total: 1 + (cert?.parts?.total || 0) };
}

/** In the Inspector: why the selected definition is unreviewed, and the import it came from. */
export function UnreviewedNote({ refKey }: { refKey: string }) {
  const { model, nested, user } = useApp();
  const cert = model?.certifications?.[refKey] ?? nested.certifications[refKey];
  const mark: Mark | null = cert?.state === "unreviewed" ? cert.unreviewed : null;
  const from = user.role !== "viewer" && mark?.import_id ? mark.import_id : null;
  const [record] = useLoad<any>(() => from ? api.get(`/api/dictionary/imports/${encodeURIComponent(from)}`).catch(() => null) : Promise.resolve(null), [from]);
  if (!mark) return null;
  return <div className="unreviewed-note small">
    <p>{ORIGINS[mark.origin]?.long ?? "No person has checked it."}{mark.written?.length ? ` The model wrote its ${listOf(mark.written.map(words))}.` : ""}{" "}
      An answer that uses it says so.</p>
    {record?.id === from && <p className="muted">From <Link path={importPath(record)}>{record.title || record.id}</Link>, by {record.created_by} on{" "}
      {new Date(record.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })}.</p>}
    {user.role !== "viewer" && <p className="muted">Mark it reviewed once you have read it. Certifying it is the step after.</p>}
  </div>;
}

/** Mark definitions reviewed. With `confirm`, the person is first told how many that is and what it means. */
export function MarkReviewed({ refs, nested, confirm: asked, children = "Mark reviewed", variant = "default", onDone }: {
  refs: string[]; nested?: boolean; confirm?: { title: string; message: string }; children?: ReactNode;
  variant?: "default" | "text" | "primary"; onDone?: () => void;
}) {
  const { user } = useApp();
  const { confirm } = useDialogs();
  const { mark, busy } = useMarkReviewed();
  if (user.role === "viewer" || !refs.length) return null;
  const run = async () => {
    if (asked && !(await confirm({ ...asked, action: "Mark reviewed" }))) return;
    if (await mark(refs, nested)) onDone?.();
  };
  return <Button size="small" variant={variant} disabled={busy} onClick={run}
    title="You have read it and accept it as published. It then reads as uncertified: certifying is the step after.">{children}</Button>;
}

/** How much of the published catalog nobody has reviewed, in all and for each domain (`GET /api/review`). */
export type Review = {
  total: number; unreviewed: number; origins: Record<string, number>;
  domains: { name: string; label: string; total: number; unreviewed: number; origins: Record<string, number>;
    datasets: { total: number; unreviewed: number } }[];
};
export function useReview(): Review | null {
  const { model } = useApp();
  const [review] = useLoad<Review | null>(() => api.get("/api/review").catch(() => null), [model?.published_version]);
  return review;
}

/** A share of a whole as a bar, with its label for people who do not see it. */
export function Meter({ value, max, label }: { value: number; max: number; label: string }) {
  const share = max > 0 ? Math.min(100, Math.max(0, (100 * value) / max)) : 0;
  return <div className="meter" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={Math.min(value, max)}
    style={{ "--share": `${share}%` } as CSSProperties}><span /></div>;
}

/** One notice for a page: how many of its definitions nobody has reviewed, where they came from and how far the
 *  review is. Nothing is drawn when all of them are reviewed. */
export function ReviewBanner({ unreviewed, total, origins, where, children }: {
  unreviewed: number; total: number; origins?: Record<string, number>; where: string; children?: ReactNode;
}) {
  if (!unreviewed) return null;
  const from = originsText(origins);
  return <Alert tone="warning" className="review-banner" role="region" aria-label="Unreviewed definitions">
    <CircleDashed aria-hidden="true" />
    <div className="review-body">
      <p><b>{unreviewed.toLocaleString()} of the {count(total, "definition")} in {where} {unreviewed === 1 ? "has" : "have"} not been reviewed.</b>{" "}
        {from && <>{from}. </>}Nobody has checked {unreviewed === 1 ? "it" : "them"}, so an answer that uses {unreviewed === 1 ? "it" : "one"} can
        be wrong, and says so.</p>
      <div className="review-progress">
        <Meter value={total - unreviewed} max={total} label="Definitions reviewed" />
        <span>{(total - unreviewed).toLocaleString()} of {total.toLocaleString()} reviewed</span>
        {children && <span className="review-actions-row">{children}</span>}
      </div>
    </div>
  </Alert>;
}

/** A toggle that narrows a list to what nobody has reviewed. Hidden when nothing in the list is unreviewed. */
export function UnreviewedFilter({ count: n, on, onChange }: { count: number; on: boolean; onChange: (on: boolean) => void }) {
  if (!n && !on) return null;
  return <Button size="small" className="filter-toggle" aria-pressed={on} onClick={() => onChange(!on)}>
    <CircleDashed aria-hidden="true" />Unreviewed{" "}<span className="tab-count">{n.toLocaleString()}</span></Button>;
}

const LISTED = 6;

/** What an answer rests on, above its result: the definitions it used that nobody has reviewed, by name and
 *  origin, then those that are stale, uncertified or failing a check. Each opens in the Inspector. */
export function TrustNotice({ trust, used, labelOf, which }: {
  trust: any; used: string[]; labelOf: (ref: string) => string; which: string;
}) {
  const { failing, setSelection, setRightTab } = useApp();
  const [all, setAll] = useState(false);
  const definitions: any[] = trust?.definitions || [];
  const unreviewed = definitions.filter(one => one.state === "unreviewed");
  const others = definitions.filter(one => one.state !== "unreviewed");
  const failed = used.filter(ref => failing[ref]?.length);
  const total: number = trust?.counts?.unreviewed ?? 0;
  const uncertain: number = (trust?.counts?.stale ?? 0) + (trust?.counts?.uncertified ?? 0);
  if (!total && !uncertain && !failed.length) return null;
  const open = (ref: string) => { setSelection(selectionFromRef(ref)); setRightTab("inspector"); };
  const named = (ref: string, label: string) => <Button variant="text" className="inline" onClick={() => open(ref)}
    title="Show this definition in the Inspector">{label}</Button>;
  const why = (one: any) => one.state === "stale" ? `stale: ${listOf(one.stale?.length ? one.stale : ["something it relies on changed"])}`
    : one.missing?.length ? `${listOf(one.missing)} not certified` : "not certified";
  const shown = all ? unreviewed : unreviewed.slice(0, LISTED);
  const from = originsText(trust?.origins);
  return <div className="trust-notices" role="region" aria-label={"What this answer rests on" + which}>
    {failed.length > 0 && <Alert tone="danger" className="trust-notice">
      <CircleAlert aria-hidden="true" />
      <div><b>{failed.length === 1 ? "A check fails" : "Checks fail"} for {count(failed.length, "definition")} this answer uses.</b>{" "}
        {failed.slice(0, LISTED).map((ref, i) => <span key={ref}>{i > 0 && "; "}{named(ref, labelOf(ref))} ({failing[ref][0]})</span>)}
        {failed.length > LISTED && <span>; and {(failed.length - LISTED).toLocaleString()} more</span>}</div>
    </Alert>}
    {total > 0 && <Alert tone="warning" className="trust-notice">
      <CircleDashed aria-hidden="true" />
      <div className="stack-tight">
        <span><b>This answer uses {count(total, "definition")} nobody has reviewed.</b>{" "}
          {total === 1 ? "It was" : "They were"} published without a person checking {total === 1 ? "it" : "them"}
          {from && <> ({from})</>}, so the result can be wrong. Check it before you rely on it.</span>
        <ul className="trust-list" aria-label="Unreviewed definitions this answer used">
          {shown.map(one => <li key={one.ref}>{named(one.ref, one.label)} <span className="trust-origin">· {ORIGINS[one.origin]?.short ?? "unreviewed"}</span></li>)}
          {total > shown.length && <li>{unreviewed.length > shown.length
            ? <Button variant="text" className="inline" onClick={() => setAll(true)}>and {(total - shown.length).toLocaleString()} more</Button>
            : <span>and {(total - shown.length).toLocaleString()} more</span>}</li>}
        </ul>
      </div>
    </Alert>}
    {uncertain > 0 && <p className="trust-quiet small">
      <Info className="inline-icon" aria-hidden="true" />{" "}
      {total > 0 ? "Also not certified: " : `This answer uses ${count(uncertain, "definition")} that ${uncertain === 1 ? "is" : "are"} not certified: `}
      {others.map((one, i) => <span key={one.ref}>{i > 0 && "; "}{named(one.ref, one.label)} <span className="muted">({why(one)})</span></span>)}
      {uncertain > others.length && <span className="muted">{others.length > 0 && "; "}and {(uncertain - others.length).toLocaleString()} more</span>}
    </p>}
  </div>;
}
