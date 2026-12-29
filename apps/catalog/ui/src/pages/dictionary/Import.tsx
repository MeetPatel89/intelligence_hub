// Start a catalog from a data dictionary (#/dictionary): choose the file, check it and choose, then import.
// #/dictionary/<import> shows what one import made and how far a model's work on it is, so the page can be
// left and come back to. Tables published together from the Technical catalog are an import too, and end here.
import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, download } from "../../api";
import { RunChecks } from "../../components";
import { useApp, useLoad } from "../../state";
import { Alert, Button, Card, DataTable, EmptyState, Link, LoadState, Page, PageHeader, Toolbar } from "../../ui";
import { Check, CircleDashed, Database, Download, FileSpreadsheet, Upload } from "../../ui/icons";
import { count } from "../dataset/shared";
import { CheckStep } from "./Check";
import { FillProgress, FillStart, useImport } from "./Fill";
import { fillText, importPath, kindsText, madeText, megabytes, when, type Choices } from "./shared";

const STEPS = ["Choose a file", "Check and choose", "Done"];

function Steps({ at }: { at: number }) {
  return <ol className="import-steps" aria-label="Steps of an import">
    {STEPS.map((name, i) => <li key={name} className={i < at ? "done" : i === at ? "current" : ""} aria-current={i === at ? "step" : undefined}>
      <span className="step-number" aria-hidden="true">{i < at ? <Check /> : i + 1}</span>
      <span>{name}{i < at && <span className="sr-only"> (done)</span>}</span>
    </li>)}
  </ol>;
}

const SAMPLE: string[][] = [
  ["domain", "Producer Licensing", "", "", "Producer Licensing", "Who is licensed to sell which lines of insurance, and where."],
  ["table", "Producer Licensing", "PRODUCER_LICENSES", "", "Licenses", "One row per license a producer holds in a state."],
  ["column", "Producer Licensing", "PRODUCER_LICENSES", "LIC_JURIS_ID_C", "License state", "State that issued the license."],
];

/** Step 1: what a data dictionary is, the file to drop, a template to start from, and the last imports. */
function FileStep({ overview, onFile }: { overview: any; onFile: (file: File) => void }) {
  const { toast } = useApp();
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const take = (files: FileList | null) => { if (files?.length) onFile(files[0]); };
  const drop = (event: DragEvent) => { event.preventDefault(); setOver(false); take(event.dataTransfer.files); };
  const template = (format: string) => download(`/api/dictionary/template?format=${format}`, `data-dictionary-template.${format}`)
    .catch((e: any) => toast(e.message, "err"));
  const discovery = overview.source.discovery;
  return <div className="stack import-file-step">
    <p className="import-lead">A data dictionary is a file that says, in business words, what your tables and columns mean. Upload one and the
      catalog is built from it: a domain for each business area, a dataset for each table, a field for each column, and the relationships
      between them. Nothing is written until you have seen what the import would do.</p>
    <div className={`dropzone${over ? " over" : ""}`} onDragOver={event => { event.preventDefault(); setOver(true); }}
      onDragLeave={() => setOver(false)} onDrop={drop}>
      <span className="empty-icon"><Upload aria-hidden="true" /></span>
      <strong>Drop your data dictionary here</strong>
      <span className="muted">CSV, Excel (.xlsx) or JSON · up to {megabytes(overview.max_bytes)} and {overview.max_rows.toLocaleString()} rows</span>
      <Button variant="primary" onClick={() => input.current?.click()}>Choose a file</Button>
      <input ref={input} type="file" className="sr-only" tabIndex={-1} aria-label="Data dictionary file"
        accept=".csv,.tsv,.txt,.xlsx,.xlsm,.json" onChange={event => { take(event.target.files); event.target.value = ""; }} />
    </div>
    {discovery.state !== "ready" && discovery.state !== "partial" && <Alert tone={discovery.state === "error" ? "danger" : "draft"}>
      {discovery.state === "error" ? "The source's schema could not be read, so a file cannot be matched to it yet. See Technical catalog."
        : "The source's schema has not been read yet. It is read when you check a file, which takes a little longer the first time."}</Alert>}
    <Card className="stack" aria-label="What the file should hold">
      <div className="section-heading">
        <h2>What the file should hold</h2>
        <Toolbar role="group" aria-label="Download a filled template">
          <span className="muted small">A filled template:</span>
          {[["xlsx", "Excel"], ["csv", "CSV"], ["json", "JSON"]].map(([format, name]) =>
            <Button key={format} size="small" onClick={() => template(format)}><Download aria-hidden="true" />{name}</Button>)}
        </Toolbar>
      </div>
      <p>One row for each thing you describe: its <b>type</b> (domain, table, column, query or relationship), its <b>domain</b>, its{" "}
        <b>name</b> in the database, a <b>label</b> people would say, and a <b>description</b>. A column's row also names its table.</p>
      <DataTable dense aria-label="Example rows of a data dictionary">
        <thead><tr>{["Type", "Domain", "Table", "Column", "Label", "Description"].map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{SAMPLE.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j} className={j === 2 || j === 3 ? "mono" : undefined}>{cell}</td>)}</tr>)}</tbody>
      </DataTable>
      <ul className="import-notes">
        <li><b>Your own headers are fine.</b> Table Name, Column Name, Business Name, Definition and Subject Area are read as they are. Where
          the page cannot tell what a column of your file holds, it asks.</li>
        <li><b>Optional columns:</b> synonyms, what one row of a table is, whether a column is a key, an example question, the SQL of a
          query example, and the two sides of a relationship.</li>
        <li><b>Excel:</b> one sheet per type, or one sheet with a type column. <b>JSON:</b> the same rows as a list, or nested by domain and table.</li>
        <li><b>Data types and keys</b> come from the source, not from the file. Without a description a field is named from its column:
          LIC_JURIS_ID_C becomes “Lic juris id”.</li>
      </ul>
    </Card>
    {overview.imports.length > 0 && <Card className="stack" aria-label="Recent imports">
      <h2>Recent imports</h2>
      <ul className="import-list">
        {overview.imports.map((record: any) => <li key={record.id}>
          <span className="row-title"><Link path={importPath(record)}>{record.title || record.id}</Link>
            <small>{madeText(record)} · {record.created_by} · {when(record.created_at)}{fillText(record) && ` · ${fillText(record)}`}</small></span>
        </li>)}
      </ul>
    </Card>}
  </div>;
}

