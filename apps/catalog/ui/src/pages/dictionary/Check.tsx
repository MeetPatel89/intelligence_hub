// The check of a data dictionary: what was read, what the source has of it, the choices the person importing
// makes with what each one means, and what the import will then do. Nothing is written until they import.
import { useEffect, useId, useState, type ReactNode } from "react";
import { Alert, Badge, Button, Card, DataTable, Disclosure, Field, Toolbar } from "../../ui";
import { Check, CircleAlert, FileSpreadsheet, Sparkles } from "../../ui/icons";
import { UnreviewedBadge } from "../../trust";
import { count } from "../dataset/shared";
import { EstimateText } from "./Fill";
import { kindsText, type Choices } from "./shared";

type Props = {
  overview: any; file: File; report: any | null; choices: Choices;
  /** Change what is chosen. The file is checked again at once unless `later`, which waits for `recheck`. */
  setChoices: (patch: Partial<Choices>, later?: boolean) => void;
  recheck: () => void; checking: boolean; importing: boolean; error: string | null;
  /** What the server is doing while a check or an import runs, in its own words. */
  stage: string | null;
  onImport: () => void; onReset: () => void;
};

/** A choice among a few, each shown with what it means. The control is named by its title and described by the
 *  rest, and the whole card takes the click (the label is stretched over it). */
export function Choice({ type = "radio", name, checked, disabled, onChange, title, tag, children }: {
  type?: "radio" | "checkbox"; name: string; checked: boolean; disabled?: boolean; onChange: (checked: boolean) => void;
  title: ReactNode; tag?: string; children: ReactNode;
}) {
  const id = useId();
  return <div className={`choice${checked ? " checked" : ""}${disabled ? " disabled" : ""}`}>
    <input id={id} type={type} name={name} checked={checked} disabled={disabled} aria-describedby={`${id}-notes`}
      onChange={e => onChange(e.target.checked)} />
    <div className="choice-body">
      <span className="choice-title"><label htmlFor={id}>{title}</label>{tag && <Badge>{tag}</Badge>}</span>
      <div id={`${id}-notes`} className="choice-notes">{children}</div>
    </div>
  </div>;
}

/** A text the person types, taken when they leave the box or press Enter, so the file is not checked per key. */
function Committed({ label, hint, value, onCommit, disabled }: { label: string; hint?: string; value: string; onCommit: (value: string) => void; disabled?: boolean }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  const commit = () => { if (text.trim() !== value) onCommit(text.trim()); };
  return <Field label={label} hint={hint} className="choice-field">
    {hintId => <input aria-describedby={hint ? hintId : undefined} value={text} disabled={disabled} maxLength={200}
      onChange={e => setText(e.target.value)} onBlur={commit}
      onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); commit(); } }} />}
  </Field>;
}

