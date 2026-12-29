# Knowledge Studio

## Author from a query or a catalog object

Open **Assistant** in the header to discuss a business question before writing
SQL. The panel follows the query you’re editing, the source query you choose
from a finding and the object you open. **Close** returns the available space
to the editor. Reopen **Assistant** to continue the same conversation in that tab.

Choose **Knowledge Studio → Add queries**. Paste SQL, load a sample or saved query, or
upload a batch. A batch is a CSV with the columns `query`, `label` and `description`
(the business question) and an optional `ai_context`, a JSON list with the same keys,
or a single `.sql` file; the page shows the format and offers a template. Each query
card also takes a label and AI context, which fill the verified query's label and
agent instructions without replacing what someone already wrote. **Preview rows** runs the query on the configured source. A leading
SQL comment fills the business question, and the first question supplies a default
session name. **Inspect SQL evidence** links highlighted SQL to fields, relationships
and proposed edits. **Compare variants** compares queries that answer the same question.

**Analyze queries** saves the inputs and opens a modeling session. Under **Findings**,
open a definition to see its form and follow its related objects. **Return to findings**
restores the selected row, filters and checked findings, including after a reload.
Opening a proposal is read-only until you choose **Create in change set** or save
your edits. Alternatively, check findings and choose **Stage selected**. Studio
includes their required dependencies. To author an object directly, choose
**Knowledge Studio → Create object**. Both paths use the change set selected in
the header. The first save creates one when the header shows the published catalog.

For an example on the producer licensing source, paste this as a single query.

```sql
-- Fetch terminated license counts
select count(AGENT_AGENCY_LIC_ID_C) from dbo.PRODUCER_LICENSES
where LIC_STATUS_C in ('7011')
```

The metric counts each matching row whose license ID is present, including repeated
IDs. Its filter uses the text literal `7011` and applies to that metric. Open the
metric, follow its counted field or filter, then return and stage the reference
query. The validation report compares the compiled count with the original SQL
on the same source snapshot. The isolated fixture returns **2** from three
matching rows, two with the same ID and one with a null ID.

Existing sessions retain their review history and change sets. **Reopen inputs in
selected change set** starts a new session from their immutable SQL. Editing a
governed query's SQL or dialect also registers a new input for analysis.

The deployment profile is the workspace and source authorization boundary.
The application currently trusts persona headers and has one source per
profile. A trusted identity gateway and isolated deployment/database principal
per tenant are necessary for an enterprise installation. Domain selection
organizes a workspace and does not authorize access to a different tenant.
The design handoffs describe additional adapters and policy integrations.
This implementation keeps the existing adapter, provider and planner boundaries.

## Run the two-query example

From the repository root, use Python 3.14 or newer and Node with npm.

```bash
uv sync --frozen
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build
uv run python samples/producer_licensing/studio_demo.py
```

Open **Knowledge Studio** at `http://127.0.0.1:8000/#/studio`. Choose **Add queries**, upload
[samples/producer_licensing/studio_queries.json](../samples/producer_licensing/studio_queries.json),
then choose **Analyze queries**. The harness creates a separate SQLite source
and catalog in a temporary directory. Pass `--directory /path/to/demo` to keep
them across restarts. The existing licensing walkthrough has a different
physical schema and remains available under its usual profile.

The example contains a count query and the LOA joins with an explicit
detail projection. The question behind the second came as a FROM/JOIN
fragment. The example selects producer ID, LOA code and classification so
the validation has a defined result shape. A standalone FROM fragment stays
available as evidence until its projection is given.

Under **Findings**, select the reference queries and choose **Stage selected**.
Use the business-owner persona in **Review**. Confirm metric-specific grain,
keep the observed status scope, preserve lookup multiplicity and choose
**Require a caller input** for the producer ID. A reviewer runs **Validate**,
inspects the semantic diff under **Publish**, approves that revision and
publishes it. **Ask** accepts the original questions. A recipe with
required inputs shows a bound-input form. To exercise grouping, expand the
counting-grain decision and select a counting field before validation.

| Synthetic reference | Observed behavior |
| --- | --- |
| Active agent license count | Both original and compiled queries return **2**. The three records include two identical counting tuples with different license IDs and audit fields. The other tuple differs in raw status. Null dates survive deduplication. Extra Agent and Agency key rows leave the count unchanged. |
| License and LOA details | Both implementations return the complete **15-row multiset**. The fixture includes two qualifying Agent keys, duplicate matching classifications, an Agency match and an unmapped kind. The lookup uses LOA code, jurisdiction and the ordered CASE mapping. The product-line condition remains in WHERE. |