/** Step 3, and the page of one import afterwards: what it made, what that means, and where to go next. */
function Result({ id, fillError, onAnother, onKind }: {
  id: string; fillError: string | null; onAnother: () => void;
  /** Told what kind of import this is once its record is read, for the page's heading. */
  onKind: (kind: string) => void;
}) {
  const { go, model, domain, setDomain, status, user } = useApp();
  const { record, error, set } = useImport(id);
  const kind: string | undefined = record?.kind;
  useEffect(() => { if (kind) onKind(kind); }, [kind]);
  if (!record) return <LoadState error={error} label="Reading the import…" />;
  const summary = record.summary || {};
  const described = record.kind === "describe";
  // Tables picked in the Technical catalog and published together: the same record, with no file behind it.
  const tables = record.kind === "tables";
  const published = !!record.version;
  const absent = summary.matched ? summary.matched.of - summary.matched.tables : 0;
  const made = kindsText(summary.create), changed = kindsText(summary.update);
  const domains: string[] = (summary.domains || record.options?.domains || []).filter((name: string) => model?.elements?.domain?.[name]);
  // The pages an import leads to are scoped to a domain: one of the import's, unless the one in use is among them.
  const enter = (path: string) => { if (domains.length && !domains.includes(domain)) setDomain(domains[0]); go(path); };
  const canFill = published && !described && !record.fill_state && status.llm?.configured && summary.unreviewed > 0;
  return <div className="stack import-result">
    <Card as="div" className="import-file">
      <span className={`stat-icon ${published || described ? "done" : ""}`}>{described ? <CircleDashed aria-hidden="true" />
        : tables ? <Database aria-hidden="true" /> : <FileSpreadsheet aria-hidden="true" />}</span>
      <span className="row-title"><strong>{record.title || record.id}</strong>
        <small>{described ? "Describe with AI"
          : tables ? (published ? `Published as v${record.version}` : record.change_set_id ? "Added for review" : "Nothing was published")
          : published ? `Imported and published as v${record.version}` : record.change_set_id
          ? "Imported for review" : "Nothing was imported"} · {record.created_by} · {when(record.created_at)}</small></span>
    </Card>
    {!described && <Card className="stack" aria-label={tables ? "What publishing the tables made" : "What the import made"}>
      <h2>{published ? (tables ? "Your datasets are ready to use" : "Your catalog is ready to use") : record.change_set_id ? "Waiting for review" : "Nothing changed"}</h2>
      <ul className="outcome-list">
        {made && <li>{published ? "Created" : "Proposes"} {made}.</li>}
        {changed && <li>{published ? "Updated" : "Proposes changes to"} {changed}.</li>}
        {!made && !changed && <li>{tables ? "Every table picked already had a dataset, or is not in the source." : "The catalog already held what this file describes."}</li>}
        {tables && summary.skipped > 0 && (made || changed) && <li>{count(summary.skipped, "table")} already had a dataset
          and {summary.skipped === 1 ? "was left as it was" : "were left as they were"}.</li>}
        {absent > 0 && <li className="todo">{count(absent, "table")}{tables ? "" : " of the file"} {absent === 1 ? "is" : "are"} not
          in the source and {absent === 1 ? "was" : "were"} left out.</li>}
        {summary.issues?.errors > 0 && <li className="todo">{count(summary.issues.errors, "row")} of the file could not be read
          and {summary.issues.errors === 1 ? "was" : "were"} left out.</li>}
        {summary.held > 0 && <li className="todo">{count(summary.held, "difference")} to definitions people have reviewed {summary.held === 1 ? "waits" : "wait"} as{" "}
          {summary.held === 1 ? "a proposal" : "proposals"} in <Link path={`changesets/${summary.held_change_set}`}>{summary.held_change_set}</Link>.</li>}
      </ul>
      {published && summary.unreviewed > 0 && <Alert tone="warning" className="review-banner">
        <CircleDashed aria-hidden="true" />
        <div className="review-body">
          <p><b>{count(summary.unreviewed, "definition")} {summary.unreviewed === 1 ? "is" : "are"} published and marked Unreviewed.</b>{" "}
            Nobody has checked {summary.unreviewed === 1 ? "it" : "them"}. People can ask questions now, and an answer that uses an unreviewed
            definition says so and names it. Review them where you work: a dataset's page marks the dataset, or the fields you choose, as reviewed.</p>
          <p className="small">The checks against source data (are keys unique, does each relationship match as it says) were not
            run {tables ? "when the tables were published" : "by the import"}. {user.role !== "viewer" && <RunChecks body={{}} />}</p>
        </div>
      </Alert>}
      {!published && record.change_set_id && <p>Nothing is published yet. {tables ? "The draft datasets" : "The import's proposals"} wait in{" "}
        <Link path={`changesets/${record.change_set_id}`}>{record.change_set_id}</Link> for a reviewer to accept and publish, as with any other change.</p>}
      <Toolbar className="import-actions">
        {published && <Button variant="primary" onClick={() => enter("ask")}>Ask a question</Button>}
        {published && summary.unreviewed > 0 && <Button onClick={() => enter("datasets?show=unreviewed")}>Review definitions</Button>}
        {record.change_set_id && <Link variant={published ? "default" : "primary"} path={`changesets/${record.change_set_id}`}>
          {published ? "See what changed" : "Open the change set"}</Link>}
        {tables ? <Button onClick={() => go("technical")}>Publish more tables</Button> : <Button onClick={onAnother}>Import another file</Button>}
      </Toolbar>
    </Card>}
    {fillError && !record.fill_state && <Alert tone="warning">The model did not start on the missing text: {fillError}</Alert>}
    <FillProgress record={record} onChange={set} />
    {canFill && <FillStart record={record} onChange={set} />}
    {described && <Toolbar className="import-actions">
      <Button onClick={() => enter("datasets")}>Open the datasets</Button>
      <Button onClick={onAnother}>Import a data dictionary</Button>
    </Toolbar>}
  </div>;
}

