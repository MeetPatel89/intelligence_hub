import { useId, useLayoutEffect } from "react";
import { api, ApiError, canObserve, qs } from "../../api";
import { proposalPath, type ProposalOrigin } from "../../components";
import { useApp, useLoad } from "../../state";
import { CopyButton, Disclosure, Link, LoadState } from "../../ui";
import { ArrowLeft } from "../../ui/icons";

function returnToRun({ run, step, call }: ProposalOrigin, proposal: string) {
  const tab = step != null ? "timeline" : call != null ? "prompt" : "overview";
  return { tab, path: `runs/${run}${qs({ tab, step, call, proposal })}` };
}

/** Both Back and the review's return link restore the row, even inside a long, scrolling context table. */
export function RunProposalLink({ cs, id, step, call }: { cs: string; id: string; step?: number; call?: number }) {
  const { route } = useApp();
  const origin = { run: route.parts[1], step, call };
  const link = useId();
  const target = route.query.get("proposal") === id;
  useLayoutEffect(() => {
    if (!target) return;
    const node = document.getElementById(link);
    node?.focus({ preventScroll: true });
    node?.scrollIntoView({ block: "center", inline: "nearest" });
  }, [link, target]);
  return <Link id={link} className="run-proposal mono" aria-current={target || undefined} title="Open proposal in change set"
    path={proposalPath(cs, id, origin)} origin={returnToRun(origin, id).path}>{id}</Link>;
}

export function ProposalSource({ cs, id, showExcerpt }: { cs: string; id: string; showExcerpt?: boolean }) {
  const { route: { query }, user } = useApp();
  const run = query.get("run");
  if (!canObserve(user) || !run || !/^RUN-[\w-]+$/.test(run)) return null;
  const step = /^\d+$/.test(query.get("step") || "") ? Number(query.get("step")) : undefined;
  const call = step == null && /^[1-9]\d*$/.test(query.get("call") || "") ? Number(query.get("call")) : undefined;
  const { tab, path } = returnToRun({ run, step, call }, id);
  const back = <Link className="proposal-back" path={path}><ArrowLeft aria-hidden="true" />Back to run {tab}</Link>;
  // Overview lists the run's outputs. Only a context section refers to an input to the model.
  if (!showExcerpt || tab === "overview") return back;
  return <Disclosure title="Original prompt excerpt" className="proposal-source" actions={back}
    key={`${run}/${id}/${user.name}/${user.role}`}>
    <Excerpt run={run} cs={cs} id={id} />
  </Disclosure>;
}

const missing = {
  omitted: "This proposal was considered but left out of the prompt.",
  off: "Content capture was off for this run.",
  pruned: "The original prompt was removed after the retention period.",
  no_request: "This run has no recorded model request.",
  unavailable: "The recorded prompt has no complete excerpt for this proposal.",
};

type Section = { state: keyof typeof missing } | { state: "available"; excerpt: string };

/** Read the original text only while expanded. A later decision can change the review below. */
function Excerpt({ run, cs, id }: { run: string; cs: string; id: string }) {
  const [section, retry, , error] = useLoad<Section>(async () => {
    try {
      return await api.get(`/api/runs/${run}/context/proposals/${encodeURIComponent(id)}${qs({ cs })}`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return { state: "unavailable" };
      throw e;
    }
  }, [run, cs, id]);
  if (!section) return <LoadState label="Loading the excerpt…" error={error} retry={retry} />;
  if (section.state !== "available") return <p className="small muted">{missing[section.state]}</p>;
  return <>
    <div className="cluster small muted">
      Captured from model call 1, before any later review decisions.
      <CopyButton text={section.excerpt} label="Copy original prompt excerpt" />
    </div>
    <pre className="code-block" tabIndex={0}>{section.excerpt}</pre>
  </>;
}