The SQLite tests also exercise different jurisdictions, missing matches,
different participating dates, an empty result, unapproved dimensions,
row limits and schema drift. Outcomes on this synthetic source establish the
specified edge behavior. Business-owner review and source-specific validation
remain separate evidence.

## Workflow and storage

The session moves from draft through analyzing, awaiting review, validating,
ready, approved and published. Failed, paused and repair-required sessions
can be resumed. Cancel closes its current draft. Four bounded workers parse
and interpret independent items. Each completed item is checkpointed with its
artifact hash. A run token prevents an interrupted worker from writing into a
later revision. A worker interrupted by a process restart can be paused from
**Queries** and resumed. In-flight source reads and provider requests are
bounded by their adapter deadlines. Cancellation revokes their ability to
commit results.

SQLGlot retains the original statement tree, source offsets, parser version,
scope parentage, resolved names and output projections. Qualified copies
serve name resolution. Lowering (`studio/modeling.py`) builds catalog objects
on a separate draft. Unsupported lowering discards its partial objects. Query modes
are fully modeled, verified SQL-backed, and evidence only. Source grants and
the execution admission policy apply to both executable modes.

A typed query reaches the datasets one relationship from its home, and a
relationship matches two datasets. A join whose key comes from several tables
(`ON b.code = c.code AND a.state = c.state`), or from a joined table, is
therefore told from the table that holds one row of each of the others. Each of
them must be reached in at most three steps, every step matched on the declared
primary or unique key of the table it reaches. That table becomes the home of
the typed query and gains a lookup field for each of the others' parts of the
key, so the join is one relationship away. A part of the key that is calculated
from one table (`c.type = CASE WHEN k.kind = '1001' THEN 'Agent' ... END`)
becomes a calculated field of that table's dataset, which the home looks up the
same way. Each new field is a finding of its own, and staging the query brings
the changed datasets and the relationships with it.

The query stays verified SQL-backed, and its limitation says why, when:

- no such key is declared (the limitation names the keys to declare, after
  which analysis models the join);
- the table in FROM is left-joined to the one that would take its place;
- a column is shown twice, or no column of the new home is shown;
- a column is shown from a dataset more than one relationship from the home,
  which a lookup field of the home would show instead;
- an inner join to such a dataset only drops rows, with no inner join keyed by
  a value read from it;
- the calculated part of the key reads a table joined with LEFT JOIN, where
  SQL computes the value even for a row with no match;
- the select list has `*` or a CASE.

A match on several columns raises the decision about repeated lookup matches as
before. Validation compares the compiled columns with the reviewed SQL's by
table column, because the typed query lists its home's columns first.

Inference uses the injected JSON-capable ChatModel. A tool-free request receives
the submitted question, SQL, verified schema, proposed bindings, domain-scoped
catalog context, earlier decisions and any submitted documentation. Its output
must match the observation schema and cite real AST ordinals and assets.
Of each table the query reads, the schema sent holds the columns the query names
and the key and foreign key columns, with the other columns by name, or only
their count when the tables together pass `inference.METADATA_BYTES` (16 KB).
The proposed bindings are sent the same way. Every contract keeps its key, which
is what a reply cites. A dataset holds its key fields, the fields that are
contracts themselves and the fields over the columns the query names, with the
other fields by name, or only their count when the contracts together pass
`inference.CONTRACT_BYTES` (16 KB); past that the largest contracts are
shortened to their name, label and what they bind.
Invalid responses produce an inference-failure status. Source data
rows and expected test results stay outside this prompt. With generation off,
the workflow produces deterministic findings and human decisions.

Reconciliation compares executable definitions and source bindings before
suggesting meaning. The same relationship can back a join and an EXISTS.
CASE mappings can explain a raw literal used by another query. Competing
code sets and interpretations generate decisions. Similar catalog hits can
be chosen by a reviewer. A shared concept can bind several datasets. Direct
observations, schema checks, profiling, inference, review, result comparison
and conflicts have independent evidence fields. Review can assign or defer
a decision. Either keeps atomic publication pending.

