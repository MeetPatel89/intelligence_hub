# Developing Intelligence Hub

The workspace ships seven library distributions and one application. They share
a version, a lockfile and a Python floor of 3.13. Each wheel declares its own
dependencies. Installing a library from an internal index installs its declared
dependency closure. The root project supplies the local development environment.

## Where to make a change

| Distribution | Owns | Guide |
| --- | --- | --- |
| `ihub-core` | Model requests, responses, capabilities, embeddings, filters, vector records, telemetry protocols, retry policy, entry-point lookup and fakes | [Core contracts](../packages/ihub-core/README.md) |
| `ihub-providers` | HTTP pools, concurrency, deadlines, retries, batching, model factories, OpenAI Responses, embeddings and Anthropic codecs | [Provider kit](../packages/ihub-providers/README.md) |
| `ihub-metiq` | Company settings, gateway headers, response parsing, embedding truncation and emulated tool and JSON chat | [MetIQ plugin](../packages/ihub-metiq/README.md) |
| `ihub-vectorstore` | Vector validation, filters, scoring, atomic persistence, in-memory snapshots and backend conformance tests | [Vector stores](../packages/ihub-vectorstore/README.md) |
| `ihub-observability` | Logging and recording sinks, content capture and completed-call records | [Observability](../packages/ihub-observability/README.md) |
| `ihub-retrieval` | Word search: the reader of words, BM25F ranking and the SQLite FTS5 word index, with content-addressed indexing, dense scoring, fusion and word-only fallback | [Retrieval](../packages/ihub-retrieval/README.md) |
| `ihub-semantic` | Catalog model, SQL sources, proposals, publishing, assistant, planner and evaluation cases | [Semantic library](../packages/ihub-semantic/README.md) |
| `catalog-app` | FastAPI routes, service construction, environment mapping, CLI, React UI and end-to-end regression tests | [Catalog application](../apps/catalog/README.md) |

The distribution name contains hyphens. The Python import uses underscores.
The application imports as `catalog_api`. Each member has its own
`pyproject.toml`, `src/` and `tests/`. The app selects implementations.
The semantic library uses core and retrieval. Retrieval, vector storage,
telemetry and the provider kit each depend on core. MetIQ adds its codecs to
the kit through distribution entry points.

An attribute added to a catalog object in `ihub_semantic/models.py` must be
declared in `cards.ATTRIBUTE_USE`: whether dataset ranking searches it, whether
the LLM planner is told it, whether values are resolved by it, or the reason
answering leaves it out. `test_attribute_coverage.py` fails until it is, and
holds each declared text attribute to what the cards and the planner context
contain. See [how a question is answered](../packages/ihub-semantic/README.md).

[How retrieval works](retrieval.md) follows a question from the cards it
searches to the text a model reads, naming the function and file of each
step. The notebooks in `docs/notebooks` run those steps for a question you ask
and show what each produced (`retrieval.search(..., explain=True)`), on a
sample catalog or on the configured one, published or in a change set, read
only. Open them with `uv run --group notebooks jupyter lab docs/notebooks`.

## First local run

Run these commands from the repository root. The SQLite licensing profile
works with the included data and lets you exercise the whole edit and review
workflow offline.

```bash
uv sync --frozen
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build
CATALOG_PROFILE=licensing CATALOG_SOURCE=sqlite uv run catalog serve
```

Open http://127.0.0.1:8000 for the UI or http://127.0.0.1:8000/docs for the
HTTP schema. In PowerShell, set `$env:CATALOG_PROFILE = "licensing"` and
`$env:CATALOG_SOURCE = "sqlite"` before running `uv run catalog serve`.
The default profile is a blank Azure SQL workspace. The root README also
walks through ClinVar, the editor roles and SQL connection setup.

## Choose dependencies when syncing

The root project supplies the development tools and depends on `catalog-app`.
The app depends on `ihub-semantic[azure-sql]` because Azure SQL is its default
source. Plain `uv sync --frozen` installs and retains `pyodbc`, `azure-identity`
and the Entra authentication dependencies, including MSAL. The semantic library
keeps its `azure-sql` extra optional for consumers that use SQLite. The app's
empty `azure-sql` extra remains as a compatibility alias for older commands.
`ihub-semantic` requires Polars, which analyses an answer's rows for its
summary and is imported only when the first one is written.

For a development checkout with all integrations, run this from the root.

```bash
uv sync --frozen --all-packages --all-extras
```

This includes the root development tools, all workspace members and their
extras. The development group includes what runs the retrieval notebooks in the
suite (nbclient, nbformat, ipykernel); the `notebooks` group adds JupyterLab to
open them: `uv run --group notebooks jupyter lab docs/notebooks`. A narrower application installation uses
`uv sync --frozen --package catalog-app`. Selecting only the
application excludes the root project's development group, so that command
can also remove tools such as pytest and Ruff from the shared `.venv`.

`uv sync` removes packages outside the selected dependency set. Plain
`uv sync` excludes unselected optional extras even when they were installed by
an earlier command. Azure SQL stays installed through the app's required
dependency. `--frozen` controls lockfile updates and still permits package removal.
The lockfile records all extras, but their presence in `uv.lock` does not select
them for installation. Settings such as `CATALOG_SOURCE=azure-sql` in `.env`
configure the application and do not select dependencies for uv.