export function DictionaryPage() {
  const { route, user, go, toast, refreshAll } = useApp();
  // #/technical/published/<import> is the same page for tables published together from the Technical catalog.
  const fromTechnical = route.page === "technical";
  const id = fromTechnical ? route.parts[2] : route.parts[1];
  const editor = user.role !== "viewer";
  const [overview, , , overviewError] = useLoad<any>(() => editor ? api.get("/api/dictionary") : Promise.resolve(null), [user.role]);
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<any | null>(null);
  const [choices, setChoices] = useState<Choices | null>(null);
  const [checking, setChecking] = useState(false);
  const [importing, setImporting] = useState(false);
  const [stage, setStage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [fillError, setFillError] = useState<{ id: string; reason: string } | null>(null);
  // The kind of the import on screen, once its record is read: tables picked in the Technical catalog have no file.
  const [shown, setShown] = useState<{ id: string; kind: string } | null>(null);
  const request = useRef(0);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);

  const send = (path: string, target: File, chosen: Choices, extra: Record<string, unknown>, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("file", target);
    form.append("options", JSON.stringify({ ...chosen, default_domain: chosen.default_domain || null, ...extra }));
    return api.stream(path, form, { signal, onEvent: event => { if (event.type === "step" && event.state === "start") setStage(event.label); } });
  };

  /** Ask what importing the file would do as chosen. Nothing is written. */
  const check = async (target: File, chosen: Choices) => {
    abort.current?.abort();
    const controller = (abort.current = new AbortController());
    const mine = ++request.current;
    setChecking(true);
    setStage(null);
    setError(null);
    try {
      const found = await send("/api/dictionary/check", target, chosen, {}, controller.signal);
      if (mine !== request.current) return;
      setReport(found);
      // Someone who may not publish at once is shown the import left for review, which is what the check worked out.
      if (!found.publish_now.allowed && chosen.publish === "now") setChoices({ ...chosen, publish: "review" });
    } catch (e: any) {
      if (mine === request.current && e.name !== "AbortError") setError(e.message);
    } finally {
      if (mine === request.current) setChecking(false);
    }
  };

  // While the source's schema is read for the first time the check cannot match the file: it asks again by itself.
  const reading = report?.source?.state === "reading";
  useEffect(() => {
    if (!reading || !file || !choices || checking || importing) return;
    const timer = setTimeout(() => check(file, choices), 2500);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reading, report, checking, importing]);

  const reset = () => {
    abort.current?.abort();
    request.current++;
    setFile(null);
    setReport(null);
    setError(null);
    setChecking(false);
  };
  // Once the page shows an import, the file that made it is let go: "Import another file" starts from nothing.
  useEffect(() => {
    if (id) reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  const begin = (target: File) => {
    const fresh: Choices = {
      scope: "dictionary", domains: null, rest_domain: overview.rest_domain, publish: overview.publish_now.allowed ? "now" : "review",
      restore: false, fill: overview.fill.available, mapping: {}, default_domain: "",
    };
    setFile(target);
    setReport(null);
    setChoices(fresh);
    check(target, fresh);
  };
  const choose = (patch: Partial<Choices>, later = false) => {
    if (!file || !choices) return;
    const next = { ...choices, ...patch };
    setChoices(next);
    if (!later) check(file, next);
  };

  const run = async () => {
    if (!file || !choices || !report) return;
    setImporting(true);
    setStage(null);
    setError(null);
    try {
      const done = await send("/api/dictionary/import", file, choices, { token: report.token });
      setFillError(done.fill_error ? { id: done.import.id, reason: done.fill_error } : null);
      refreshAll();
      go(`dictionary/${done.import.id}`);
    } catch (e: any) {
      // The catalog or the source changed since the check: nothing was written, and the check is made again.
      if (e.status === 409) { toast(e.message, "err"); check(file, choices); }
      else setError(e.message);
    } finally {
      setImporting(false);
    }
  };

  const title = "Data dictionary";
  if (!editor) return <Page><PageHeader title={title} />
    <EmptyState icon={FileSpreadsheet} title="Importing is for people who maintain the catalog">
      Business owners, developers and reviewers start a catalog from a data dictionary. Ask one of them, or switch role.</EmptyState></Page>;
  const step = id ? 2 : file ? 1 : 0;
  const picked = !!id && (fromTechnical || (shown?.id === id && shown.kind === "tables"));
  return <Page className="import-page">
    {picked ? <PageHeader title="Tables published together" meta="Source tables picked in the Technical catalog" back={<Link path="technical">Technical catalog</Link>} />
      : <PageHeader title={title} meta="Start the catalog from a file that describes your tables and columns" />}
    {!picked && <Steps at={step} />}
    {id ? <Result id={id} fillError={fillError?.id === id ? fillError.reason : null} onAnother={() => go("dictionary")}
        onKind={kind => setShown({ id, kind })} />
      : !overview ? <LoadState error={overviewError} label="Loading…" />
      : file && choices ? <CheckStep overview={overview} file={file} report={report} choices={choices} setChoices={choose}
          recheck={() => check(file, choices)} checking={checking} importing={importing} error={error} stage={stage}
          onImport={run} onReset={reset} />
      : <FileStep overview={overview} onFile={begin} />}
  </Page>;
}