Studio writes ordinary catalog objects (see the
[package guide](../packages/ihub-semantic/README.md#object-model)):

| Object | What Studio produces |
| --- | --- |
| Dataset, field, value mapping | Existing objects and identifiers. Physical fields use introspection. A CASE mapping becomes a value mapping. |
| Relationship | One per join or EXISTS, keyed by its column pairs and reused across queries. Studio creates it as `many_to_many` until profiling or review confirms the cardinality. |
| Metric | `COUNT(column)` becomes `COUNT(dataset.field) FILTER (WHERE ...)` over its dataset. `COUNT(*)` over a single-table `SELECT DISTINCT` becomes a distinct dataset of the tuples plus a `COUNT(*)` metric; an outer `WHERE EXISTS` becomes a relationship the query uses to keep matching rows. Names describe what is counted. |
| Concept | A reviewed business concept or property with explicit bindings. |
| VerifiedQuery | One per reviewed query. The submitted SQL runs as written, apart from approved literal inputs, which become `:name` parameters with the reviewed value as default. When lowering succeeds, `semantic_query` holds the typed equivalent. Validation checks it against the reference result, and consumption uses it for approved grouping. `artifact`, `sql`, `dialect`, `connection` and `parameters` cannot be edited in the object editor. Evidence-only queries keep `status: evidence` and never execute. |

Datasets are the only tabular objects, and each reads one table or view. When
agents should filter the rows of a multi-table query their own way, rather than
only supplying its declared parameters, publish the SQL as a database view and
add a dataset over it; until then it answers as a verified query. CTE, UNION,
window and complex-join findings say so.

A release receipt covers what a verified query computes: its SQL, wordings,
scope, parameters and each dependency's definition. Its label, description and
AI context, and the AI context of the datasets and fields it reads, are outside
the receipt, so editing them keeps the approval.

Knowledge Studio is where reviewed SQL becomes knowledge. Objects that already exist
are also edited where they are listed: a dataset on its own page, and metrics,
relationships, value mappings and verified queries in the panel of their list page.
A value mapping is quickest to make from a field's values, on the dataset's **Fields**
tab.

Catalog migration converts sessions published before this format. Rules become
metrics, relationships or field references, reference queries become verified
queries, and release receipts that matched before are signed again. Format 4
turns a base query over one table into a dataset of the same name and any other
into a draft verified query; run `catalog migrate --dry-run` to read the report
first.

Startup applies idempotent `CREATE TABLE IF NOT EXISTS` migrations in
`store.init`. New tables are `studio_sessions`, `studio_artifacts`,
`studio_items`, `studio_expectations`, `studio_holdouts`, `studio_changesets`, `studio_events`,
`studio_releases`, `studio_selections` and `studio_selected_proposals`. Existing catalog rows require no rewrite. The original
SQL is content-addressed by connection, dialect and exact text. Draft objects
are ordinary catalog proposals. The session stores its selected roots, candidates
and generated changes. Staging checks the session revision and draft fingerprint in
one write transaction. Reanalysis merges the generated differences with hand edits.
A reviewer approves the session's proposals. Other pending proposals and outstanding
change requests in the shared change set require ordinary review. All contributing
sessions must approve the same draft before publication.

Validation rebinds the source, checks shared contracts and catalog regression
cases, profiles relevant data and compiles the reviewed definitions. Of the
catalog's data checks and tests it runs those the draft affects, reusing kept
results (`checks.affected`), within `CATALOG_CHECK_BUDGET_S`; checks that do not
finish keep the draft from passing until it is validated again. Reference
and compiled executions share a SQLite read transaction or SQL Server SNAPSHOT
isolation. On SQL Server the reviewed native T-SQL keeps its original expressions,
comments and bindings. The adapter qualifies physical table names against the
configured schema. A report identifies reference and engine dialects when
validation uses a translated query. The comparison checks columns and typed rows, retains duplicates,
and respects an explicit output order. Each statement has the source's statement
limit and the whole comparison `CATALOG_CHECK_BUDGET_S`; a comparison that runs
past either is inconclusive, not failed. Oversized results, unavailable snapshots
and failed source reads block equivalence approval. Optional
business expectations are compared independently against the reference.
Profile counts describe the visible source at the recorded time.

A metric can be grouped on one explicitly approved raw counting field. Each
approved grouping gets its own complete reference comparison. Both the API and
compiler reject unsupported dimensions. User-adjustable values are limited to
reviewed equality filters. SQL-backed parameters use recorded literal spans
and DBAPI bindings. Eligibility constants retain their original SQL types.

Approval covers the change set, proposal decisions, business decisions, report
and catalog baseline. Publication checks the source fingerprint again and
commits catalog history and execution receipts in one SQLite writer transaction.
A concurrent catalog update returns HTTP 409. Analyze again to reconcile.
A reuse-only import records its review against the existing version. Published
query documents use the existing hybrid ranker and lexical fallback. Validation
prepares a content-addressed query search collection when embeddings are
available. Consumption checks the approved question, inputs, definition,
dependency and source fingerprints before reading the source. Revert through
the existing version-to-change-set workflow. Receipts cover the specific
approved content and cannot authorize later edits.
The existing catalog retirement status also applies to a Studio recipe.
Reimporting the same retired query preserves it as evidence. The inspector
compares a published session with its own base revision and retains the
reviewed diff when the catalog moves forward.

## HTTP contracts

The interactive FastAPI schema is available at `/docs`. Studio endpoints
use the existing server identity. Authors read draft material. Developers
and reviewers import and run analysis or validation. Business owners and
reviewers resolve meaning. Reviewers approve and publish.

| Route under `/api/studio` | Contract |
| --- | --- |
| `GET /` (also `GET /api/studio`) | Published counts, configured connection and persisted session summaries, optionally restricted by domain. |
| `POST /preview` | Multipart CSV (`query`, `label`, `description`, optional `ai_context`; `sql` and `question` accepted), JSON or SQL, up to 2 MB and 64 queries. Returns editable rows before registration; a CSV missing a required column is rejected by name. |
| `GET /template.csv` | The CSV template. |
| `POST /sessions` | Title, domain, request key, and 1–64 query records. The UI sends `staging: "selective"` and optionally `cs_id`. Historical clients can retain automatic staging. Repeating the same import key and payload returns the same session. |
| `GET /sessions/{id}` | Current revision, state, progress, decisions, findings, validation, approval and change set. |
| `POST /sessions/{id}/queries` | Append records with the current revision. Duplicate SQL artifacts accumulate distinct question formulations. |
| `POST /sessions/{id}/stage` | Supply `revision`, `draft_revision` and a list of finding `refs`. Supply `after` with one object to edit and stage it with dependencies in one transaction. |
| `GET /sessions/{id}/model` | Read the draft with unstaged candidates for the object forms. |
| `GET /sessions/{id}/queries/{artifact}` | Immutable SQL, scoped AST, verified source snapshot, observations and optional expected results. |
| `POST /sessions/{id}/analyze`, `/validate` | Supply `{"revision": n}`. HTTP 202 reserves a worker and returns its checkpoint. |
| `GET /sessions/{id}/events`, `/events/stream` | Ordered event records with an `after` cursor. The SSE endpoint supports Last-Event-ID. |
| `POST /sessions/{id}/decisions/{decision}` | Current revision, a choice from that decision, optional note and explicitly approved grain dimensions. Corrections and assignments require notes. |
| `POST /sessions/{id}/control/pause`, `/control/cancel` | Stop further checkpoint writes for the current run. Analyze resumes a paused session. |
| `POST /sessions/{id}/approve`, `/publish` | Exact revision and reviewer identity. A publication retry returns the committed revision. The ordinary change-set publish endpoint also enforces Studio ownership. |
| `GET /inbox`, `/library`, `/object` | Paged decision inbox, catalog search scoped by optional `cs_id` and object detail with upstream/downstream references, changes, validation and history. |

A query import record includes `question`, `sql`, `connection` and `dialect`, and
optionally `label`, `description` and `ai_context` (the last filled value wins).
JSON records can additionally include business-supplied expected results, for
example `"expected": {"columns":["total"],"rows":[[2]],"ordered":false}` for
a query with a result column named `total`. An optional `holdouts` array
accepts objects with a separate `question` and an expected routing disposition
of `select` or `clarify`. Validation exercises the production recipe selector
after review; a question that only gets suggestions counts as `clarify`. The inference prompt excludes these cases. Register an expected result with
its original column names. Its rows and the SQL artifact remain immutable
within the session. `POST /api/ask` also accepts a dictionary of reviewed
`parameters` and an optional approved `dimension`. An exact approved wording runs
its verified query; a close one returns `suggestions`, which run with
`verified_query` or are declined with `route: "catalog"`. In a change set,
developers and reviewers can run draft verified queries, which answer as planner
`draft_recipe` with `approved: false`.

## User interface and operations

The landing page shows published counts, continued work and review attention.
The importer previews batches and can reopen registered queries. Session URLs
restore any of the Queries, Findings, Review, Validate and Publish stages.
The shared object inspector exposes evidence, source schema, structured
definitions, dependencies, SQL variants and review history on demand. The
dependency inspector has a keyboard-accessible list and a React Flow diagram.
Both support direction, name, type and layer filters. Expand a neighboring
definition in the diagram to inspect a second level or open its detail page.
The inspector pages neighborhoods with more than eight direct references. The
query library and decision inbox paginate. Sources, dataset diagrams,
Ask and catalog history link to their existing workspaces.

SQLite catalog data includes submitted SQL literals, documentation, business
decisions and expected results. Apply deployment access controls, encryption,
backup and retention policies to this directory. The app defaults to its
historical persona mode for local development. For managed access configure
`CATALOG_IDENTITY_MODE=trusted_proxy` and a server-side `CATALOG_GATEWAY_KEY`.
The authenticating gateway must remove inbound identity and gateway-key
headers, inject the verified X-User and X-Role and supply X-Catalog-Gateway-Key
on each API request over a protected connection. The UI disables persona
switching in this mode. The source account must have the appropriate read-only,
row and column grants. A deployment shares one source principal. Use an
isolated workspace and appropriately restricted principal per authorization
boundary.

The existing telemetry service receives workflow and query spans. Provider
calls use its existing token and content-capture controls. Durable event
records correlate session revisions, query artifacts, decisions and catalog
versions. Query detail reports inference status and token usage. No external
tracing service is required.

## Verification and delivery boundaries

```bash
uv run tools/check.py
uv run python -m ihub_semantic.evaluate
npm --prefix apps/catalog/ui run build
npm --prefix apps/catalog/ui exec -- playwright install chromium
npm --prefix apps/catalog/ui run test:studio
```

The browser suite starts its own disposable source and catalog. It covers
upload, recovery from a failed analysis request, session restoration, targeted
decisions, grouping approval, reference comparison, final approval, publication,
dependency navigation and answering. A separate case pastes the terminated-license
query, previews its scalar result, opens a field, edits a proposed value set,
reuses a hand-created filter, reloads the metric editor and returns to the original
finding. It verifies that ordinary proposals still require review before publication.
The suite runs an axe scan on
the landing page and checks mobile overflow.

The declarative compiler covers raw projections, scalar literal filters,
ordered string CASE mappings, conjunctive inner/left matches, filtered non-null
column counts and distinct-tuple counts with related-record eligibility. Other admitted read-only constructs
can use exact, reviewed SQL-backed recipes. Unknown functions, out-of-scope or
ambiguous bindings, unsupported inputs and write statements remain evidence.
Unmapped CASE values return NULL. Numeric decimal tolerances, arbitrary metric
composition, temporal joins and cross-source execution require additional
contracts. Imported metrics do not establish business entity identity.

Changesets publish atomically. The builder proposes creation, updates, reuse
and dependency changes. Human review can unify inferred concepts or bind
them to approved definitions. Catalog-wide merging and deprecation campaigns
across existing approved objects require a separate governance workflow.
Validation failures return to the author for a bounded retry or correction.
The application uses in-process workers with durable checkpoints and explicit
resume. Recovery across a fleet, partitioned publication, richer identity
policies, scheduled holdout evaluation across sources, background schema-change
monitoring and scheduled revalidation are follow-on work.
### Delivery verification

For the unified Studio workflow, the terminated-license query was exercised in Chromium
against Azure SQL and a disposable copy of a catalog with existing draft edits.
The source preview, compiled result in a SQL Server snapshot and published recipe
answer all returned the same count. A configured model supplied reviewed observations.
Automated coverage includes invalid model citations, stale writes and two Studio
sessions contributing to one change set.

#### Initial two-query release

The workspace check at code revision `39d4ac6` passed the lockfile, Ruff,
import contracts and isolated package checks. The combined suite reported
194 passed and 2 skipped. The skipped integrations require dedicated Azure
SQL test databases. The run emitted one Starlette test-client deprecation
warning. All five bundled modeling evaluations passed.

The TypeScript and Vite production build succeeded. Both Chromium tests passed,
including the two-query publication and answering flow and recovery of a saved
import. The landing-page axe scan reported zero violations in its tested scope.
The source comparisons used the synthetic SQLite fixture. Structured inference
was exercised with controlled provider responses. Live model quality, SQL
Server execution plans, snapshot availability and deployed gateway permissions
require verification in the target environment.
