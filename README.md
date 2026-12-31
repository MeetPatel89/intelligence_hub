# Intelligence Hub

Intelligence Hub is a Python 3.14+ workspace of independently installable model, storage, retrieval and catalog packages. The catalog application has two sample profiles and a default **blank** Azure SQL workspace for building your own catalog through the UI. The **ClinVar** profile models public human genetics records and runs on SQLite or Azure SQL. The **licensing** profile runs the original synthetic producer-licensing walkthrough on SQLite. Authoring history is stored in a local catalog. [UI and authoring design](docs/semantic_catalog_ui_and_authoring_design.md) · [Agentic app design](docs/agentic_app_design_handoff.md)

The [developer onboarding guide](docs/workspace.md) covers the packages, runtime flow, configuration, tests and wheel builds.

## Start the application locally

Prerequisites: Python 3.14 or newer, `uv`, and Node.js with npm. The checkout names the versions the image is built with (`.python-version`, `.nvmrc`): uv installs that Python by itself, and `nvm install` that Node.js, version 26. Node.js 20 and newer build the UI too. On Debian and Ubuntu, Node.js 26 needs the system library `libatomic1` (`sudo apt-get install libatomic1`).
Run the following commands from the repository root (the directory containing this README and `uv.lock`).

### First-time setup and start

```bash
# Install Python dependencies.
uv sync --frozen

# Install frontend dependencies and build the UI.
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build

# Start the public-data walkthrough.
CATALOG_PROFILE=clinvar CATALOG_SOURCE=sqlite uv run catalog serve
```

Open **http://127.0.0.1:8000** in your browser. This single server serves both the built UI and the API.
SQLite creates the sample tables and local catalog on first startup using the bundled data. The walkthrough works offline. Stop the server with **Ctrl+C**.