export function Listed({ title, list, columns, row }: { title: string; list: { count: number; items: any[] }; columns: string[]; row: (item: any) => ReactNode[] }) {
  if (!list?.count) return null;
  return <Disclosure title={`${title} (${list.count.toLocaleString()})`}>
    <DataTable dense aria-label={title}>
      <thead><tr>{columns.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
      <tbody>{list.items.map((item, i) => <tr key={i}>{row(item).map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
    </DataTable>
    {list.count > list.items.length && <p className="small muted">and {(list.count - list.items.length).toLocaleString()} more.</p>}
  </Disclosure>;
}

/** What the source has of the file, and the rows that could not be read. */
function Findings({ report }: { report: any }) {
  const { matched, issues } = report;
  const missingTables = matched.of - matched.tables, missingColumns = matched.columns_of - matched.columns;
  const facts: { ok: boolean; text: string }[] = [
    { ok: !missingTables, text: missingTables
      ? `${matched.tables.toLocaleString()} of ${count(matched.of, "table")} found in the source; ${missingTables.toLocaleString()} ${missingTables === 1 ? "is" : "are"} not there and ${missingTables === 1 ? "is" : "are"} left out`
      : `${matched.of === 1 ? "The table is" : `All ${matched.of.toLocaleString()} tables are`} in the source` },
    { ok: !missingColumns, text: missingColumns
      ? `${matched.columns.toLocaleString()} of ${count(matched.columns_of, "column")} found; ${missingColumns.toLocaleString()} ${missingColumns === 1 ? "is" : "are"} not in ${missingColumns === 1 ? "its table" : "their tables"} and ${missingColumns === 1 ? "is" : "are"} left out`
      : `${matched.columns_of === 1 ? "The column is" : `All ${matched.columns_of.toLocaleString()} columns are`} in ${matched.columns_of === 1 ? "its table" : "their tables"}` },
    ...(issues.errors ? [{ ok: false, text: `${count(issues.errors, "row")} could not be read and ${issues.errors === 1 ? "is" : "are"} left out` }] : []),
    ...(issues.warnings ? [{ ok: false, text: `${count(issues.warnings, "note")} about the file` }] : []),
  ];
  return <section className="stack import-found" aria-label="What was found">
    <ul className="readiness" aria-label="What the source has of the file">
      {facts.map(fact => <li key={fact.text} className={fact.ok ? "ok" : "todo"}>
        {fact.ok ? <Check aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}{fact.text}</li>)}
    </ul>
    <p className="small muted">Data types and keys are read from the source ({report.source.tables.toLocaleString()} tables,{" "}
      {report.source.columns.toLocaleString()} columns in its saved schema), not from the file.</p>
    <Listed title="Tables not in the source" list={matched.missing_tables} columns={["Table", "Domain", "In the file"]}
      row={item => [<span className="mono">{item.table}</span>, item.domain, item.where]} />
    <Listed title="Columns not in the source" list={matched.missing_columns} columns={["Table", "Column", "In the file"]}
      row={item => [<span className="mono">{item.table}</span>, <span className="mono">{item.column}</span>, item.where]} />
    <Listed title="Rows with a problem" list={{ count: issues.errors + issues.warnings, items: issues.items }} columns={["In the file", "Problem"]}
      row={item => [item.where || "The file", item.message]} />
  </section>;
}

/** How each header of the file was read, and the place to say what a header holds where it could not tell. */
function Columns({ overview, report, choices, setChoices, recheck, checking }: Pick<Props, "overview" | "report" | "choices" | "setChoices" | "recheck" | "checking">) {
  const needs: any[] = report.needs;
  const unplaced = needs.some(need => need.column === "domain") || !!choices.default_domain;
  const read = (sheet: any, column: any): string => choices.mapping[sheet.name]?.[column.header] ?? column.reads ?? "";
  const pick = (sheet: string, header: string, value: string) =>
    setChoices({ mapping: { ...choices.mapping, [sheet]: { ...choices.mapping[sheet], [header]: value } } }, true);
  const body = <div className="stack">
    {report.file.sheets.map((sheet: any) => <div key={sheet.name} className="stack">
      {report.file.sheets.length > 1 && <h4>{sheet.name} <span className="muted">· {count(sheet.rows, "row")}{sheet.type ? `, each a ${sheet.type}` : ""}</span></h4>}
      <DataTable dense aria-label={`Columns of ${sheet.name}`}>
        <thead><tr><th scope="col">Header in the file</th><th scope="col">Read as</th></tr></thead>
        <tbody>{sheet.columns.map((column: any) => <tr key={column.header}>
          <td className="mono">{column.header}</td>
          <td><select aria-label={`What ${column.header} holds`} value={read(sheet, column)} onChange={e => pick(sheet.name, column.header, e.target.value)}>
            <option value="">Not used</option>
            {overview.columns.map((known: any) => <option key={known.name} value={known.name}>{known.label}</option>)}
          </select></td>
        </tr>)}</tbody>
      </DataTable>
    </div>)}
    {unplaced && <Committed label="Domain for rows that name none" hint="One business area for every row without a domain, for example Producer Licensing."
      value={choices.default_domain} onCommit={default_domain => setChoices({ default_domain }, true)} />}
    <div><Button size="small" variant={needs.length ? "primary" : "default"} disabled={checking} onClick={recheck}>Check again</Button></div>
  </div>;
  if (!needs.length) return <Disclosure title="How your file's columns were read">{body}</Disclosure>;
  return <Card className="stack" aria-label="What the file's columns hold">
    <h2>Tell us what your file's columns hold</h2>
    <Alert tone="warning"><ul className="plain-list">{needs.map((need, i) => <li key={i}>{need.message}</li>)}</ul></Alert>
    <p className="small muted">Nothing in your file needs to change. Choose what each header holds, then check again.</p>
    {body}
  </Card>;
}

function ScopeChoice({ report, choices, setChoices, busy }: Pick<Props, "report" | "choices" | "setChoices"> & { busy: boolean }) {
  const { scopes, limit } = report;
  const described = scopes.dictionary, all = scopes.everything;
  const size = (scope: any) => <span className="choice-note">The catalog would then hold {scope.catalog_datasets.toLocaleString()} of
    the {limit.toLocaleString()} datasets it is built for.</span>;
  const bare = (scope: any) => [scope.undescribed.datasets && count(scope.undescribed.datasets, "dataset"),
    scope.undescribed.fields && count(scope.undescribed.fields, "field")].filter(Boolean).join(" and ");
  const domains: any[] = report.domains;
  const toggle = (name: string, on: boolean) => {
    const chosen = domains.filter(one => one.name === name ? on : one.chosen).map(one => one.name);
    setChoices({ domains: chosen.length === domains.length ? null : chosen });
  };
  return <fieldset className="choice-group" disabled={busy}>
    <legend>How much comes in</legend>
    <div className="choice-cards">
      <Choice name="scope" checked={choices.scope === "dictionary"} onChange={() => setChoices({ scope: "dictionary" })}
        title="Only what the dictionary describes" tag="Recommended">
        <span className="choice-note"><b>{count(described.datasets, "new dataset")}</b> and <b>{count(described.fields, "new field")}</b>: the tables
          and columns of your file, plus the key columns the source declares for those tables, because joins need them.
          {bare(described) && <> {bare(described)} {described.undescribed.datasets + described.undescribed.fields === 1 ? "has" : "have"} no description.</>}</span>
        <span className="choice-note">The rest of the source stays in the Technical catalog and can be added later.</span>
        {size(described)}
        {described.over_limit && <span className="choice-note warn-text"><CircleAlert aria-hidden="true" /> That is over the limit. Choose which domains to bring in.</span>}
      </Choice>
      <Choice name="scope" checked={choices.scope === "everything"} disabled={all.over_limit} onChange={() => setChoices({ scope: "everything" })}
        title="Everything this connection can see">
        <span className="choice-note"><b>{count(all.datasets, "new dataset")}</b> and <b>{count(all.fields, "new field")}</b>: every table and column
          the app's sign-in to the source can read.
          {all.tables.undescribed > 0 && <> {count(all.tables.undescribed, "table")} {all.tables.undescribed === 1 ? "is" : "are"} not in your file.</>}
          {bare(all) && <> What your file does not name is labelled from the source's own names (LIC_JURIS_ID_C becomes “Lic juris id”),
            and {bare(all)} {all.undescribed.datasets + all.undescribed.fields === 1 ? "has" : "have"} no description.</>}</span>
        <ul className="choice-points">
          <li>An answer that uses an undescribed definition is likelier to be wrong, and says so.</li>
          <li>Everyone who can ask here can then ask about all of it, through the app's own connection, whatever their own access to the
            database. Access per person comes with the authentication work.</li>
        </ul>
        {size(all)}
        {all.over_limit && <span className="choice-note warn-text"><CircleAlert aria-hidden="true" /> Held back: that is more than
          the {limit.toLocaleString()} datasets a catalog is built for. An operator can raise CATALOG_DICTIONARY_MAX_DATASETS, to 2,000 at most.</span>}
      </Choice>
    </div>
    {choices.scope === "everything" && <Committed label="Domain for the tables your file does not describe"
      hint="They are grouped under this name until someone sorts them into business areas."
      value={choices.rest_domain} onCommit={rest_domain => rest_domain && setChoices({ rest_domain })} />}
    {choices.scope === "dictionary" && domains.length > 1 && <div className="stack" role="group" aria-label="Domains to bring in">
      <span className="field-label">Domains to bring in</span>
      <div className="domain-picks">{domains.map(one => <label key={one.name} className="check">
        <input type="checkbox" checked={one.chosen} onChange={e => toggle(one.name, e.target.checked)} />
        <span>{one.label} <span className="muted small">{one.found.toLocaleString()} of {count(one.tables, "table")} in the source ·{" "}
          {count(one.datasets, "new dataset")}, {count(one.fields, "new field")}</span></span>
      </label>)}</div>
    </div>}
  </fieldset>;
}

function FillChoice({ report, choices, setChoices, busy }: Pick<Props, "report" | "choices" | "setChoices"> & { busy: boolean }) {
  const estimate = report.fill;
  const can = estimate.available && estimate.definitions > 0;
  return <fieldset className="choice-group" disabled={busy}>
    <legend>Fill gaps with AI</legend>
    <Choice type="checkbox" name="fill" checked={choices.fill && can} disabled={!can} onChange={fill => setChoices({ fill })}
      title={<><Sparkles aria-hidden="true" />Have a model write what your file leaves out</>}>
      <EstimateText estimate={estimate} />
      {can && <span className="choice-note">It starts after the import and works in the background: people can ask questions meanwhile, and you
        can stop it and continue it from this page.</span>}
    </Choice>
  </fieldset>;
}

function PublishChoice({ report, choices, setChoices, busy }: Pick<Props, "report" | "choices" | "setChoices"> & { busy: boolean }) {
  const may = report.publish_now;
  const marked: number = report.plan.unreviewed;
  return <fieldset className="choice-group" disabled={busy}>
    <legend>When it is imported</legend>
    <div className="choice-cards">
      <Choice name="publish" checked={choices.publish === "now"} disabled={!may.allowed} onChange={() => setChoices({ publish: "now" })}
        title="Publish now">
        <span className="choice-note">People can ask questions right away. {choices.publish === "now" && marked
          ? <><b>{count(marked, "definition")}</b> {marked === 1 ? "is" : "are"} marked</> : "Every definition it makes is marked"}{" "}
          <UnreviewedBadge mark={{ origin: "dictionary" }} compact /> until a person confirms {marked === 1 ? "it" : "them"}, and every page and
          answer that uses one says so.</span>
        <span className="choice-note">The checks against source data that a reviewed publish runs (are keys unique, does each relationship match
          as it says) are not run by the import. Run them afterwards with Run checks.</span>
        {!may.allowed && <span className="choice-note warn-text"><CircleAlert aria-hidden="true" /> {may.reason}</span>}
      </Choice>
      <Choice name="publish" checked={choices.publish === "review"} onChange={() => setChoices({ publish: "review" })} title="Review first">
        <span className="choice-note">Everything waits as proposals in one change set. Try it there first: make that change set active
          and choose Draft in Ask. What is published stays as it is until the proposals are accepted and a reviewer publishes them.</span>
      </Choice>
    </div>
  </fieldset>;
}

/** What the import will do as chosen, and the button that does it. */
function Outcome({ report, choices, setChoices, checking, importing, error, onImport, onReset }: Pick<Props,
  "report" | "choices" | "setChoices" | "checking" | "importing" | "error" | "onImport" | "onReset">) {
  const plan = report.plan;
  const joins = plan.relationships;
  const now = choices.publish === "now" && report.publish_now.allowed;
  const fills = now && choices.fill && report.fill.available && report.fill.definitions > 0;
  const made = kindsText(plan.create), changed = kindsText(plan.update);
  return <Card className="stack import-outcome" aria-label="What this import does">
    <h2>What this import does</h2>
    {plan.nothing ? <p>Nothing: the catalog already holds what this file describes.</p> : <ul className="outcome-list">
      {made && <li>Creates {made}.</li>}
      {changed && <li>Updates {changed} that nobody has reviewed yet with what the file says now.</li>}
      {plan.unchanged > 0 && <li>Leaves {count(plan.unchanged, "definition")} as {plan.unchanged === 1 ? "it is" : "they are"}: the file says the same.</li>}
      {(joins.from_file > 0 || joins.from_keys > 0) && <li>Relates datasets by {[joins.from_file && `${count(joins.from_file, "relationship")} from your file`,
        joins.from_keys && `${count(joins.from_keys, "foreign key")} the source declares`].filter(Boolean).join(" and ")}.</li>}
      {joins.datasets_without > 0 && <li className="todo">{count(joins.datasets_without, "dataset")} {joins.datasets_without === 1 ? "has" : "have"} no
        relationship, so questions across {joins.datasets_without === 1 ? "it and other datasets" : "them"} cannot be answered yet.</li>}
      {joins.unclear > 0 && <li className="todo">{count(joins.unclear, "foreign key")} could not be placed: the table {joins.unclear === 1 ? "it refers" : "they refer"} to
        has datasets in several domains. Add {joins.unclear === 1 ? "that relationship" : "those relationships"} by hand.</li>}
      {joins.without_field > 0 && <li className="todo">{count(joins.without_field, "relationship")} {joins.without_field === 1 ? "names" : "name"} a
        column that is not coming in, and {joins.without_field === 1 ? "is" : "are"} left out.</li>}
      {plan.queries > 0 && <li>Keeps {count(plan.queries, "query example")} with {plan.queries === 1 ? "its" : "their"} SQL as evidence. {plan.queries === 1 ? "It is" : "They are"} not
        run as approved answers; open {plan.queries === 1 ? "it" : "them"} in Knowledge Studio for a proper review.</li>}
    </ul>}
    <Listed title="Differences to definitions people have reviewed" list={plan.held} columns={["Definition", "What the file says differently"]}
      row={item => [item.label, item.what]} />
    {plan.held.count > 0 && <p className="small">{count(plan.held.count, "difference")} to what people have reviewed or certified {plan.held.count === 1 ? "is" : "are"} not
      applied. {plan.held.count === 1 ? "It waits" : "They wait"} as proposals in a change set of {plan.held.count === 1 ? "its" : "their"} own.</p>}
    {plan.removed.count > 0 && <div className="stack">
      <Listed title="Removed from the catalog by someone" list={plan.removed} columns={["Definition"]} row={item => [item.label]} />
      <label className="check"><input type="checkbox" checked={choices.restore} disabled={checking || importing}
        onChange={e => setChoices({ restore: e.target.checked })} />
        <span>Bring back the {count(plan.removed.count, "definition")} your file describes that someone removed from the catalog.
          <span className="muted"> Left off, {plan.removed.count === 1 ? "it stays" : "they stay"} out.</span></span></label>
    </div>}
    {report.blocked && <Alert tone="danger">{report.blocked}</Alert>}
    <p className="import-recap">{plan.nothing ? "There is nothing to import."
      : now ? <>Publishes a new catalog version at once{plan.unreviewed > 0 && <>, with {count(plan.unreviewed, "definition")} marked unreviewed</>}
        {fills && <>. Then a model writes {count(report.fill.attributes, "missing text")} in the background</>}. It is one change set: its
        diff, the history and revert work as for any change.</>
      : "Leaves one change set of proposals for a reviewer. Nothing is published."}</p>
    <Toolbar className="import-actions">
      <Button disabled={importing} onClick={onReset}>Cancel</Button>
      <Button variant="primary" disabled={checking || importing || !!report.blocked || plan.nothing || !!error} onClick={onImport}>
        {importing ? "Importing…" : now ? "Import and publish" : "Import for review"}</Button>
    </Toolbar>
  </Card>;
}

export function CheckStep(props: Props) {
  const { file, report, checking, importing, error, stage, onReset } = props;
  const reading = report?.source?.state === "reading";
  const busy = checking || importing;
  const told = report && kindsText({ domain: report.found.domains, dataset: 0, field: 0 });
  return <div className="stack import-check">
    <Card as="div" className="import-file">
      <span className="stat-icon"><FileSpreadsheet aria-hidden="true" /></span>
      <span className="row-title"><strong>{file.name}</strong>
        <small>{report ? <>{count(report.file.rows, "row")} in {count(report.file.sheets.length, "sheet")}. It describes {told || "no domain"},{" "}
          {count(report.found.tables, "table")}, {count(report.found.columns, "column")}, {count(report.found.relationships, "relationship")} and{" "}
          {count(report.found.queries, "query example")}.</> : error ? "It could not be read." : "Reading the file…"}</small></span>
      <Button size="small" disabled={importing} onClick={onReset}>Choose another file</Button>
    </Card>
    {busy && <p className="muted import-stage" role="status">{stage || (importing ? "Importing" : "Checking the file")}…</p>}
    {error && <Alert tone="danger">{error}</Alert>}
    {report && <>
      {reading && <Alert tone="draft" role="status">The source's schema is being read for the first time: {report.source.done.toLocaleString()} of{" "}
        {report.source.total ? report.source.total.toLocaleString() : "its"} tables so far. The check goes on by itself when that is done.</Alert>}
      {report.needs.length > 0 && <Columns {...props} />}
      {report.matched && <Findings report={report} />}
      {report.scopes && <ScopeChoice {...props} busy={importing} />}
      {report.plan && <>
        <PublishChoice {...props} busy={importing} />
        <FillChoice {...props} busy={importing} />
        <Outcome {...props} />
      </>}
      {!report.plan && report.blocked && !reading && !report.needs.length && <Alert tone="danger">{report.blocked}</Alert>}
      {!report.needs.length && <Columns {...props} />}
    </>}
  </div>;
}
