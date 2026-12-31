// Create datasets from the tables ticked in the Technical catalog, together. The dialog first asks the server what
// that would do, which writes nothing, and offers the two choices a data dictionary import offers: publish now
// or review first, and whether a model writes the text that is missing. A domain that is itself a draft takes
// drafts alone, and the choice says so. Nothing is written until its button is pressed, and then exactly what was
// shown is.
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useApp } from "../state";
import { UnreviewedBadge } from "../trust";
import { Alert, Button, Toolbar } from "../ui";
import { Dialog } from "../ui/Dialog";
import { CircleAlert, Sparkles } from "../ui/icons";
import { count } from "./dataset/shared";
import { Choice, Listed } from "./dictionary/Check";
import { EstimateText } from "./dictionary/Fill";
import { kindsText } from "./dictionary/shared";

type Chosen = { publish: "now" | "review"; fill: boolean };

export function PublishTables({ tables, onClose, onDone }: {
  tables: string[]; onClose: () => void;
  /** What the server answered once the tables were published or added for review. */
  onDone: (done: any) => void;
}) {
  const { csId, domain, model, status, toast } = useApp();
  const [chosen, setChosen] = useState<Chosen>({ publish: "now", fill: !!status.llm?.configured });
  const [report, setReport] = useState<any | null>(null);
  const [checking, setChecking] = useState(true);
  const [publishing, setPublishing] = useState(false);
  const [stage, setStage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const body = (choice: Chosen) => ({ tables, domain, publish: choice.publish, fill: choice.fill, cs_id: csId || null });
  const follow = (signal?: AbortSignal) => ({
    signal, onEvent: (event: any) => { if (event.type === "step" && event.state === "start") setStage(event.label); },
  });

  /** Ask what publishing the tables would do as chosen. Nothing is written. */
  const check = async (choice: Chosen) => {
    abort.current?.abort();
    const controller = (abort.current = new AbortController());
    const mine = ++request.current;
    setChecking(true);
    setStage(null);
    setError(null);
    try {
      const found = await api.stream("/api/technical/datasets/check", body(choice), follow(controller.signal));
      if (mine !== request.current) return;
      setReport(found);
      // Where nothing may be published at once, drafts left for review are shown, which is what the check worked out.
      if (!found.publish_now.allowed && choice.publish === "now") setChosen({ ...choice, publish: "review" });
    } catch (e: any) {
      if (mine === request.current && e.name !== "AbortError") setError(e.message);
    } finally {
      if (mine === request.current) setChecking(false);
    }
  };
  useEffect(() => {
    check(chosen);
    return () => abort.current?.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // While the source's schema is read for the first time the tables cannot be found: the check asks again by itself.
  const reading = report?.source?.state === "reading";
  useEffect(() => {
    if (!reading || checking || publishing) return;
    const timer = setTimeout(() => check(chosen), 2500);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reading, report, checking, publishing]);

  const choose = (patch: Partial<Chosen>) => {
    const next = { ...chosen, ...patch };
    setChosen(next);
    check(next);
  };
  const run = async () => {
    if (!report) return;
    setPublishing(true);
    setStage(null);
    setError(null);
    try {
      onDone(await api.stream("/api/technical/datasets", { ...body(chosen), token: report.token }, follow()));
    } catch (e: any) {
      // The catalog or the source changed since the check: nothing was written, and the check is made again.
      if (e.status === 409) { toast(e.message, "err"); check(chosen); }
      else setError(e.message);
    } finally {
      setPublishing(false);
    }
  };

  const busy = checking || publishing;
  const plan = report?.plan;
  const may = report?.publish_now;
  const now = chosen.publish === "now" && !!may?.allowed;
  const made: number = plan?.create?.dataset || 0;
  const canFill = !!report?.fill?.available && report.fill.definitions > 0;
  const home = model?.elements?.domain?.[domain]?.label || domain;
  const joins = plan?.relationships;
  const missing = report?.matched?.missing_tables;
  const skipped = report?.skipped;
  const title = `Create ${tables.length === 1 ? "a dataset" : "datasets"} from ${count(tables.length, "table")}`;
  return <Dialog wide title={title} onClose={() => { if (!publishing) onClose(); }}>
    <div className="stack pick-tables">
      {busy && <p className="muted import-stage" role="status">{stage || (!publishing ? "Checking the tables" : now ? "Publishing" : "Adding the drafts")}…</p>}
      {error && <Alert tone="danger">{error}</Alert>}
      {reading && <Alert tone="draft" role="status">The source's schema is being read for the first time: {report.source.done.toLocaleString()} of{" "}
        {report.source.total ? report.source.total.toLocaleString() : "its"} tables so far. The check goes on by itself when that is done.</Alert>}
      {plan && <>
        <section className="stack" aria-label="What this does">
          {plan.nothing ? <p>Nothing: {skipped?.count ? `${skipped.count === 1 ? "the table" : "every table"} you picked already has a dataset in ${home}`
            : "none of the tables you picked is in the source"}.</p> : <ul className="outcome-list">
            <li>Creates <b>{kindsText(plan.create)}</b> in {home}.</li>
            <li>Every column of a table becomes a field. Names, data types and keys are read from the source's schema, and no row of data is read.
              Labels are made from the names (LIC_JURIS_ID_C becomes “Lic juris id”), and nothing has a description yet.</li>
            {joins.from_keys > 0 && <li>Relates datasets by {count(joins.from_keys, "foreign key")} the source declares.</li>}
            {joins.datasets_without > 0 && <li className="todo">{count(joins.datasets_without, "dataset")} {joins.datasets_without === 1 ? "has" : "have"} no
              relationship, because the source declares no foreign key for {joins.datasets_without === 1 ? "it" : "them"}. Questions
              across {joins.datasets_without === 1 ? "it and other datasets" : "them"} cannot be answered until someone adds one.</li>}
            {joins.unclear > 0 && <li className="todo">{count(joins.unclear, "foreign key")} could not be placed: the table {joins.unclear === 1 ? "it refers" : "they refer"} to
              has datasets in several domains. Add {joins.unclear === 1 ? "that relationship" : "those relationships"} by hand.</li>}
          </ul>}
          {skipped?.count > 0 && !plan.nothing && <p className="small">{count(skipped.count, "table")} already {skipped.count === 1 ? "has" : "have"} a
            dataset in {home} and {skipped.count === 1 ? "is" : "are"} left as {skipped.count === 1 ? "it is" : "they are"}.</p>}
          <Listed title="Tables that already have a dataset" list={skipped} columns={["Table", "Dataset"]}
            row={item => [<span className="mono">{item.table}</span>, item.label]} />
          {missing?.count > 0 && <p className="small warn-text"><CircleAlert aria-hidden="true" /> {count(missing.count, "table")} {missing.count === 1 ? "is" : "are"} no
            longer in the source and {missing.count === 1 ? "is" : "are"} left out.</p>}
          <Listed title="Tables not in the source" list={missing} columns={["Table"]} row={item => [<span className="mono">{item.table}</span>]} />
          <Listed title="Notes" list={{ count: report.issues.errors + report.issues.warnings, items: report.issues.items }} columns={["Note"]}
            row={item => [item.message]} />
        </section>
        {!plan.nothing && <>
          <fieldset className="choice-group" disabled={publishing}>
            <legend>When they are created</legend>
            <div className="choice-cards">
              <Choice name="publish" checked={chosen.publish === "now"} disabled={!may.allowed} onChange={() => choose({ publish: "now" })} title="Publish now">
                {!may.allowed ? <span className="choice-note warn-text"><CircleAlert aria-hidden="true" /> {may.reason}</span> : <>
                  <span className="choice-note">People can ask questions right away. {now && plan.unreviewed
                    ? <><b>{count(plan.unreviewed, "definition")}</b> {plan.unreviewed === 1 ? "is" : "are"} marked</> : "Every definition is marked"}{" "}
                    <UnreviewedBadge mark={{ origin: "source" }} compact /> until a person confirms {plan.unreviewed === 1 ? "it" : "them"}, and every page and
                    answer that uses one says so.</span>
                  <span className="choice-note">The checks against source data that a reviewed publish runs (are keys unique, does each relationship match
                    as it says) are not run. Run them afterwards with Run checks.</span>
                </>}
              </Choice>
              <Choice name="publish" checked={chosen.publish === "review"} onChange={() => choose({ publish: "review" })} title="Review first">
                <span className="choice-note">They wait as draft datasets in {csId ? <>{csId}, the change set you are working in</> : "a new change set"}.
                  Try them there at once: in Ask, choose Draft instead of Published. What is published stays as it is until they are
                  accepted and a reviewer publishes them.</span>
              </Choice>
            </div>
          </fieldset>
          <fieldset className="choice-group" disabled={publishing}>
            <legend>Fill gaps with AI</legend>
            <Choice type="checkbox" name="fill" checked={chosen.fill && canFill} disabled={!canFill} onChange={fill => choose({ fill })}
              title={<><Sparkles aria-hidden="true" />Have a model write labels and descriptions</>}>
              <EstimateText estimate={report.fill} />
              {canFill && <span className="choice-note">It starts once the datasets are published and works in the background: people can ask
                questions meanwhile, and you can stop it and continue it from the page that opens.</span>}
            </Choice>
          </fieldset>
          <p className="import-recap">{now
            ? <>Publishes a new catalog version at once{plan.unreviewed > 0 && <>, with {count(plan.unreviewed, "definition")} marked unreviewed</>}
              {chosen.fill && canFill && <>. Then a model writes {count(report.fill.attributes, "missing text")} in the background</>}. It is one change set: its
              diff, the history and revert work as for any change.</>
            : csId ? `Adds ${count(made, "draft dataset")} to ${csId}. Nothing is published.`
            : "Leaves one change set of draft datasets for a reviewer. Nothing is published."}</p>
        </>}
      </>}
      {report?.blocked && !reading && <Alert tone="danger">{report.blocked}</Alert>}
      <Toolbar className="dialog-actions">
        <Button data-dialog-focus disabled={publishing} onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || !plan || plan.nothing || !!report.blocked || !!error} onClick={run}>
          {publishing ? (now ? "Publishing…" : "Adding…") : !plan || plan.nothing ? "Create" : now ? `Publish ${count(made, "dataset")}` : `Add ${count(made, "draft")} for review`}</Button>
      </Toolbar>
    </div>
  </Dialog>;
}