To update an older checkout that lost Entra or ODBC support, run
`uv sync --frozen` after pulling the dependency correction. Preview a selection with
`uv sync --frozen --all-packages --all-extras --dry-run`.
For a deliberate one-off sync that retains additional installed
packages, use `uv sync --frozen --inexact`. Continue selecting the needed extras
for reproducible environments. `uv run` uses inexact syncing by default, and
`uv run --exact` opts into removal.
[uv syncing and extras](https://docs.astral.sh/uv/concepts/projects/sync/)

## Follow an authoring request

Follow a query from SQL evidence to two reviewable proposals in
[How the catalog authoring agent works](authoring_agent.md).

1. The UI under `apps/catalog/ui/src` sends the selected domain, change set,
   user and role to `catalog_api.app`. The API validates input and applies its
   role guard.
2. `ihub_semantic.store` constructs the published or draft `Model`. The
   assistant builds context from the selected element, dependencies, decision
   history and ranked documents. The search behind those candidates uses the
   message and the selection, and leaves out what the prompt already holds.
   `ihub_semantic.retrieval.documents` creates catalog-specific records and
   `retrieval.search` applies the requested visibility scope before it calls
   the generic ranker. Vectors come from the background index
   (`indexing.Indexer`, attached as `Services.index`), so a search embeds at
   most a few just-edited cards itself.
3. The assistant's tool loop sends a neutral `ChatRequest` to the injected
   model. The protocol carries tool schemas, call IDs and results. The codec
   translates those to its vendor's wire format. Explain mode checks write
   tools before invoking them. The offline assistant exercises the same
   proposal and owner-question APIs.
   Keep returned assistant messages intact in the tool loop. Their opaque
   `provider_data` can contain continuation items required by reasoning models.
   Reported output usage supplies the retention estimate for these items.
   Opt-in content capture treats them as part of the response.
   Initial context reserves room for tools and prioritizes recent conversation
   over optional search results. A large completed tool exchange can trigger
   a fresh exchange carrying recorded observations and mutation receipts.
   The default allows two restarts per turn. Active provider messages remain
   intact until that exchange completes. Run budgets distinguish prospective
   peak size, the current input estimate, and provider-reported token totals.
   The OpenAI Responses codec sends this history as ordered input items with
   `store: false`. It uses function `call_id` values to connect calls and
   results. Another HTTP request reads the earlier turns as text from the
   conversation store (`conversation.py`), within the `ASSISTANT_HISTORY_*` limits.
   The panel asks for `text/event-stream`, so `catalog_api.streaming` runs the
   turn in its own thread under `progress.listen` and sends each step, note and
   reasoning summary as it happens, then the result. Closing the stream (the
   panel's **Stop**) sets the listener's cancel flag, and the loop stops before
   its next model or tool call.
4. UI edits, YAML imports, SQL extraction and assistant proposals meet in
   `store.add_proposal`. The UI's YAML and JSON views first dry-run each edit
   through `POST /api/yaml/validate`, which reports parse errors and model
   issues by line without proposing anything. Editor pages ask the source for live
   feedback without proposing anything either: `POST /api/technical/key_check` counts a
   draft dataset's rows and repeated key values, `GET /api/technical/tables/{name}/columns`
   returns column types from metadata, and `POST /api/technical/profile`
   returns a field's values. Publishing a source table (`POST /api/technical/publish`,
   or a "Publish as draft dataset" extraction option) stages the dataset with the
   table's primary key and one relationship per declared foreign key to a dataset
   already in the domain. This happens once, so later edits stand.
   Validation checks schema and references. Data checks and tests run when
   someone asks (**Run checks**) and before publishing, for what the change set
   affects; pages show the results kept from earlier runs (`checks.py`,
   `catalog_api/checking.py`). A reviewer decides on proposals and publishes the
   change set. Publication records a
   version and updates certification and decision history. Saves to one object
   in one change set are first come, first served: a save of a field someone
   changed since the editor opened it gets a 409 naming the field, who changed
   it and when. Each committed change is reported through `db.on_change`, which
   the indexer follows.
5. For a business question, `runtime.ask` first looks for a verified query: an
   exact approved wording runs it, close ones come back as suggestions
   (`studio/consumption.py`). Otherwise `routing.py` ranks the datasets by
   retrieval, `planner.py` proposes a typed `SemanticQuery` (rows, metric or
   verified query; see `semantic_query.py`) with the rules or the configured
   chat model, `compiler.py` resolves catalog references into SQL with values
   typed by field, and `runtime.py` executes the query through the chosen
   source. The API returns the results, their interpretation steps and how the
   question was routed. With `trace: true`, developers and reviewers also get
   `tracing.py`'s record of timed steps, retrieval candidates, planner context
   and usage. `runlog.py` stores the whole record of every answer, every
   assistant turn and every query Knowledge Studio interprets or validates as
   a run, which developers and reviewers read under **Agent runs**. Verify / ask
   streams progress by name while the answer runs, for every role.
   Live activity, the answer trace and the run timeline share
   [branch guides](../apps/catalog/ui/src/waterfall.tsx) drawn from step
   order and depth. The answer trace and run timeline use the same
   [tree and waterfall views](../apps/catalog/ui/src/TraceTree.tsx).
   View choice and folded branches are local to the component. The
   [run inspector](../apps/catalog/ui/src/pages/runs/Timeline.tsx) uses
   the step in the URL and displays the recorded bodies available to it.
   The page keeps each question and
   answer on screen as a conversation and sends each question alone with the
   conversation's `session` and its own `turn`. `conversation.open` stores the
   turn and reads the ones before it, and `planner.plan_llm` shows them to the
   model within the `ANSWERING_HISTORY_*` limits, so a follow-up continues the
   earlier plan. See [Conversations](../apps/catalog/README.md#conversations).
   The page also asks for a summary. Once the answer is sent (a `partial`
   event of the stream), `insight.summarize` holds its rows as a Polars frame
   (`frames.py`), sends the model a profile of them and the catalog's
   description of the datasets used, answers the model's typed queries over
   the frame, and returns the text, highlights and next questions the page
   shows above the table. The model never receives the rows. See
   [Answer summaries](../apps/catalog/README.md#answer-summaries).

### Follow a Knowledge Studio edit

`CatalogProvider` owns the editor and its last extraction. The per-profile
`<profile>.workbench` browser storage entry holds only SQL, dialect and question.
The SQL evidence panel keeps quick decisions in memory. Studio sessions persist their findings and decisions on the server. The query picker's saved entries come from
`model.elements.verified_query` in the selected domain and change set.

`GET /api/model` is an index of the model: every element, without datasets'
fields and value mappings' values, which `GET /api/model/{kind}/{id}` returns
with the whole element ([Reading the model](scale.md#reading-the-model)).
It includes `cs_id` and a `draft_revision` fingerprint of the model elements. Returning to SQL evidence checks the current revision. The
extract view refreshes findings after an option is staged or the revision
changes. A decision belongs to this query, domain and change set and uses
the finding kind, title and SQL spans so it can survive renumbering. The
server's finding ID serves a different purpose. It identifies the particular
query, finding and options the assistant is permitted to act on.

The app shell keeps one assistant panel mounted across catalog and Studio
navigation. Closing it releases the workspace and preserves the conversation
on screen. Reloads and persona changes start a new conversation. The server
keeps each conversation's turns, and the panel sends only the new message.
Verify / ask and the panel share the conversation components in
`apps/catalog/ui/src/chat`.
The panel calls the assistant only when the user sends a message or chooses
a suggestion. Publishing a table and **Ask assistant** open the panel without
sending anything.
`POST /api/assistant` and `/api/assistant/context` accept an optional
`workbench` object with `sql`, `dialect` and `question`. Studio supplies it from
the active import row, SQL evidence, or the source query selected in a session.
Object editors also provide the catalog reference. The full query counts
against the required context budget; a selection and its dependencies shrink
before the turn is refused (see the semantic guide). Extraction and Technical catalog discovery use the backend's
configured source identity. Applying an extracted option writes to the
local catalog. [Semantic tool contracts](../packages/ihub-semantic/README.md#workbench-authoring)

## Configuration and data ownership

The historical catalog configuration is loaded when its `config.py` is first
imported. Set `CATALOG_HOME` or `CATALOG_DATA_DIR`, the profile and the source
before starting the Python process. The home supplies `.env` and the default
data directory. Exported variables take precedence. Installed applications
launched outside a checkout default to the current working directory.

The app keeps its own state in SQLite files unless `CATALOG_STORE` names a
PostgreSQL or Azure SQL database, where the same four stores are tables of one
schema (`CATALOG_STORE_DSN`, `CATALOG_STORE_SCHEMA`, and the
`CATALOG_STORE_AZURE_*` settings for token sign-in). `catalog store init`,
`check` and `copy --from <data directory>` create, inspect and fill that
store. Write a statement against these stores as a SQLAlchemy Core expression
over `ihub_semantic.storage.tables`, never as SQL text: one definition then
runs on all three databases. The one exception is `storage.fulltext`, the word
index of search: full-text indexes are made and asked in a form of each
database's own, and those statements are written there and nowhere else.
[Store settings and commands](../apps/catalog/README.md#where-the-app-keeps-its-state),
[the storage layer](../packages/ihub-semantic/README.md#where-state-is-kept)

On SQLite, the authoring database is `catalog.db` under the selected profile's data
directory. Recorded agent runs are in `runs.db` beside it, apart from the
catalog so that prompts and tool results stay out of the authoring database.
Conversations are in `conversations.db`, kept for
`IHUB_CONVERSATION_RETENTION_DAYS` after their last turn.
`IHUB_CAPTURE_CONTENT` and `IHUB_RUN_RETENTION_DAYS` decide what a run keeps
and for how long, and `IHUB_RUN_RESULT_ROWS` how many rows of an answer. [Agent runs](../apps/catalog/README.md#agent-runs)
The source schema as discovery last read it is in `source_schema.db` beside
them, so a restarted server does not read the source's catalog again.
The same file keeps each data check's and test's last result, under a key of the
definitions it read and its tables' fingerprints, for 30 days.
`CATALOG_QUERY_TIMEOUT_S` limits each request-path source statement.
`CATALOG_ANSWER_ROWS` and `CATALOG_ANSWER_MAX_ROWS` set how many rows an answer
returns when its plan names no limit and the most a plan may ask for.
`ANSWERING_SUMMARY=false` stops answers being summarized by the chat model. The
`CATALOG_DISCOVERY_*` settings size discovery's batches, time limits, connections
and budget, and how often the server runs it. `CATALOG_CHECK_MAX_ROWS`,
`CATALOG_CHECK_BUDGET_S` and `CATALOG_IMPLICIT_CHECKS` bound data checks: the
rows one reads, the time a run of them takes and what a page may spend
unasked. Each setting has bounds, and a value outside them stops the server at
startup. [Settings](../apps/catalog/README.md#workspace-configuration),
[Designing for production scale](scale.md)
Licensing retains its original unsuffixed data path. The local
ClinVar and licensing sources have separate SQLite files. The blank Azure
profile stores authoring history locally and queries its configured database.
The packaged ClinVar CSVs and modeling evaluation cases live under
`ihub_semantic/assets`. The standalone producer fixture and its SQL generation
tools live under `samples/producer_licensing`. The Azure SQL walkthrough has a
separate insert script for agency license and LOA examples. [Load the agency examples](../samples/producer_licensing/README.md#add-agency-licenses-to-the-walkthrough)

Model configuration is read at application startup. FastAPI creates clients
and a transport once, then binds the service holder for each request. A new
embedding index lives in the profile's `vectors/` directory. It is derived
from the published model, open change sets and source metadata, and vectors are
keyed by the text they embed. The server keeps it current in a background
thread from startup. Changing the endpoint or model selects another collection.
The word index is derived the same way and kept by the same thread, with or
without an embedding model: `search.db` in the data directory, or the
full-text index of the store's database (`ihub_semantic.storage.fulltext`).
A server reads it into memory at startup and answers word searches from
there, within `CATALOG_SEARCH_MEMORY_MB` (256; 0 searches the store).
`catalog index rebuild` completes both and `catalog index reset` empties and
rebuilds them, also beside a running server. Keep the authoring database when
replacing a derived index. [Configuration variables and precedence](../apps/catalog/README.md)

OpenAI generation uses Responses. Select `IHUB_CHAT_MODEL=openai:<model>`
with `OPENAI_BASE_URL` and `OPENAI_API_KEY`. Historical `LLM_MODEL` and
`LLM_BASE_URL` settings select the same Responses provider. Embeddings
use `openai:<model>` with the embeddings endpoint. The provider guide covers
reasoning continuation, function calling and JSON output.
[OpenAI provider kit](../packages/ihub-providers/README.md)

The neutral `ChatModel` and `ChatRequest` names describe generation across
providers. The `openai` chat entry point constructs `OpenAIResponsesCodec`
in `ihub_providers.responses`. Its binding in `ihub_providers.openai`
configures the base URL and key. The OpenAI embedder has its own entry point and codec.
The Responses codec requests a JSON object through `text.format`, retains
the current tool schemas with `strict: false` and uses model generation defaults.

For every OpenAI generation configuration, confirm the endpoint serves Responses.
An explicit named selector overrides legacy selection, and explicit `OPENAI_*`
settings override legacy defaults for named models. The app's settings module
keeps independent chat and embedding configuration. Restart the app after
changing these values. [Configuration examples and migration](../apps/catalog/README.md#model-selection-and-startup)

## Extend an integration

For a model provider, implement a pure codec that builds the request, parses a
fixture response and maps errors into the core taxonomy. Bind it to an endpoint
and authentication headers in the plugin. Declare its supported capabilities
and maximum embedding batch size. Register the factory under `ihub.chat_models`
or `ihub.embedders` in the distribution metadata. Supply representative
success, malformed-response and retry fixtures. Reinstall after changing entry
points so Python can discover the updated metadata. The app can then select
the provider with `provider:model`.

For a provider with continuation items, keep them in a JSON-compatible
namespace under `Message.provider_data` and replay them in the owning codec.
Use the neutral message's text and tool-call fields in domain logic. Include
a multi-call tool-loop fixture that verifies item ordering and call-ID matching,
along with error behavior for incomplete responses. The OpenAI Responses
codec and `packages/ihub-providers/tests/test_responses.py` provide an example.

For a new vector backend, implement the eight `VectorStore` operations and
run the shared conformance suite against a fresh store per test. Preserve
collection pins and complete a batch atomically. For a domain feature, test
model behavior with the fakes, and use the app regression suite for interactions
that cross SQL, HTTP, UI-facing response shapes or persisted state.

## Check a change

```bash
uv run tools/check.py
npm --prefix apps/catalog/ui run build
uv run python -m ihub_semantic.evaluate
uv run python -m ihub_semantic.evaluate_answers
uv run python -m ihub_semantic.evaluate_search --failures
```

The first two evaluations run offline on synthetic fixtures in a disposable
database. `evaluate_search` asks labelled questions of the sample catalogs by
words alone and prints recall at five and mean reciprocal rank for each way a
question can be written (a typo, a plural, British spelling, filler, another
word order, capitals, an identifier as code writes it). Run it before and after
a change to word search: `test_search_relevance.py` holds each family to the
numbers last reached, and on PostgreSQL and SQL Server to the same five cards
in the same order as SQLite when the test databases below are set.
`uv run tools/fit_search.py` tries other ranking weights on those questions
with scikit-learn (a development dependency only) and says whether one holds
on a catalog it was not chosen on. `uv run tools/scale_words.py --profile
reference --store postgresql` measures the word index on a database: the
build, and the statements and time of a search. Add `--memory` to search as a
server does, from the copy in memory, and to measure filling it.
Add `--llm` to run either with the configured chat model: after a change to
what the planner is told or to how values are resolved, run
`evaluate_answers --llm` before and after, since unit tests show what is sent
and not whether a model stops guessing.

The suite runs the notebooks in `docs/notebooks` offline
(`apps/catalog/tests/test_notebooks.py`) and fails on an error in any cell,
including the cells that redo a stage's arithmetic and compare it with the
code. It refuses a committed notebook whose first cells choose anything but a
sample catalog or turn the configured models on. After a change that alters
what they show, save their outputs again with `uv run tools/notebooks.py
--write`, and look at the diff before committing.

Run the tests with any path: `uv run pytest`, `uv run pytest packages apps` or
one file. Every app test empties and reseeds the catalog it runs on, so a test
run is kept off real work by rule (`ihub_semantic.scratch`), not by which file
pytest happens to load first:

- A process running tests never reads the checkout's `.env`. pytest sets
  `PYTEST_VERSION` before it loads anything, the processes a test starts
  inherit it, and `CATALOG_TESTING=1` says the same for another runner. Without
  `CATALOG_DATA_DIR` such a process gets a new temporary data directory.
- A test process cannot open a store that was not made for tests: a SQLite file
  outside the system's temporary directory and outside a directory holding a
  `.ihub-disposable` marker, or a server schema not named `ihub_t_…`. It stops
  with `NotDisposable` instead.
- The repository's `conftest.py` sets the suite's settings (the licensing
  sample on SQLite files in a temporary directory, no models). pytest loads it
  before collecting, for every path.
- Whatever empties a store (`seed.reset`, `store.clear`, the run and
  conversation stores' `clear`) refuses a real one, in any process.
  `catalog serve --reset` and **Home → Reset** are an operator asking: they
  copy a real workspace's SQLite files to `<name>.before-reset-<UTC time>.bak`
  first and keep the newest three. A PostgreSQL or Azure SQL store is reset
  only from the command line, with `--reset-store <schema>` naming it.

`apps/catalog/tests/test_isolation.py` holds these, including the run that
once erased a catalog. For a script or a command of your own, set
`CATALOG_DATA_DIR` to a scratch directory: outside tests the app reads `.env`
and works on the workspace it names.

A change to what the app stores must hold on all three databases. The store
checks in `packages/ihub-semantic/tests/test_storage.py` and the word index
checks in `test_fulltext.py` beside it run on SQLite always, and on PostgreSQL
and SQL Server when `CATALOG_TEST_STORE_POSTGRES_DSN` (a
`postgresql://` URI) and `CATALOG_TEST_STORE_MSSQL_DSN` (an ODBC connection
string) name a database kept for tests. With one of those set,
`CATALOG_TEST_STORE=postgresql` or `azure-sql` runs the whole app suite with
its state in that database, in a schema of its own that is dropped at the end:

```bash
docker run -d --name store-pg -e POSTGRES_PASSWORD=... -e POSTGRES_DB=ihub_test -p 127.0.0.1:55432:5432 postgres:17
export CATALOG_TEST_STORE_POSTGRES_DSN=postgresql://postgres:...@127.0.0.1:55432/ihub_test
uv run pytest packages/ihub-semantic/tests/test_storage.py packages/ihub-semantic/tests/test_fulltext.py
CATALOG_TEST_STORE=postgresql uv run pytest apps/catalog/tests
```

A SQL Server test database needs `ALTER DATABASE ihub_test SET
ALLOW_SNAPSHOT_ISOLATION ON` once, and an instance with Full-Text Search, which
the official container image leaves out: `tools/sqlserver-fulltext/Dockerfile`
builds one that has it. With `CREATE EXTENSION pg_trgm` in the PostgreSQL test
database the word index checks cover both ways it finds words spelt alike. The tests that read SQLite query plans, or
old SQLite catalog formats, are skipped on a server.

A change must also hold at the reference scale in
[Designing for production scale](scale.md): 10,000 source tables, 150,000
columns and a 500-dataset catalog. That guide lists the rules, the scale checks
and the register of known violations.

The UI build runs `npm --prefix apps/catalog/ui run check:styles` before
TypeScript and Vite. The check rejects hex colors, color functions, numeric
font weights and pixel font sizes outside `ui/src/styles/tokens.css`. Run it on
its own while editing CSS. The catalog README's Brand section lists the MetLife
token roles and the logo slot.
The Playwright suite visits catalog and Studio routes at desktop and mobile
widths and checks for page errors, horizontal overflow and text contrast.
It also checks that opening **Datasets** for an empty domain uses the catalog
model and leaves source discovery to the **Technical catalog** link.
The conversation checks cover Verify / ask and the assistant panel: turns that
stay on screen, refining an answer in place, Stop and Retry, Enter and
Shift+Enter, and reply formatting.
The agent run checks open the run behind an answer and behind an assistant
reply, walk a recorded model run's tabs with and without captured content, and
confirm that business owners and viewers are refused. The trace and timeline
checks verify nesting, time alignment and the visibility of short steps at
different widths. After building, run
`SHOTS=/tmp/ihub-traces npm --prefix apps/catalog/ui run test:studio -- activity.spec.ts trace.spec.ts runs.spec.ts token-usage.spec.ts`
to keep screenshots of these views for visual review.
The domain editor check exercises Enter in **Example questions** and verifies
that saving keeps each question and skips blank lines.
The Model view checks seed a synthetic 120-dataset domain and cover the default
layout, card detail, focus, find, quiet edges and a viewport that survives an
edit. The catalog README describes how to seed the same domain into a running
catalog for review by hand.
[Catalog UI development](../apps/catalog/README.md#react-ui)

The Python check verifies the lockfile, runs Ruff and checks imports against
the workspace layers. It checks the core's imports against the standard
library. It runs each member's tests in its own installed, non-editable
environment with the locked pytest version and declared dependencies. Member
cache keys cover Python sources, metadata and bundled assets, so an edit
rebuilds the local wheel used by the isolated checks. Include new asset
directories in the owning member's `tool.uv.cache-keys`.
[uv local build caching](https://docs.astral.sh/uv/concepts/cache/#dynamic-metadata)

Vector
storage runs both with and without NumPy. The last pass installs all workspace
members and extras and runs the full suite. Use `uv run --python 3.14 tools/check.py` to repeat the check on another installed interpreter.

The isolated app check installs its normal dependencies without selecting
extras. Its Entra token tests require the Azure imports and exercise the real
credential factory and ODBC engine with fake tokens. They must fail if the
default installation loses those dependencies. They do not require sign-in or
connect to a live database. Keep the blank workspace's local startup independent
of the remote database so users can still access their authoring history.

`apps/catalog/tests/test_source_readiness.py` starts blank workspaces in fresh
processes and simulates a missing Entra package, missing ODBC Python driver and
failed token acquisition. Each case checks that status and local authoring still
work while source discovery and query preview return actionable errors. A
database-discovery failure also verifies HTTP 503 guidance and a successful
retry. These checks use fake credentials and failures. Actual tenant sign-in,
network access and database grants require a live connection check.

`apps/catalog/tests/test_azure_browser_auth.py` covers browser sign-in with a
mocked `InteractiveBrowserCredential`, the Windows `cmd.exe` launch of `az.cmd`
and ODBC Driver 17 or 18 selection. Azure tests that build connection strings
pin `pyodbc.drivers()` and the auth mode, so they pass whatever drivers and
`.env` the host has.

Technical catalog row counts come from `row_counts()` on the source adapter, not from
discovery: one `sys.partitions` query on Azure SQL, shown as `~N` with an "Estimated from
database statistics" tooltip, and exact counts within a 2 s budget on SQLite. A count that
is unavailable shows as "—" without failing the table list. Other callers of
`db.source_schema()`, such as health, validation, sampling, extraction and search, read
structure only. See the [semantic library guide](../packages/ihub-semantic/README.md).

Technical catalog exposes `useLoad`'s fourth return value as a persistent error
alert with a retry action. Keep failed source loading distinct from an empty
schema. The source label describes the configured source and does not assert
that authentication or connectivity has succeeded.

When checking source-loading changes in the browser, exercise failed sign-in
and unavailable-source responses. Confirm the alert remains after the toast
disappears, then retry with both a populated schema and an empty schema. The
alert must clear after success, and failures must not appear as an empty schema.

For a focused loop, run `uv run pytest packages/ihub-providers/tests` or
`uv run pytest apps/catalog/tests/test_assistant_authoring.py apps/catalog/tests/test_workbench_assistant.py`. Provider tests
use local JSON fixtures. The two live SQL integration cases opt in via
`CATALOG_TEST_BLANK_DSN`, or the pair `CATALOG_TEST_SOURCE_DSN` and
`CATALOG_TEST_LOAD_DSN`, for dedicated integration databases.
[Azure workspace setup](azure_sql_workspace.md)

For a focused Responses integration check, run
`uv run pytest packages/ihub-providers/tests apps/catalog/tests/test_wiring.py`.
These fixtures verify the API selector, credentials, sync and async calls,
reasoning replay, bounded context refresh with saved mutation receipts,
JSON planning and legacy configuration mapping. The assistant authoring tests
also exercise conversational priority, reserved tool space and exhausted-budget
accounting using synthetic continuation data.

The November 28, 2026 browser check used disposable local authoring catalogs.
On licensing SQLite it covered dataset onboarding, refreshed findings,
decisions across reruns, reopening a saved query, reload and edits from
another session. A live OpenAI Responses turn from **Ask assistant** called
`parse_reference_query` on the sample licensing SQL and correctly reported
22 present termination dates in 136 rows. Live model verification covered
this generation and tool round trip. JSON planning and embeddings have
fixture coverage. On blank Azure SQL, both pages showed the domain prerequisite,
creation preserved the editor, and the COUNT evidence after onboarding
matched a read-only preview using the configured Entra session.

The modeling evaluator launches a fresh process and temporary database. Its
default checks are deterministic. Add `--output report.json` to save its
assertions and fingerprints. Use `--llm` for an explicitly configured live
tool-capable model.

## Catalog as code

SQLite change sets are the system of record, and the catalog also reads and
writes a directory with one YAML file per object, so it can live in git and CI.
Every document carries `apiVersion: catalog/v2` and a `kind`. Long SQL moves to
a sibling `.sql` file.

```text
catalog/
  producer_licensing/
    domain.yaml
    datasets/licenses.yaml
    base_queries/...
    relationships/license_held_by_producer.yaml
    metrics/active_licenses.yaml
    value_mappings/license_status.yaml
    verified_queries/...
```

```bash
uv run catalog export ./catalog              # the published model, or --cs CS-ID for a draft
uv run catalog validate ./catalog            # offline; add --physical to check the source
uv run catalog diff ./catalog --exit-code    # what the files would change (1 when they differ)
uv run catalog apply ./catalog --title "..." # proposals in a new or --cs change set; nothing publishes
```

Export is deterministic, so exporting twice writes identical files, and
applying an unchanged export proposes nothing. `apply` adds deletions only with
`--prune`. Review and publication stay in the app.

`uv run catalog migrate` upgrades a catalog database written in an older object
format, after copying it to `catalog.db.format<N>-<time>.bak`. It rebuilds
history, proposals, certifications, decisions and Studio release receipts under
the new names. The app refuses to start on an older format and names this
command. Older formats exist only in SQLite catalogs: on a PostgreSQL or Azure
SQL store the command says so, and the way there is `catalog migrate` on the
data directory, then `catalog store copy --from` it. Uploaded `catalog/v1` YAML is upgraded on import.

Format 4 removes base queries. A base query over one table becomes a dataset of
the same name; any other becomes a draft verified query, and the relationships,
metrics and tests that depended on it are removed. `uv run catalog migrate
--dry-run` prints that report without changing anything, and a real run saves
it beside the backup as `<backup>.report.json`. Read it before migrating a
shared catalog.

To move a domain to or from another Apache Ossie tool:

```bash
uv run catalog ossie export --domain producer_licensing --out licensing.ossie.yaml
uv run catalog ossie export --out ./ossie        # every domain with datasets
uv run catalog ossie import model.ossie.yaml --dry-run
uv run catalog ossie import model.ossie.yaml --title "Import from Ossie"
```

Export writes strict Ossie `0.3.0.dev0` and reports which catalog keys moved to
`nonportable_extensions`. Import lists the defaults it applied (labels from
names, `many_to_one` and `left_outer` relationships) and any other vendor's
extensions it dropped. The domain page offers the same export as
**Download as Apache Ossie** (`GET /api/ossie/{domain}`). See the
[package guide](../packages/ihub-semantic/README.md#apache-ossie-export-and-import).

## Build and deploy

```bash
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build
uv build --all-packages
```

The root `dist/` now contains a wheel and an sdist per member. Building the
UI first embeds its static assets in the application wheel. Package the same
version of each internal dependency for your index. A wheel deployment can
install `catalog-app`, then run `catalog serve` in its deployment directory.

For a deployment from a checkout, use `uv sync --frozen --no-dev --package catalog-app` and run the installed `catalog` script from that environment.
ODBC and Entra Python dependencies are included. Add
`--extra metiq` for the company plugin. Set `CATALOG_HOME` and the active
profile explicitly when the service manager chooses the working directory.

## Query-first knowledge authoring

Knowledge Studio combines query import, SQL evidence, comparison and direct catalog editing.
The UI creates selective sessions against the current draft. Staging checks the session
revision and draft fingerprint and includes required dependencies. The object editor
uses canonical catalog references, including field and relationship IDs. Opening a
finding previews its form. Saving writes to the same change set. A return link restores the
original stage and finding. Its workflow, immutable input
artifacts, revision guards, optional gateway identity and API routes are
documented in the [implementation and operations guide](knowledge_studio.md).
Batch uploads use the CSV columns `query`, `label`, `description` and optional
`ai_context` (`catalog_api/uploads.py`); `samples/producer_licensing/studio_queries.csv`
is an example. Run a disposable two-query workspace with
`uv run python samples/producer_licensing/studio_demo.py` after building the UI.
The dedicated browser check is `npm --prefix apps/catalog/ui run test:studio`.

## Token accounting and run limits

Core defines the measurement contracts. Providers count the formatted request and return usage and
transport statistics. The semantic accountant budgets each assistant turn, planner request, Studio
query analysis and standalone retrieval. The catalog app selects deployment profiles at startup.

Local tokenization is the default. Encoding resolution tries the profile, tiktoken's model mapping,
then `o200k_base`. Anthropic uses a proxy encoding and a separate calibration series. Prepopulate
`TIKTOKEN_CACHE_DIR` with the deployment's encoding for offline use. If the encoding cannot load,
the client switches to a Unicode character estimate. A profile can opt in to the provider's counting
endpoint. Failure switches the client to local estimation for its lifetime. Inspect the active
method for each configured model at `/api/status`.

Set `IHUB_MODEL_PROFILES_FILE` to a JSON object keyed by the configured `provider:model`.
An alias can specify its underlying family independently of the wire API. This minimal example
selects an encoding and family for an internal deployment.

```json
{
  "openai:internal-chat": {
    "family": "openai",
    "encoding": "o200k_base",
    "native_count": false
  }
}
```

| Profile field | Meaning |
| --- | --- |
| `context_window`, `max_output_tokens` | Deployment limits in tokens. Capacity subtracts the output reserve and, for tool-enabled requests, the tool-result reserve. With a known window and no explicit output size, the reserve is the smaller of 4,096 or one quarter of the window. |
| `safety_margin`, `factor_ceiling` | Cold-start margin defaults to 0.15 for OpenAI and 0.30 for Anthropic. At 20 eligible observations the rolling p95 ratio replaces the margin. The correction is bounded between 1 and the ceiling (default 3). |
| `opaque_reserve` | Starting allowance per unknown continuation, default 1,024 tokens. Reported output and historical retention take precedence. |
| `prices` | USD per million tokens. Supply `input` and `output` from the deployment contract. Optional `cached_input` and `cache_write` default to the ordinary input rate. |

To show a cost on runs and usage, give every selected model its prices. This
example prices an OpenAI chat model with its embedder, an Anthropic chat
model and a MetIQ model. The rates are placeholders: use the ones in your
contract.

```json
{
  "openai:gpt-chat": {
    "prices": {"input": 1.25, "cached_input": 0.125, "output": 10.0}
  },
  "openai:text-embedding-3-small": {
    "prices": {"input": 0.02, "output": 0}
  },
  "anthropic:claude-chat": {
    "prices": {"input": 3.0, "cached_input": 0.3, "cache_write": 3.75, "output": 15.0}
  },
  "metiq:internal-chat": {
    "family": "openai",
    "prices": {"input": 2.0, "output": 8.0}
  }
}
```

- Prices are USD per million tokens. `input` and `output` are required, and
  an embedder's `output` is `0`.
- A key is the model ID exactly as configured in `IHUB_CHAT_MODEL` or
  `IHUB_EMBEDDING_MODEL`, with its provider prefix. A profile for another
  spelling is not used, and a field the profile does not have stops startup.
- Price the embedder as well as the chat model. A run that searched with an
  unpriced embedder shows **Unpriced**, because part of its cost is unknown.
- A cost is worked out when the call is made and stored with it. New prices
  apply to calls made after a restart and never to earlier runs.

`openai` and `anthropic` models take their tokenizer family from the provider
prefix. For any other provider, such as MetIQ, name the `family` whose
tokenizer is closest.

| Environment setting | Default | Scope |
| --- | ---: | --- |
| `ASSISTANT_INPUT_TOKEN_BUDGET` | Unset | Optional per-request input ceiling. Without a model window the input allowance is 32,768 tokens. |
| `ASSISTANT_TOOL_RESULT_RESERVE_TOKENS` | 2,048 | Context space reserved within a configured window for tool use. |
| `ASSISTANT_CONTEXT_SOFT_RATIO` | 0.75 | Fraction of input capacity at which optional context and older read results can be reduced. |
| `ASSISTANT_MAX_RUN_TOKENS`, `ASSISTANT_MAX_RUN_COST_USD` | Unset | Independent cumulative limits, including embeddings and estimated usage when a report is missing. |
| `ASSISTANT_MAX_MODEL_CALLS`, `ASSISTANT_MAX_TOOL_CALLS` | 8, 24 | Generation and tool invocations per run. Transport retries are tracked separately. |
| `ASSISTANT_MAX_CONTEXT_REFRESHES`, `ASSISTANT_MAX_CONTEXT_RETRIES` | 2, 2 | Fresh exchanges and retries after a provider context rejection. Provider context retries are capped at two. |
| `ASSISTANT_MAX_RUN_SECONDS` | Unset | Wall-clock limit shared with provider slot waits, timeouts and retries. |
| `ASSISTANT_MAX_REQUEST_BYTES`, `ASSISTANT_MAX_TOOL_RESULT_BYTES` | 4,194,304 and 6,000 | Encoded HTTP request body limit and byte limit for an individual recorded tool result. |
| `ASSISTANT_HISTORY_TURNS`, `ANSWERING_HISTORY_TURNS` | 3 and 5 | Latest turns of a conversation shown whole with a follow-up. 0 keeps and shows no history for that agent. |
| `ASSISTANT_HISTORY_TURN_TOKENS`, `ANSWERING_HISTORY_TURN_TOKENS` | 1,500 and 400 | Most one earlier turn counts for when shown again. |
| `ASSISTANT_HISTORY_TOKENS`, `ANSWERING_HISTORY_TOKENS` | 6,000 and 2,000 | Most the whole shown conversation counts for. |
| `IHUB_CONVERSATION_RETENTION_DAYS` | 30 | Days a conversation is kept after its last turn, or `NEVER`. |
| `ANSWERING_SUMMARY` | true | Whether an answer may be summarized by the chat model. A summary takes at most 4 model calls and 6 queries of the rows, within the run limits above. |
| `POLARS_MAX_THREADS` | 4, or the CPU count when lower | Threads Polars uses to analyse an answer's rows for its summary. Read when the first frame is made. |

The `ASSISTANT_*` run limits above also apply to the planner's calls. The
history limits are per agent and only shorten what is shown:
see [Conversations](../apps/catalog/README.md#conversations).

Ledger costs are rounded to whole micro-USD per call. The run cost cap accumulates unrounded charges,
including small embedding calls. A cost cap requires prices for every selected model,
including the embedder. A completed call with missing usage charges estimated tokens. Admission
rejections for authentication, rate, invalid input or context size are recorded separately at zero
tokens when no usage is supplied. An uncertain transport failure records an estimated charge.
A total-only report contributes to execution without supplying an input calibration sample. Its cost,
when rates exist, is a conservative estimate using the highest configured rate. Estimates can differ
from subsequent provider measurements. Reconciliation records any overrun and stops further model or
tool work. The assistant retains already-created proposal and question IDs.

### Replaying the workbench conversation

The offline Responses fixture exercises ordered encrypted reasoning, function calls and results using
an injected encoder and synthetic provider usage. These are measurements from the regression test.
The byte column reproduces the previous counter on the exact messages and tool schemas sent.

| Fixture call | Former byte estimate | Corrected input estimate (tokens) | Fixture reported input (tokens) |
| ---: | ---: | ---: | ---: |
| 1 | 17,052 | 5,046 | 2,650 |
| 2 | 41,936 | 3,706 | 3,250 |
| 3 | 64,154 | 3,418 | 3,520 |
| 4 | 89,059 | 4,591 | 3,770 |

The four calls completed with one pending proposal and zero context restarts. Each tool result retained
its original call ID. The last request carried all three encrypted reasoning items.

The November 28, 2026 opt-in live replay used the configured `openai:gpt-6-luna` endpoint with local tiktoken, lexical
retrieval, a temporary SQLite licensing catalog and a 32,768-token input allowance. The first turn
asked about the missing row meaning. The second supplied the license-line identifier. Both turns
completed with zero context restarts. The live model did not create a proposal in this run.

| Live turn | Call | Former byte estimate | Corrected input estimate (tokens) | Provider-reported input (tokens) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 17,243 | 5,376 | 3,436 |
| 1 | 2 | 24,607 | 4,297 | 4,142 |
| 2 | 1 | 16,773 | 5,113 | 3,311 |
| 2 | 2 | 29,661 | 5,575 | 5,178 |
| 2 | 3 | 36,943 | 5,546 | 5,510 |

Run the fixture offline or explicitly opt into a live call with the configured deployment. The live
script creates disposable sample data and prints numeric diagnostics. Provider responses and tool
choices can vary between runs.

```bash
uv sync --frozen
uv run pytest -q -s apps/catalog/tests/test_wiring.py -k responses_opaque_replay
IHUB_LIVE_TOKEN_REPLAY=1 uv run tools/replay_token_usage.py
uv run tools/check.py
npm --prefix apps/catalog/ui run build
npm --prefix apps/catalog/ui run test:studio
```