The standard app installation includes the Python dependencies for Azure SQL
and Entra authentication, including `azure-identity` and `pyodbc`. Plain
`uv sync --frozen` retains them. Use `uv sync --frozen --all-packages --all-extras`
to include every workspace integration.
[Dependency selection](docs/workspace.md#choose-dependencies-when-syncing)

### Start again after setup

From the repository root, choose the profile you want to open.

```bash
CATALOG_PROFILE=clinvar CATALOG_SOURCE=sqlite uv run catalog serve    # Public ClinVar sample
CATALOG_PROFILE=licensing CATALOG_SOURCE=sqlite uv run catalog serve  # Synthetic licensing walkthrough
```

After changing frontend code, run `npm run build` inside `apps/catalog/ui/` again and restart the server.

### Or run it in a container

With Docker or Podman and nothing else installed, from the repository root:

```bash
docker compose up        # or: podman compose up
```

Open **http://127.0.0.1:8080**. This builds the image from the checkout and starts the synthetic licensing walkthrough, offline, with its catalog kept in a volume. On a machine that reaches registries and package indexes only through the proxies of a private network, say where they are in `.env.build` and build with `uv run tools/image.py` first: see [Where a build fetches from](docs/workspace.md#where-a-build-fetches-from). Stop it with **Ctrl+C**; `docker compose down -v` also forgets the catalog. The port is published to this machine only, because the walkthrough lets any visitor pick a role.
[Container image, sample and checks](docs/workspace.md#container-image)

## Start a catalog from a data dictionary

A team can start from a file it already has instead of modelling by hand: a
**data dictionary**, a CSV, Excel or JSON file with one row for each table and
column that gives its business name and description. The app reads the file,
finds its tables in the source, shows what importing it would do, and
publishes domains, datasets, fields and relationships in one step. Everything
published this way is marked **unreviewed** until a person confirms it, and
every page and answer that uses it says so.

```bash
uv run python samples/producer_licensing/dictionary_demo.py
```

This starts a disposable workspace on the seven producer tables with an empty
catalog. Open the page it prints, choose
[`samples/producer_licensing/data_dictionary.csv`](samples/producer_licensing/data_dictionary.csv),
read the check, and choose **Import and publish**. Then ask "Show licenses" in
*Ask*: the answer lists licenses under a notice that names the
definitions it used and says nobody has reviewed them. Open **Datasets →
Licenses** to mark the dataset or some of its fields reviewed.

In your own workspace the page is **Data dictionary** in the sidebar, and
**Home** leads with it while the catalog is empty. It offers a filled
template in each format; `uv run catalog dictionary check my-file.xlsx`
shows the same check in a terminal. [What the file may hold, the two choices
at the check, the unreviewed mark, and having a model fill the
gaps](apps/catalog/README.md#start-from-a-data-dictionary)

With no file at all, tick the tables in **Technical catalog** and choose
**Create N datasets**: the same check, the same two choices and the same
unreviewed mark, with every name taken from the source and, when a chat model
is configured, a model writing the labels and descriptions afterwards.

## Ask with an agent your team keeps in Git

Teams keep agents and skills for GitHub Copilot in their repositories. The app
reads those files and answers a question about a published metric or dataset
with them. The chat model chooses which definitions to read next. The app
decides what it may read, links each statement to the definitions it cites, and
lists what nobody has explained yet.

```bash
uv run python samples/producer_licensing/investigation_demo.py
```

This starts the licensing sample, with a folder in the place of a repository on
GitHub. [Try it in five minutes](apps/catalog/README.md#try-it-in-five-minutes-without-a-github-server) ·
[Set it up for your repositories](apps/catalog/README.md#agents-and-skills-from-git) ·
[How it works, and what was decided](docs/investigations.md)

## Producer licensing reference fixture

The seven-table producer fixture is synthetic licensing data for a `dbo` schema on SQL Server or Azure SQL. It includes loadable SQL, per-table CSVs and 17 agent evaluation questions with expected counts. The baseline covers 1,100 producer keys across eight jurisdictions. Use its dedicated SQL script to load an empty test copy of the seven tables. [Load instructions, data and evaluation examples](samples/producer_licensing/README.md)

## Build your own catalog on Azure SQL

The `blank` profile connects Knowledge Studio and Technical catalog to an existing Azure SQL database and starts with an empty semantic catalog. Copy `.env.example` to `.env`, fill in the server, database and Entra tenant, then sign in with MFA and check the connection.

An unset, empty or whitespace-only `CATALOG_PROFILE` also selects `blank`. This workspace defaults to `CATALOG_SOURCE=azure-sql` when the source is unset. Create your semantic objects through Technical catalog and Knowledge Studio. Demo content is loaded only when you explicitly select a demo profile.

```bash
uv sync --package catalog-app --extra azure-sql
uv run --package catalog-app --extra azure-sql catalog login
uv run --package catalog-app --extra azure-sql catalog check-source
uv run --package catalog-app --extra azure-sql catalog serve
```

For a remote terminal, use `login --device-code` and complete the Microsoft sign-in in your browser. The backend reads connection settings from `.env` and obtains access tokens through the Azure CLI session. Build the frontend using the setup commands above. [Connection setup, MFA behavior and detailed UI authoring walkthrough](docs/azure_sql_workspace.md)

## Public ClinVar sample

The bundle contains six CFTR and PAH variants from NCBI's October 2026 archive. It includes each selected variant's current germline aggregate records (RCVs), their reported conditions and their germline submissions (SCVs). The data retains source spelling, accession versions and submitter names. The sample is for exploring catalog and query behavior. [Snapshot and checksums](packages/ihub-semantic/src/ihub_semantic/assets/clinvar/manifest.json) · [NCBI ClinVar downloads](https://www.ncbi.nlm.nih.gov/clinvar/docs/downloads/)

| Table | Rows | What one row represents |
| --- | ---: | --- |
| `variants` | 6 | A Variation ID and its versioned VCV record |
| `conditions` | 15 | A reported condition, keyed by its MedGen ID or ClinVar trait ID |
| `interpretations` | 31 | An aggregate RCV for one variant and its reported condition set |
| `interpretation_conditions` | 36 | An RCV–condition pair, keyed by `(rcv_accession, condition_id)` |
| `submissions` | 133 | A versioned SCV linked to its parent RCV |

In **Ask**, run **Which variants have conflicting classifications for cystic fibrosis?** The condition and classification must belong to the same RCV. Variation ID `35839` appears once. In **Knowledge Studio → Add queries → Compare variants**, compare the first two samples to see the nine submissions behind that result. The third sample shows four conditions listed together on RCV000763150. The catalog joins the existing tables to expose an interpretation-by-condition dataset for these questions.

**Show P/LP interpretations** matches three source literals and returns 19 RCVs. **Show Likely pathogenic interpretations** matches that specific source literal and returns three. **Show one-star interpretations** matches two aggregate review statuses and returns 15 RCVs. **Show one-star submissions** uses the submission vocabulary and returns 100 SCVs. These counts apply to this snapshot. [NCBI review status definitions](https://www.ncbi.nlm.nih.gov/clinvar/docs/review_status/)

The CSVs are ready to use. To reproduce them from the original ~6.1 GB archive, download the pinned file and run the extractor. It verifies the publisher's MD5 before reading the XML and emits deterministic CSVs plus a SHA-256 manifest. [Pinned NCBI release](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/xml/RCV_release/ClinVarRCVRelease_2026-10.xml.gz) · [Rebuild script](samples/clinvar/rebuild.py) · [NCBI data use policies](https://www.ncbi.nlm.nih.gov/home/about/policies/)

```bash
uv run python samples/clinvar/rebuild.py /path/to/ClinVarRCVRelease_2026-10.xml.gz --output /tmp/clinvar-rebuilt
```

### Load and serve on Azure SQL

Install Microsoft ODBC Driver 18 for SQL Server on the host running the loader or app. The app installation supplies the Python driver and Entra libraries. Point both connection strings at the same database. The loader and the running application use separate database users. [ODBC installation](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server) · [Microsoft Entra authentication](https://learn.microsoft.com/en-us/sql/connect/odbc/using-azure-active-directory)

An administrator can create the dedicated schema and grant these permissions to existing database users. Substitute your loader and reader user names.

```sql
CREATE SCHEMA clinvar_sample AUTHORIZATION dbo;
GO
GRANT CREATE TABLE TO [catalog_loader];
GRANT ALTER, SELECT, INSERT, REFERENCES ON SCHEMA::clinvar_sample TO [catalog_loader];
GRANT SELECT, VIEW DEFINITION ON SCHEMA::clinvar_sample TO [catalog_reader];
```

The reader needs no other permission. `VIEW DEFINITION` lets it see how the schema is defined, such as the text of a computed column or an index's filter, and gives no access to rows.

Set `CATALOG_LOAD_DSN` in the loader's environment and `CATALOG_SOURCE_DSN` in the app's environment. Both accept a full ODBC connection string. For example, an Azure host with its own system-assigned managed identity can use the following template with its server and database names. The app can also sign in by itself, with no credential in a connection string: `CATALOG_AZURE_AUTH=managed-identity` on an Azure resource, or `service-principal` elsewhere. [Sign in as the app itself](docs/azure_sql_workspace.md#sign-in-as-the-app-itself-a-service-principal-or-a-managed-identity)

```text
Driver={ODBC Driver 18 for SQL Server};Server=tcp:<server>.database.windows.net,1433;Database=<database>;Authentication=ActiveDirectoryMsi;Encrypt=yes;TrustServerCertificate=no
```

```bash
export CATALOG_PROFILE=clinvar CATALOG_SOURCE=azure-sql
# In the loader environment, with CATALOG_LOAD_DSN set
uv run --package catalog-app --extra azure-sql catalog load-sample
# In the app environment, with CATALOG_SOURCE_DSN set
uv run --package catalog-app --extra azure-sql catalog serve
```

`load-sample` creates and fills the five tables in a single transaction. A second run verifies the schema, keys and row contents and reports `verified`. Partial tables or conflicting data stop the load. App startup and reset use the reader to verify the snapshot. Authoring changes stay in `data/clinvar/catalog.db`. The local SQLite source lives at `data/clinvar/clinvar_source.db`. The licensing profile uses the original `data/catalog.db` and `data/demo_source.db` paths. Set `CATALOG_DATA_DIR` to choose a different base directory.

### Adding another SQL vendor

Implement `SqlSource` and register the vendor in `active_source()`. The adapter supplies the SQLAlchemy engines, SQLGlot dialect, schema, parameter marker, read timeout and transaction lock. The fixture definition, CSV importer, discovery, business model and query workflows are shared. The SQLite and Azure SQL implementations are working examples for a future PostgreSQL adapter. [Source adapters](packages/ihub-semantic/src/ihub_semantic/sources.py) · [Schema and loader](packages/ihub-semantic/src/ihub_semantic/clinvar_fixture.py)

The cross-vendor test exercises the CLI, HTTP API, example questions, workbench and query limits. It runs on SQLite by default. To include SQL Server or Azure SQL, supply `CATALOG_TEST_LOAD_DSN` and `CATALOG_TEST_SOURCE_DSN` for a dedicated integration database, then run the following command.

```bash
uv run --all-packages --all-extras pytest apps/catalog/tests/test_clinvar.py
```

## Development

### Development with hot reload

After installing dependencies with the setup commands above, run these in two terminals.

Terminal 1, from the repository root (API on port 8000):

```bash
uv run catalog serve --reload
```

Terminal 2, from the repository root (React UI on port 5173):

```bash
cd apps/catalog/ui
npm run dev
```

Open **http://localhost:5173** for frontend development. Vite forwards `/api` requests to the API on port 8000.

### Reset the demo and run tests

To discard the active profile's local catalog edits, stop the server and start it with `--reset`. Set `CATALOG_PROFILE=clinvar` for the public sample. The catalog, runs and conversations of your own workspace are first copied beside themselves as `<name>.before-reset-<UTC time>.bak` (the newest three are kept). When `CATALOG_STORE` names a PostgreSQL or Azure SQL database, a reset empties the tables of that shared store for everyone who uses it, so it must name the schema: `catalog serve --reset --reset-store ihub`.

```bash
uv run catalog serve --reset
```

Run the complete Python check from the repository root. It checks imports, tests each distribution in isolation and runs the full suite.

```bash
uv run tools/check.py
```

### Startup troubleshooting

- **The UI returns 404:** build it with `cd apps/catalog/ui`, `npm ci`, and `npm run build`, then return to the repository root
  and restart `uv run catalog serve`. The API mounts `apps/catalog/ui/dist` when it starts.
- **Port 8000 is already in use:** stop the existing app with Ctrl+C in its terminal before starting another copy.
- **The development UI cannot reach the API:** keep both development terminals running; Vite expects the API on port 8000.

### Optional LLM configuration

The catalog starts offline. To select a model, use its installed provider name
and deployment ID. A tool-capable chat model enables free-form authoring.
A JSON-capable model enables LLM planning in Ask. For a new OpenAI
integration, select `openai:<model>` to use the Responses API.

```bash
export IHUB_CHAT_MODEL=openai:your-chat-model
export OPENAI_API_KEY=...
# Optional for a gateway that serves Responses.
# export OPENAI_BASE_URL=https://your-gateway.example/v1
```

The default OpenAI API root is `https://api.openai.com/v1`. OpenAI generation
uses Responses, including requests configured through historical `LLM_*` settings.

| Generation selector | API | Endpoint relative to the API root |
| --- | --- | --- |
| `openai:<model>` | OpenAI Responses | `POST /responses` |
| `anthropic:<model>` | Anthropic Messages | `POST /messages` |
| `copilot:<model>` | GitHub Copilot, through its SDK | None: the Copilot sign-in of this machine |

Without access to a model API, a GitHub Copilot subscription is enough to try
the assistant and LLM planning. Sign in once with `copilot login`, start the
app, and choose **My GitHub Copilot** in the sidebar's footer: the dialog
lists the models of your subscription with their prices, and your requests
alone run on the one you pick. Copilot offers no embedding model, so pair it
with `IHUB_EMBEDDING_MODEL=fastembed:default`, a small model that runs inside
the app and sends no text anywhere, or with any other embedder. On a shared
server each person connects their own GitHub account instead.
[A person's own model](apps/catalog/README.md#a-persons-own-model)

For an OpenAI gateway, set its `OPENAI_BASE_URL` and `OPENAI_API_KEY` and
select `IHUB_CHAT_MODEL=openai:<model>`. The endpoint must serve Responses.
The historical combination of `LLM_MODEL` and `LLM_BASE_URL`, with optional
`LLM_API_KEY`, selects the same Responses provider. An explicit
`IHUB_CHAT_MODEL` takes priority. Chat
and embeddings can use different providers. Restart the server after changing
model configuration. [Catalog settings and migration](apps/catalog/README.md#model-selection-and-startup)

Responses uses application-owned history with `store: false`. During each
assistant tool loop, returned messages retain the complete output items,
including encrypted reasoning and function-call IDs. The planner requests a
JSON object through `text.format`. The neutral Python `ChatModel` and
`ChatRequest` contracts cover generation across the supported APIs.
[Provider behavior and continuation](packages/ihub-providers/README.md)

There is no login. The persona switcher in the header sends `X-User` / `X-Role` headers:
`a.patel` business owner, `j.doe` developer, `r.kim` reviewer, `m.chen` viewer (read-only).

## Assistant context, retrieval and evaluation

The assistant assembles the selected element, certification, draft proposals/questions, required dependencies,
element decisions, domain conventions, search candidates and conversation history in the design's priority order.
In **Knowledge Studio**, it also receives the SQL, dialect, question and active domain. Choose **Ask assistant**
on a finding to open the panel on its query, then ask for an explanation or ask it to stage a particular option
for review. It can inspect source tables and columns, parse the current SQL and propose the option with evidence
and a confirming role.
The assistant estimates each request in model tokens and reconciles it with the provider's reported usage.
Without a configured model window, the input allowance is 32,768 tokens. Recent conversation and required
definitions take priority over optional search results. Under pressure, the assistant can shorten earlier reads
and resume from saved proposal and question receipts. **What I looked at** shows the largest input, the usage
for each call, and total turn consumption. Editors can see domain usage on Home. Explain mode remains read-only.
[Deployment settings and workbench replay](docs/workspace.md#token-accounting-and-run-limits)

Catalog retrieval ranks business names, aliases, definitions, examples and discovered technical objects, scoped to
the active domain. It works offline. To combine lexical ranking with semantic
vectors using OpenAI, select an embedding model alongside the generation model.
It uses `POST /embeddings` at the configured `OPENAI_BASE_URL`.
[How retrieval works](docs/retrieval.md) follows a question through every stage of a search to the text the
model reads, and its notebooks show each stage for a question you ask, on a sample or on your catalog, published
or in a change set.

```bash
export IHUB_EMBEDDING_MODEL=openai:your-embedding-model
export OPENAI_API_KEY=...
```

Select another installed embedding plugin with `IHUB_EMBEDDING_MODEL=provider:model`.
For independent generation and embedding gateways, the catalog also supports
the historical embedding settings.

```bash
export EMBEDDING_MODEL=your-embedding-model
export EMBEDDING_BASE_URL=https://your-embedding-gateway.example/v1
export EMBEDDING_API_KEY=...
```

`EMBEDDING_BASE_URL` falls back to `LLM_BASE_URL`, and `EMBEDDING_API_KEY`
falls back to `LLM_API_KEY`. An explicit `IHUB_EMBEDDING_MODEL` takes
priority, with `OPENAI_*` settings overriding those legacy defaults for
the named OpenAI embedder. [Embedding settings and precedence](apps/catalog/README.md#model-selection-and-startup)

Vectors are stored in a disposable NumPy collection under each profile's `vectors/` directory. An endpoint
and model identify the collection, and each vector is keyed by the text it embeds. The server indexes the
catalog in the background from startup and after each change, so no request waits for indexing. A changed
draft definition adds one vector, and publishing embeds nothing new. Deleted objects disappear from results.
A provider failure yields lexical hits and a warning. Words are found in a word index that the app's store
keeps (an FTS5 file, or the full-text index of the PostgreSQL or Azure SQL database `CATALOG_STORE` names), built
the same way with or without embeddings. `catalog index status | rebuild | reset` manages both indexes from the
command line. Optional embeddings send catalog metadata to the configured endpoint.

Run the five synthetic modeling workflow checks (explain, onboarding, description drafting, correction plus a
regression example, and rejection memory) without changing the working catalog:

```bash
uv run python -m ihub_semantic.evaluate --output /tmp/catalog-evaluation.json
# Explicitly opt into the configured LLM for chat/interview/explain cases:
uv run python -m ihub_semantic.evaluate --llm --output /tmp/catalog-llm-evaluation.json
```

Each evaluation runs in a separate process with a temporary seeded database. A failed check returns a nonzero
exit code. Reports include individual assertions and prompt, tool and dataset fingerprints; these synthetic
fixtures are regression checks, not a measured production-quality benchmark. Fix mode still uses the deterministic
correction workflow. The input/expected-output/metadata layout follows the
[Langfuse dataset guidance](https://langfuse.com/academy/datasets); no Langfuse service is required.

Home's **Assistant review outcomes**, also available through `GET /api/assistant/metrics?domain=...`, shows acceptance,
pending work, rejection reasons and accepted proposals whose changed paths were edited in the draft before acceptance,
grouped by mode and proposal kind. Questions are counted as open, answered or closed without an answer. Only the
assigned role or a reviewer can close a non-blocking question, and its reason stays in the decision log.

Confirmed ID renames now carry certifications, decision history and current question/issue pointers when the change
set publishes. Historical traces and decision text retain their original evidence. Pure renames preserve valid
certifications; substantive edits still invalidate their affected aspects, and already-stale certifications stay stale.

## Licensing walkthrough (design sections 7.7 and 8)

1. **Find the mistake.** As `m.chen`, open *Ask* and run the first example question. Five licenses come back; three
   have no product line. Click *Report…* on step 4 and choose "Wrong rows included".
2. **Triage.** As `r.kim`, open *Issues* → *Draft fix with assistant*. It proposes a domain instruction to keep rows that have a match
   through the relationship (`related` with `exists: true`) plus a regression test.
3. **Review and publish.** Open the change set: business-language diff, YAML diff, impact (5 rows → 2). Accept and publish.
   The same question now returns 2 rows and the issue is resolved. As `m.chen`, Home says the report was fixed and in
   which version.
4. **Extract trusted SQL.** As `j.doe`, open *Knowledge Studio → Add queries*. Paste SQL or load a sample.
   Choose *Preview rows* to run it or *Inspect SQL evidence* to inspect individual expressions. Choose
   *Analyze queries* to produce findings. Open a proposed object, inspect its fields or change its definition,
   then use *Return to findings*. *Stage selected* writes the chosen findings and their dependencies to the
   selected draft. You can also start from *Knowledge Studio → Create object*.
5. **Compare variants.** *Knowledge Studio → Add queries → Compare variants → Compare*. The four licensing queries are compared on
   structure and on every producer/state in the data; the cases that tell them apart (no key row, both key rows) become
   counterexample tests for the semantics you pick.
6. **Onboard a table.** *Technical catalog* → `PRODUCER_APPOINTMENTS` → *Create draft dataset*. The dataset opens with the
   assistant beside it. Choose its interview suggestion to start; the interview routes business questions to the owner.
7. **Business owner.** As `a.patel`: answer questions on Home (an answer such as `A = Active, T = Terminated` becomes a
   value-set proposal), map the unmapped status `S` in *Values*, certify meanings field by field.
8. **Model as code.** A dataset's *Code* tab: edit YAML and save; it becomes proposals reviewed in business language.
   Change a field `id` and the review asks whether it is a rename and updates the references.
9. **Conflicts.** Edit the same attribute in two change sets and publish one: the other shows base / proposed / current
   and cannot be published until you choose. Within one change set, saves are first come, first served: a second
   save of a field someone changed since you opened it says who changed it and when, and offers **Reload**.
10. **Second domain and session overrides.** Switch the header domain to *Agent Contracting*. In *Ask*, use
    *For this session…* on a relationship step to change one answer without changing the model.

## Architecture

`apps/catalog` contains the FastAPI composition root, the CLI and the React UI.
`packages/ihub-semantic` owns authoring, validation, planning and execution.
The other library packages supply neutral contracts, provider adapters,
vector storage, telemetry and retrieval. [Package map and request walkthrough](docs/workspace.md)

What is worth carrying into the main project:

- **One edit pipeline.** `store.add_proposal` is the only way anything changes; UI, YAML, extraction and assistant all call it.
- **Apache Ossie objects** (`models.py`): datasets, fields, relationships and metrics use Ossie keys; catalog-only
  keys are plain extras, exported to strict Ossie as `nonportable_extensions` (`ossie.py`).
- **A typed contract, compiled deterministically** (`semantic_query.py`, `compiler.py`): the agent asks for rows,
  metrics or a verified query; the engine writes the SQL. Each step carries its text and the object that produced it.
- **Diff keyed by `name`** (`diff.py`) gives atomic, conflict-detectable changes and a three-way merge for uploads.
- **Business sentences from changes** (`describe.py`) so owners review developers' YAML without reading YAML.
- **Grain from cardinality** (`compiler.py`): a related-record filter becomes `EXISTS`, columns across a many-to-one
  relationship a `LEFT JOIN` that keeps the grain, and a fan-out across a one-to-many path is stated in the trace.
- **Corrections fix the model and add a test** (`assistant.draft_fix`, `runtime.impact`), never a prompt memory.
- **Extraction findings as options with evidence** (`extract.py`), including conflict detection against the published model.
- **Comparing by behaviour, not text** (`compare.py`): question inputs become columns, every variant runs for every input
  combination in the data, and the disagreements become tests.
- **Certification with dependency fingerprints** (`refs.py`): a certification records what it relied on, so it turns Stale
  when that changes instead of silently staying green.

## Conformance to the design doc

| Design section | In the prototype | Not implemented |
|---|---|---|
| 0 Single pipeline | Every channel (UI, YAML/upload, SQL evidence and Studio, assistant, answers, renames) → proposals → change set → validate → review → publish | — |
| 1 Principles | Consequence-first wording with mechanism alongside; technical detail behind toggles; issues and YAML errors link to the place they are fixed (line number + tab) | — |
| 2 Roles, certification, questions | Role guard (viewer read-only); certification per dataset, field, relationship and value set, per aspect; states Draft / Uncertified / Certified / Stale (a dependency changed) / Failing (check or verified example fails); role inbox; answers become proposals; confirmed published renames carry certifications and decisions while preserving staleness | — |
| 3 Screens | All nine screens, right panel (Assistant / Inspector with dependents), header search, change set selector, domain selector with a second seeded domain; review with approve / request changes; conflicts shown base / proposed / current with one-click resolution | — |
| 4 Model as code | YAML/JSON views for every object with live server checks, side-by-side review diffs, one-file-per-object tree with `catalog export/validate/diff/apply`, zip export/import with base version and three-way merge, tombstones, unknown-key rejection, JSON Schema, long SQL in `.sql` files, rename detection with reference updates, strict Apache Ossie export/import | Git as the system of record (commit the exported tree yourself) |
| 5 Reference query | SQL preview, linked spans and draft-aware findings, bulk safe options, COUNT evidence, saved queries per domain, CTE/UNION/window analysis, promotion to datasets or relationships, comparison with counterexample tests | Batch mode (many files / query history) |
| 6 Assistant | Required workbench and selection context, lexical and optional embedding retrieval, source discovery, extraction and proposal tools, read-only explanations, owner questions, review metrics, model-aware token accounting, synthetic evaluations | Production-derived evaluation cases |
| 7 Memory | Published model, verified examples as publish gates, decision log incl. rejections with "element changed since recorded" flags, conventions, correction loop with reporter notification, session overrides (never saved), one-click counterexample from a rejection | — |

The catalog store uses SQLite. The prototype also uses a rule-based planner for a small question grammar and header-based identity.

## Try Knowledge Studio

Build the frontend, then start a disposable workspace with two synthetic
licensing reports. The [Knowledge Studio walkthrough](docs/knowledge_studio.md#run-the-two-query-example)
covers batch import, owner decisions, reference comparisons and publication.

```bash
uv sync --frozen
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build
uv run python samples/producer_licensing/studio_demo.py
```
