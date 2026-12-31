# Developing Intelligence Hub

The workspace ships nine library distributions and one application. They share
a version, a lockfile and a Python floor of 3.14. Each wheel declares its own
dependencies. Installing a library from a package index installs its declared
dependency closure. The root project supplies the local development environment.

## Where to make a change

| Distribution | Owns | Guide |
| --- | --- | --- |
| `ihub-core` | Model requests, responses, capabilities, embeddings, filters, vector records, telemetry protocols, retry policy, entry-point lookup and fakes | [Core contracts](../packages/ihub-core/README.md) |
| `ihub-providers` | HTTP pools, concurrency, deadlines, retries, batching, model factories, OpenAI Responses, embeddings and Anthropic codecs | [Provider kit](../packages/ihub-providers/README.md) |
| `ihub-copilot` | GitHub Copilot models as a chat provider: the Copilot runtime as a child process, sessions, whose account a call runs on, the models and prices a subscription lists | [GitHub Copilot plugin](../packages/ihub-copilot/README.md) |
| `ihub-fastembed` | An embedding model inside the app's own process (ONNX Runtime on the CPU): model files, token windows for long texts, counting with the model's tokenizer | [In-process embedder](../packages/ihub-fastembed/README.md) |
| `ihub-vectorstore` | Vector validation, filters, scoring, atomic persistence, in-memory snapshots and backend conformance tests | [Vector stores](../packages/ihub-vectorstore/README.md) |
| `ihub-observability` | Logging and recording sinks, content capture and completed-call records | [Observability](../packages/ihub-observability/README.md) |
| `ihub-retrieval` | Word search: the reader of words, BM25F ranking and the SQLite FTS5 word index, with content-addressed indexing, dense scoring, fusion and word-only fallback | [Retrieval](../packages/ihub-retrieval/README.md) |
| `ihub-assets` | The agents, instructions, skills and MCP declarations a repository keeps for a coding assistant: Copilot's rules for them, strict readers, a source contract and a repository in memory for tests | [Repository assets](../packages/ihub-assets/README.md) |
| `ihub-semantic` | Catalog model, SQL sources, proposals, publishing, assistant, planner and evaluation cases | [Semantic library](../packages/ihub-semantic/README.md) |
| `catalog-app` | FastAPI routes, service construction, environment mapping, CLI, React UI and end-to-end regression tests | [Catalog application](../apps/catalog/README.md) |

The distribution name contains hyphens. The Python import uses underscores.
The application imports as `catalog_api`. Each member has its own
`pyproject.toml`, `src/` and `tests/`. The app selects implementations.
The semantic library uses core and retrieval. Retrieval, vector storage,
telemetry and the provider kit each depend on core. The reader of a
repository's agent files (`ihub-assets`) depends on none of them. A provider plug-in adds
its codecs to the kit through distribution entry points, whether it is a
member of the workspace or [one of a machine's own](#plug-ins-of-your-own).
The Copilot and fastembed plug-ins
are not HTTP APIs: their entry points build their own clients, which the kit
accepts as `Direct`. The app imports `ihub_copilot` itself, for a person's
own model (`catalog_api.personal`), and finds every embedder by entry point
alone.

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

The checkout names the interpreters it runs on, which are the ones the image
is built with: `.python-version` says 3.14 and `.nvmrc` says 26. uv reads the
first by itself, and downloads that Python when the machine has none. Where
GitHub's releases cannot be reached, `UV_PYTHON_INSTALL_MIRROR` names a
mirror of them. `nvm install` and `nvm use` read the second. On Debian and
Ubuntu, the Node.js 26 that nvm and nodejs.org provide does not start without
the system library `libatomic1` (`sudo apt-get install libatomic1`).

## Choose dependencies when syncing

The root project supplies the development tools and depends on `catalog-app`.
The app depends on `ihub-semantic[azure-sql]` because Azure SQL is its default
source. Plain `uv sync --frozen` installs and retains `pyodbc`, `azure-identity`
and the Entra authentication dependencies, including MSAL. The semantic library
keeps its `azure-sql` extra optional for consumers that use SQLite. The app's
empty `azure-sql` extra remains as a compatibility alias for older commands.
Its `odbc-driver` extra is Microsoft's wheel of the ODBC driver's files, which
is how the image gets the driver
([Where a build fetches from](#where-a-build-fetches-from)). Nothing imports
it, and a checkout uses the driver installed on its host.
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
   already in the domain. This happens once, so later edits stand. Several tables
   ticked in the Technical catalog are published together as an import with no
   file (`POST /api/technical/datasets`, [below](#follow-a-data-dictionary-import)).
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
   A proposal is accepted by itself (`store.decide_proposal`), or with all the
   others the page showed (`store.accept_proposals`, **Accept all**), by the
   same rule of who may. The draft holds a proposal from the moment it is made,
   so Ask answers from it before anything is accepted.
   A direct review link uses `#/changesets/{cs_id}?proposal={pid}`.
   **Find by proposal ID** calls `GET /api/proposals/{pid}/location` for the
   `id` and `change_set_id` (404 for an unknown ID). Business view uses the
   existing review response to highlight the proposal and focus its card.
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
   a run, which developers and reviewers read under **Agent runs**. Ask
   streams progress by name while the answer runs, for every role.
   Live activity, the answer trace and the run timeline share
   [branch guides](../apps/catalog/ui/src/waterfall.tsx) drawn from step
   order and depth. The answer trace and run timeline use the same
   [tree and waterfall views](../apps/catalog/ui/src/TraceTree.tsx).
   View choice and folded branches are local to the component. The
   [run inspector](../apps/catalog/ui/src/pages/runs/Timeline.tsx) uses
   the step in the URL and displays the recorded bodies available to it.
   A proposal link carries the run ID and step or call to the review.
   Expanding **Original prompt excerpt** calls
   `GET /api/runs/{run_id}/context/proposals/{pid}?cs={change_set_id}`.
   This observer-only route checks the recorded section against the first
   captured assistant request. The excerpt stays out of the URL and browser
   storage and follows the run's capture and retention settings.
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

`StudioNavigation` scopes the breadcrumb trail to the main page. Links from
Studio carry the landing page in the hash's `via` parameter, including the
session filter and offset. Use `Link path` and the page's `go` for navigation
within this scope. Existing editor links use `from` to return to their
particular finding or SQL evidence. Shell navigation remains independent.

`CatalogProvider` owns the editor and its last extraction. The per-profile
`<profile>.workbench` browser storage entry holds only SQL, dialect and question.
The SQL evidence panel keeps quick decisions in memory. Studio sessions persist their findings and decisions on the server. The query picker's saved entries come from
`model.elements.verified_query` in the selected domain and change set.

`GET /api/model` is an index of the model: every element, without datasets'
fields and value mappings' values, which `GET /api/model/{kind}/{id}` returns
with the whole element ([Reading the model](scale.md#reading-the-model)).
It includes `cs_id` and a `draft_revision` fingerprint of the model elements. Returning to SQL evidence checks the current revision. The
extract view refreshes findings after an option is staged or the revision
changes. `POST /api/extract` returns the `draft_revision` of the draft it
read, and `POST /api/extract/apply` requires it with one to 200 `choices`
(each an `option` with its `evidence`). The choices are staged in one
transaction onto that draft, or none is: a draft that holds something else
by now is answered with 409 and the view reads the query again. A write to
another change set does not change a draft's revision. A decision belongs to this query, domain and change set and uses
the finding kind, title and SQL spans so it can survive renumbering. The
server's finding ID serves a different purpose. It identifies the particular
query, finding and options the assistant is permitted to act on.

The app shell starts with a 216 px sidebar. The desktop toggle saves
`catalog.sidebarCollapsed` in local storage. Collapsing it to 56 px resizes
the workspace grid while keeping the page and side panel mounted. At
`56.25em` and below the mobile drawer opens with labels and dataset shortcuts.
Keep this breakpoint in sync between `App.tsx` and `styles/layout.css`.

The app shell keeps one assistant panel mounted across catalog and Studio
navigation. Closing it releases the workspace and preserves the conversation
on screen. Reloads and persona changes start a new conversation. The server
keeps each conversation's turns, and the panel sends only the new message.
Ask and the panel share the conversation components in
`apps/catalog/ui/src/chat`. Ask is the app's chat
(`ui/src/pages/Ask.tsx`): it lists the person's earlier conversations in a
rail beside the one on the page (`ChatLayout`, `ConversationList`), names the
conversation in the address (`#/ask/<id>`) and opens one again from
`/api/conversations`. The rail folds into a drawer when the page itself is
narrower than 880 pixels, which a phone and an open side panel both make it.
[Conversations](../apps/catalog/README.md#conversations) says what a
conversation opened again shows.
The shell's `SidePanel` owns the shared Assistant and Inspector width. Its
divider saves the preferred width in browser storage on release or a keypress.
The layout allows 320 to 760 pixels while keeping 600 pixels for the main
page when docked. The overlay uses the available width on smaller screens.
The panel calls the assistant only when the user sends a message or chooses
a suggestion. Publishing a table and **Ask assistant** open the panel without
sending anything. On a catalog dataset's Relationships tab, **Ask assistant**
sets the existing catalog selection to the relationship. Both the row marker
and the panel read that selection, which goes with the next message. The
embedded dataset editor in Studio keeps the Studio object's context.
`POST /api/assistant` and `/api/assistant/context` accept an optional
`workbench` object with `sql`, `dialect` and `question`. Studio supplies it from
the active import row, SQL evidence, or the source query selected in a session.
Object editors also provide the catalog reference. The full query counts
against the required context budget; a selection and its dependencies shrink
before the turn is refused (see the semantic guide). Extraction and Technical catalog discovery use the backend's
configured source identity. Applying an extracted option writes to the
local catalog. [Semantic tool contracts](../packages/ihub-semantic/README.md#workbench-authoring)

### Follow a data dictionary import

1. The page under `ui/src/pages/dictionary` sends the file twice, with the
   person's choices as JSON beside it: to `POST /api/dictionary/check`, which
   writes nothing, and to `POST /api/dictionary/import` with the `token` of
   the check they read. `catalog_api.dictionary` keeps no file in between.
2. `catalog_api.dictionary_files.opened` turns a CSV file, a workbook or JSON
   into sheets of rows, read as they are asked for.
   `ihub_semantic.dictionary.read` works out what each column of a sheet
   holds and what its rows say. A header people use goes in
   `dictionary.COLUMNS`, and another file format in `opened`.
3. `dictionary.plan` finds the tables in the saved source schema, builds the
   elements an import would stage against the published model and counts
   what each choice brings in. `dictionary.apply` works the plan out, takes
   the catalog's write lock and writes nothing when the plan is no longer the
   one the token names. It stages the elements with `store.stage` and, for
   an import published at once, publishes them with
   `store.publish_change_set(..., marks=...)`, which records every reference
   it publishes as unreviewed. An import is one record in
   `ihub_semantic.imports`.
4. With a fill-in chosen, `catalog_api.dictionary.launch` runs
   `gapfill.work` on a thread of its own with the services of the
   deployment (`ai.use`). Each dataset is one model call through the
   accountant and one recorded run, and what was written is published every
   50 datasets. The page reads how far the job is from the import's record.
5. The mark is read where certification is: `store.certification_status`
   for a page, `catalog_api.review.summary` for the totals on Home and the
   banners, and `trust.of_answer` for the `trust` block of `POST /api/ask`.
   The words of the badge, the banner and the notice are in
   `ui/src/trust.tsx`, so the three say the same thing.
6. `catalog dictionary check FILE` and `catalog dictionary import FILE`
   make the same library calls from a terminal (`catalog_api.cli`), on the
   catalog the workspace selects.
7. Tables ticked in the Technical catalog (`ui/src/pages/Technical.tsx`,
   `PublishTables.tsx`) take the same path without a file.
   `dictionary.picked(tables, domain)` is a dictionary of kind `tables` that
   names them and says nothing else, and `POST /api/technical/datasets/check`
   and `POST /api/technical/datasets` call `plan` and `apply` with it, so the
   token, the write lock, the marks, the import record and the fill-in are
   those of steps 3 to 5. What differs is in `dictionary._Work`: a table the
   domain already has a dataset of is skipped and listed, no domain is made,
   the rest of the schema is not walked, and "Review first" may add to the
   change set a person works in (`change_set=`). A domain that is itself a
   draft there takes drafts alone, which the check says as `publish_now`
   (`catalog_api.dictionary._tables_now`). "Select all" asks
   `GET /api/technical/table-names` (`technical.table_names`) for names alone.

[Start from a data dictionary](../apps/catalog/README.md#start-from-a-data-dictionary),
[the library calls](../packages/ihub-semantic/README.md#starting-from-a-data-dictionary)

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
`IHUB_CONVERSATION_RETENTION_DAYS` after their last turn, and so are each
person's investigations, for as long after they were started.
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
unasked. `CATALOG_MEASURE_MAX_AGE_S` is how long a join's measurement is
taken again when a query is read. `CATALOG_DICTIONARY_MAX_ROWS` and
`CATALOG_DICTIONARY_MAX_DATASETS` bound a data dictionary import: the rows of
one file and the datasets the catalog may hold after it, or after tables
ticked in the Technical catalog are published together.
`CATALOG_QUICK_PUBLISH=false` leaves every import, and those tables, for review. Each setting has bounds, and a value outside them stops the server at
startup. [Settings](../apps/catalog/README.md#workspace-configuration),
[Designing for production scale](scale.md)
Licensing retains its original unsuffixed data path. The local
ClinVar and licensing sources have separate SQLite files. The blank Azure
profile stores authoring history locally and queries its configured database.
The packaged ClinVar CSVs and modeling evaluation cases live under
`ihub_semantic/assets`. The standalone producer fixture and its SQL generation
tools live under `samples/producer_licensing`. The Azure SQL walkthrough has a
separate insert script for agency license and LOA examples. [Load the agency examples](../samples/producer_licensing/README.md#add-agency-licenses-to-the-walkthrough)

`IHUB_REPOSITORIES_FILE` names the file that lists the repositories whose
agents, skills and instructions people may use, and `CATALOG_GITHUB_TOKEN` the
sign-in to read them where GitHub's command-line tool keeps none. What a sync
reads is kept in the catalog's store and can be read again. Who owns a file is
Git's to say: the app never writes to a repository. [Agents and skills from
Git](../apps/catalog/README.md#agents-and-skills-from-git)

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
or `ihub.embedders` in the distribution metadata, and what the provider is
called under `ihub.provider_names`: the app tells people where their text is
sent by that name, and the UI keeps no list of providers. Supply representative
success, malformed-response and retry fixtures. Reinstall after changing entry
points so Python can discover the updated metadata. The app can then select
the provider with `provider:model`.

A provider that is not an HTTP API (a child process, a library in this
process) returns `Direct(make)` from its entry point and builds its own
client from the `Context` it is given: the model ID, telemetry, the profile
and the retry policy. Report each call through `call_span` so usage reaches
the accountant, and give the client a way to be faked that needs no network,
no download and no sign-in. `ihub-copilot` and `ihub-fastembed` are the
examples.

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

### Plug-ins of your own

A provider that only one team uses, such as a gateway in front of its own
models, does not have to be a member of this workspace. Keep it as a project
of its own: a `pyproject.toml` that depends on `ihub-core` and
`ihub-providers` and registers its factories under `ihub.chat_models` or
`ihub.embedders`, with its own tests. Put the project, or a wheel built from
it, in the `plugins` folder at the root of the checkout. Git keeps nothing
in that folder but its `.gitignore`, so a plug-in is versioned wherever its
owner chooses, and a clone of its own repository can sit there.

```text
plugins/
  own-gateway/            a project folder: pyproject.toml, src/, tests/
  other-1.2-py3-none-any.whl
```

An image build installs every project folder and wheel it finds there, after
the workspace's own packages, and `uv run tools/image.py` says which. Nothing
is resolved for a plug-in, so the locked versions stand, and the build stops
when a plug-in needs a package that the lock does not hold. Put that
package's wheel in the folder as well. Anything else in the folder stops the
build, so a plug-in that was not recognized is not left out unnoticed.

A checkout installs one as a link to its source:

```bash
uv pip install --no-deps --no-sources -e plugins/own-gateway
```

`uv run` keeps it. `uv sync` removes whatever the lock does not name, so
install it again after a sync, or sync with `--inexact`. Its tests are its
owner's to run (`uv run pytest plugins/own-gateway/tests`): no stage of
`tools/check.py` reads the folder, and Ruff passes it over as git does. The
app then selects the provider as it selects any other, with
`provider:model`.

## Check a change

```bash
uv run tools/check.py
npm --prefix apps/catalog/ui run build
uv run python -m ihub_semantic.evaluate
uv run python -m ihub_semantic.evaluate_answers
uv run python -m ihub_semantic.evaluate_investigations
uv run python -m ihub_semantic.evaluate_search --failures
```

`tools/check.py` is made of stages. With no argument it runs the six a
change must pass, in this order: `lint`, `private`, `contracts`,
`packages`, `app` and `suite`. Name stages to run only those:

```bash
uv run tools/check.py --list               # every stage, what it checks and what it needs
uv run tools/check.py lint contracts       # a few seconds
uv run tools/check.py ui image             # the UI build, then the image built and run on the sample
uv run tools/check.py stores-postgresql    # the app's state on PostgreSQL
uv run tools/check.py browser-image        # the browser suite against the image
```

- `lint`: `uv.lock` is current, ruff passes and `ihub-core` imports only the
  standard library. `contracts`: the import contracts between the packages.
- `private`: no tracked file, file name or commit not yet pushed holds a
  word of this machine's private list. It passes where there is no list. See
  [Words that stay out of the repository](#words-that-stay-out-of-the-repository).
- `packages`: each library's tests with only what it declares installed, as
  a wheel. `app`: the same for the application, which is the long one (about
  20 minutes). Both use the 1,200-table schema.
- `suite`: every test together on the reference schema of 10,000 tables.
- `ui`: the UI's style check, TypeScript and build. It runs `npm ci` only
  when what is installed is not what `package-lock.json` says, and never
  through a linked `node_modules`.
- `image`: builds the image and runs the [container check](#check-the-image)
  on the sample. `production-like`: the same on SQL Server with two apps.
- `stores-postgresql`, `stores-sqlserver`: start that database in a
  container on a free port of this machine only, run the store and word
  index tests on it and then the whole application suite with its state
  there, and remove the container. `IHUB_TEST_POSTGRES_IMAGE` and
  `IHUB_TEST_MSSQL_IMAGE` name other images to start, such as a private
  registry's copy.
- `browser`: the Playwright suite on a server started from the checkout.
  `browser-image`: the same suite on the image, in a container on the suite's
  own synthetic source. `IHUB_E2E_BASE_URL` points the suite at any server
  that is already running on that source.
- `publish`: pushes the image that the `image` stage built to the repository
  `IHUB_PUBLISH_IMAGE` names, tagged with the commit, as in
  `registry.example.com/team/ihub-catalog:<commit>`. It does nothing while
  that setting is empty, which is how it is left: no pipeline runs it yet. It
  refuses an image that was not built from exactly the commit checked out, and
  it does not sign in to the registry.

A long stage can run in parts, for a job with a time limit: `app:1/2` and
`app:2/2` each run every second test file of what `app` runs, and together
all of it. `app`, `suite` and the two `stores-` stages have parts; a stage's
own store tests run with its first part.

Stages that start containers use Docker or Podman, as `tools/image.py` does,
and remove what they started. `--setup` first installs what the named stages
need on a machine that starts with nothing (Chromium and its libraries, the
ODBC driver); it needs root or sudo and is meant for a pipeline's machine.
With `IHUB_CHECK_REPORTS` set to a directory each test run writes a JUnit
report there. `sh tools/ci.sh <stages>` is the same command for a machine
that has no uv yet: it fetches the pinned uv with pip, then runs the stages.

The first three evaluations run offline on synthetic fixtures in a disposable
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
Add `--llm` to run one of the three with the configured chat model: after a
change to what the planner is told or to how values are resolved, run
`evaluate_answers --llm` before and after, and `evaluate_investigations --llm`
after a change to what an investigation is told, since unit tests show what is
sent and not whether a model stops guessing.

The suite runs the notebooks in `docs/notebooks` offline
(`apps/catalog/tests/test_notebooks.py`) and fails on an error in any cell,
including the cells that redo a stage's arithmetic and compare it with the
code. It refuses a committed notebook whose first cells choose anything but a
sample catalog or turn the configured models on. After a change that alters
what they show, save their outputs again with `uv run tools/notebooks.py
--write`, and look at the diff before committing.

On Windows, stop a running `catalog serve` before `uv run tools/check.py`,
`uv sync` or a plain `uv run`. Each of them syncs the environment first, which
replaces `.venv\Scripts\catalog.exe`, and the running server holds that file
open, so the command stops before it starts anything. `uv run --no-sync …`
runs in the environment as it is and leaves the file alone, which is enough
for a single test file; `tools/check.py` syncs in the commands it starts, so
it needs the server stopped. Start the server again afterwards to load the
changed code.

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
string) name a database kept for tests. `test_source_grants.py`, on SQL Server
alone, reads a source as a user who may only `SELECT`. With one of those set,
`CATALOG_TEST_STORE=postgresql` or `azure-sql` runs the whole app suite with
its state in that database, in a schema of its own that is dropped at the end:

`uv run tools/check.py stores-postgresql` and `stores-sqlserver` do all of
this with a database they start and remove. By hand, against a database of
your own:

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
its own while editing CSS. The catalog README's Theme section lists the
token roles, describes the light and the dark theme and says where a
deployment's own logo goes.
The Playwright suite visits catalog and Studio routes at desktop and mobile
widths, in the light and the dark theme, and checks for page errors,
horizontal overflow and text contrast. It also checks that the theme someone
switched to is the one a reload paints first.
It checks sidebar persistence, keyboard labels, mobile layout changes and
the run timeline's scroll position when toggling. Set `SHOTS` to a temporary
directory to keep the expanded and collapsed timeline screenshots.
It also checks that opening **Datasets** for an empty domain uses the catalog
model and leaves source discovery to the **Technical catalog** link.
The conversation checks cover Ask and the assistant panel: turns that
stay on screen, refining an answer in place, Stop and Retry, Enter and
Shift+Enter, and reply formatting. For Ask they also cover its history: the
list of a person's conversations, one opened again after a reload with its
answers read from their runs, a new chat, the search, deleting one, the
states a turn without a recorded answer is shown in, the drawer at phone
width and a deployment that keeps no conversations.
The agent run checks open the run behind an answer and behind an assistant
reply, walk a recorded model run's tabs with and without captured content, and
confirm that business owners and viewers are refused. The trace and timeline
checks verify nesting, time alignment and the visibility of short steps at
different widths. After building, run
`SHOTS=/tmp/ihub-traces npm --prefix apps/catalog/ui run test:studio -- activity.spec.ts trace.spec.ts runs.spec.ts token-usage.spec.ts`
to keep screenshots of these views for visual review.
The domain editor check exercises Enter in **Example questions** and verifies
that saving keeps each question and skips blank lines.
The data dictionary checks import a file through the page with each choice
and what it means, follow the notice above an answer to the side panel, mark
definitions reviewed from every place that offers it, and confirm who may
publish at once. A model's work is followed, stopped and continued against
server answers the test supplies, since the fixture has no chat model.
The Technical catalog checks (`technical.spec.ts`) tick tables one at a time,
as a range and with **Select all that match**, read what the dialog says
before publishing, publish them at once and find them marked unreviewed, and
add them as drafts to a change set, both as someone who may not publish at once
and into a domain that is itself a draft, where they accept them all in one step.
The Agent assets checks (`assets.spec.ts`) sync repositories that are folders the
suite writes, in the place of GitHub. They filter and group the list, open an
agent with a script in its text, change a skill and sync again, and use the page
at phone width and from the keyboard. A server the suite did not start has no
such repositories, so there only the checks without them run.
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
retry. `apps/catalog/tests/test_azure_unattended.py` signs in as a service
principal and as a managed identity against stand-ins it gives
`azure_auth.use_transport`: one for Entra, which checks the client secret or
verifies the request's signature with the certificate as Entra does, and one
for the identity endpoint of an Azure resource. These checks use fake credentials and failures. Actual tenant sign-in,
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

### Words that stay out of the repository

The repository is public, and a checkout may hold what is not: the name of
whoever runs the app, an address inside a network, a person. Such things
belong in files git ignores (`.env`, `.env.build`, `plugins/`,
`apps/catalog/ui/brand/`). The `private` stage is the check that none of them
was written anywhere else.

Keep the words in a list outside the repository, one to a line:

```text
# names, addresses and people that must never be published
Northwind Traders
packages.northwind.example
re:\bnwt-[a-z0-9]+\b
```

- The list is the file `IHUB_PRIVATE_WORDS` names, or `.private-words` at the
  repository root, which git ignores and no image build is sent. A setting
  covers every worktree of a checkout; the file covers the one it is in.
- A line is looked for anywhere in a text, whatever its case. A line that
  starts with `re:` is a regular expression. A line shorter than three
  characters is refused, because it would be in every file.
- Three things are compared: every tracked file as it is in the checkout, the
  name of every tracked file, and every commit that no remote has yet. A
  commit is compared whole: its message, who wrote and committed it, and each
  file it added or changed, by content and by name. A word that one commit
  added and a later one took out is therefore still found, because a push
  sends both. Such a commit has to be written again before it is pushed.
- A finding names the place and the line of the list, never the word, so the
  list stays out of terminals and pipeline logs. `--show` prints the words.
- With no list there is nothing to compare with: the stage says so and passes.
  That is all a public pipeline sees.

```bash
uv run tools/check.py private                       # the stage
python tools/private_words.py --show                # the same, with the words beside each finding
git config core.hooksPath tools/hooks               # once: compare every push before it is sent
```

The last line turns on `tools/hooks/pre-push`, which compares what a push
would send to that remote and stops the push when it holds a listed word. A
hook is each checkout's own choice: git never turns one on by itself.

## Pipelines

A pipeline runs the stages of `tools/check.py` and holds no check of its own.
Each job checks out the code, provides Python 3.14 and Node.js 26, the
versions the image is built with, and runs one command, so a job that fails
there fails on a laptop with the same command:

```bash
sh tools/ci.sh --setup lint private contracts packages
```

`tools/ci.sh` fetches the pinned uv with pip when the machine has none and
hands over to `tools/check.py`. `--setup` installs what a stage needs on a
machine that starts with nothing.

| When | Jobs, each a group of stages |
|------|------------------------------|
| Every push to `main` and every pull request | `lint private contracts packages`, `app`, `ui image` |
| On a schedule, when there is a new commit | `suite`, `stores-postgresql`, `stores-sqlserver:1/2`, `stores-sqlserver:2/2`, `browser-image`, `production-like` |

The first group is `FAST` in `tools/check.py` and the second is `SLOW`. To
add a check, write it as a stage and name it in one of the two. A test then
fails until the pipeline file names it too
(`apps/catalog/tests/test_pipelines.py`).

Every job is limited to 60 minutes, the limit of a free hosted agent on Azure
Pipelines. Measured on a 16-thread desktop (Ryzen 7 8700F), where the test
runs use one thread:

| Job | Time here | Where |
|-----|-----------|-------|
| `lint private contracts packages` | 1 min 7 s, measured before `private` was a stage; it adds under a second | a new Ubuntu 24.04 container held to 2 cores and 7 GB, fetching uv, Python and every dependency |
| `app` | 19 to 21 min | the checkout |
| `ui image` | 34 s with the image's layers already built | the same new container |
| `suite` | 22 min alone, 27 min beside another job | the checkout |
| `stores-postgresql` | 18 min 28 s | a clone with nothing installed |
| `stores-sqlserver`, whole | 42 min 36 s, of which the application's tests 38 min 49 s | the same clone |
| `browser-image` | 3 min 49 s, installing Chromium | the new container |
| `production-like` | 44 s with the SQL Server image already built | the new container |

A hosted agent is slower than this by a factor nobody knows before the first
run. The rule used here: a job that takes more than 25 minutes on this machine
is split, which is why `stores-sqlserver` runs as two parts. After the first
run on a service, split any job that passes 40 minutes there: add a part to
its line in both pipeline files, as in `suite:1/2` and `suite:2/2`.

### GitHub Actions

`.github/workflows/ci.yml` starts by itself once it is on GitHub.

- The first group runs on every push to `main` and every pull request.
- The second group runs every night at 07:23 UTC, unless the last nightly run
  that passed was of the same commit. A night that failed runs again the next
  night. Asking GitHub for that last run is the one step in the file that is
  not a stage.
- **Actions, CI, Run workflow** runs both groups at once, on any branch.
- It uses no secret, and its token can only read the code, so a pull request
  from a fork runs with nothing private.
- The three actions it uses are GitHub's own, each pinned to a commit with its
  release in a comment. To update one, change the commit and the comment
  together. `actionlint` checks the file:
  `docker run --rm -v "$PWD/.github:/repo/.github:ro" -w /repo docker.io/rhysd/actionlint:latest`.

### Azure Pipelines

`azure-pipelines.yml` runs the same jobs on Azure Pipelines. Create the
pipeline once: **Pipelines, New pipeline**, choose where the code is, then
**Existing Azure Pipelines YAML file** and this file.

- The first group runs on every push to `main`. Pull requests run it too: by
  the `pr` block for a repository on GitHub or Bitbucket, and by a build
  validation policy on the branch for a repository in Azure Repos.
- The second group runs once a week (Sunday, 07:23 UTC), and only when `main`
  has changed since the last scheduled run that passed. To run it at once,
  start the pipeline by hand and tick **Run the scheduled checks now**.
- Each job is limited to 60 minutes, the limit of a free Microsoft-hosted
  agent, which also runs one job at a time.
- `pool` names a Microsoft-hosted machine. For agents of your own, replace
  `vmImage` with `name: <agent pool>`. The agent needs git, Python 3 with
  `venv`, a container engine with compose, and either root or what
  `--setup` would install (Chromium's libraries, ODBC Driver 18, and
  `libatomic1`, which Node.js 26 does not start without).
- Test results appear on the run's **Tests** tab: each test run writes a JUnit
  report (`IHUB_CHECK_REPORTS`) and the last step publishes them.
- The file names no secret, variable group or service connection. What a
  private network needs is set as pipeline variables, below.

Nothing can run this file outside Azure DevOps. It was checked against the
schema Microsoft publishes for its editor extension
(`service-schema.json` of `microsoft/azure-pipelines-vscode`), which knows
every key, task and task input, and `test_pipelines.py` holds its jobs to
the GitHub file's. Its first real run is when the pipeline is created.

Moving from one product to the other is deleting one file. A third product
is one more short file that runs `sh tools/ci.sh --setup <stages>`.

### On a private network

Where the public addresses cannot be reached, each tool is pointed at a proxy
by a setting of its own. In Azure Pipelines these are pipeline variables,
which reach every step as environment variables; none of them is a secret.

| What is fetched | Setting | Read by |
|-----------------|---------|---------|
| uv itself, when the agent has none | `PIP_INDEX_URL` | pip, in `tools/ci.sh` |
| Packages a build of the workspace needs (hatchling) | `UV_DEFAULT_INDEX` | uv |
| The UI's packages | `NPM_CONFIG_REGISTRY` | npm, which replaces the registry of `package-lock.json` with it |
| Chromium, for the browser suite | `PLAYWRIGHT_DOWNLOAD_HOST` | Playwright |
| ODBC Driver 18 for the tests, on an agent without it | `MICROSOFT_PACKAGES` | `tools/check.py --setup`, which installs Microsoft's system package on the agent. The image takes its driver from the Python index instead |
| Everything the image is built from | `IHUB_BUILD_SOURCES` | `tools/image.py`: the path of a file like a machine's `.env.build`, which names the proxies and the secret files ([Where a build fetches from](#where-a-build-fetches-from)) |
| The test databases | `IHUB_TEST_POSTGRES_IMAGE`, `IHUB_TEST_MSSQL_IMAGE` | the `stores-` stages |
| Podman in place of Docker | `CONTAINER_ENGINE=podman`, here or as a line of that file | every stage that starts a container |
| Python 3.14, where uv finds none | `UV_PYTHON_INSTALL_MIRROR` | uv, which otherwise downloads it from GitHub's releases |

- The SQL Server image must have Full-Text Search, which Microsoft's own
  image leaves out: build `tools/sqlserver-fulltext` once, push it to your
  registry, and name it in `IHUB_TEST_MSSQL_IMAGE`. The `production-like`
  stage looks for it as `ihub-mssql-fts:2022`, so tag it that on the agent.
- The two steps that provide Python 3.14 and Node.js 26 download them when
  the agent's tool cache holds neither. Where an agent cannot download, keep
  both in its tool cache.
- Sign the engine in to a private registry before the stages run, in a step
  of a pipeline of your own that holds the secret variables. To publish the
  checked image there, add `publish` after `image` and set
  `IHUB_PUBLISH_IMAGE` for runs on `main` only.
- **Not solved: the Python packages of the test stages.** `uv run --frozen`
  fetches each locked file from the address `uv.lock` recorded for it, on
  `files.pythonhosted.org`, whatever index is configured (checked on uv
  0.10.8; `uv lock --check` in the `lint` stage does ask the configured
  index). The image build is not affected: it installs the locked versions by
  name and hash from the index it is given. Where an agent cannot reach
  `files.pythonhosted.org`, either let it through for the agents, or run the
  stages on a `uv.lock` made against the proxy
  (`uv lock --default-index <proxy>`), which is then no longer the lockfile
  of this repository.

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
ODBC and Entra Python dependencies are included. Install
[a plug-in of your own](#plug-ins-of-your-own) into that environment after
the sync. Set `CATALOG_HOME` and the active
profile explicitly when the service manager chooses the working directory.

`catalog serve` listens on `127.0.0.1:8000` unless `--host` and `--port` say
otherwise. `GET /healthz` tells a service manager that the process is up and
`GET /readyz` that it can serve; both are outside `/api` and take no identity.
See the [catalog application guide](../apps/catalog/README.md).

### Container image

`Dockerfile` builds the application as one image: the UI built from source,
the locked Python dependencies, the provider plug-ins of the machine that
builds it, when its `plugins` folder holds any, Microsoft ODBC Driver 18
for SQL Server, and the `catalog` command. Build it with Docker or Podman:

```bash
uv run tools/image.py            # ihub-catalog:local
uv run tools/image.py --print    # the build command, without running it
```

The script uses the engine `CONTAINER_ENGINE` names (`docker` or `podman`),
or whichever is installed, and labels the image with the commit it was built
from (`org.opencontainers.image.revision`), with `-dirty` added when a file
the build reads differs from that commit. The image is built on
`docker.io/library/python:3.14-slim-trixie`, with the UI built on
`docker.io/library/node:26-trixie-slim` and the Python packages installed by
uv from `ghcr.io/astral-sh/uv:0.10.8`. The Dockerfile is the one place that
says what the image is built on: Python 3.14 on Debian 13, Node.js 26 and
uv 0.10.8 or newer.

What the image is, and what holds it to that
(`apps/catalog/tests/test_container_files.py`):

- It holds no settings and no secrets. `.dockerignore` lets in only the
  lockfile, the packages, the app and `tools/container`, so `.env`, `data/`
  and anything else in a checkout cannot be copied into an image.
- A container started with nothing configured refuses every API request: the
  image sets `CATALOG_IDENTITY_MODE=trusted_proxy`. A local run chooses
  `demo` itself and publishes its port to this machine only.
- It runs as user 10001, not root, and writes only under `/data`
  (`CATALOG_DATA_DIR`), which also belongs to group 0 so it stays writable
  where the engine picks the user ID. The root filesystem can be read-only with
  a writable `/tmp`. It listens on port 8080.
- It needs no internet to start: the tokenizer encodings `o200k_base` and
  `cl100k_base` are baked in (`TIKTOKEN_CACHE_DIR`). The image sets
  `TIKTOKEN_OFFLINE=1`, so no container asks tiktoken's public address for
  another encoding: a model that needs one is counted by estimate.
- It holds what the app would otherwise download at someone's first request:
  the default model of the embedder that runs inside the app
  (`FASTEMBED_CACHE_PATH`, about 70 MB), so `IHUB_EMBEDDING_MODEL=fastembed:default`
  embeds with no network, and the GitHub Copilot runtime in the version the
  locked SDK was built for (`COPILOT_CLI_EXTRACT_DIR`, about 260 MB), which
  starts only when a person uses their own Copilot. The image sets the SDK's
  `COPILOT_SKIP_CLI_DOWNLOAD=1`: a container starts the runtime it holds and
  downloads no other. Another `fastembed:` model is downloaded by the
  container the first time it is used, to a `FASTEMBED_CACHE_PATH` that it
  can write. The image is about 1.5 GB, of which the runtime is 250 MB, the
  model 65 MB and the library that runs it (ONNX Runtime) 79 MB.
- A build may leave out the encodings, the model or the runtime, each by
  itself ([Where a build fetches from](#where-a-build-fetches-from)). The app
  then does without that part and says so: token counts are estimates,
  `fastembed:default` finds no files, or nobody is offered their own Copilot.
- It declares no `HEALTHCHECK`, which the OCI image format does not have:
  whatever runs a container asks `GET /readyz`.
- Installing the ODBC driver, which is Microsoft's wheel of it, accepts
  Microsoft's licence terms for it. Read them before publishing the
  image anywhere.

### Where a build fetches from

The Dockerfile says what the image is built from, versions included, and
never where that is fetched. With nothing said, each tool fetches from its own
public source, so `uv run tools/image.py`, `docker build .` and
`docker compose up` all build on a machine that reaches the internet. A
machine that does not says where to fetch from in one file of its own,
`.env.build` at the repository root, which git ignores and no build is sent:

```bash
cp .env.build.example .env.build    # then keep only the lines that differ on this machine
uv run tools/image.py               # reads .env.build by itself
```

On a machine with Podman behind a repository manager that proxies the public
sources, for example, the file could be these seven lines:

```text
CONTAINER_ENGINE=podman
PYTHON_IMAGE=packages.example.test/docker-hub/library/python:3.14-slim-trixie
NODE_IMAGE=packages.example.test/docker-hub/library/node:26-trixie-slim
UV_IMAGE=packages.example.test/ghcr/astral-sh/uv:0.10.8
NPM_REGISTRY=https://packages.example.test/npm/
PYTHON_INDEX=https://packages.example.test/pypi/simple
IHUB_BUILD_SECRETS=netrc=~/.netrc npmrc=~/.npmrc ca=~/private-ca.pem
```

A network that approves base images of its own, and proxies some sources and
not others, says so in the same file. Here the Python image holds uv, system
packages come from a repository that is no mirror of Debian's, and nothing
serves the tokenizer's files:

```text
CONTAINER_ENGINE=podman
PYTHON_IMAGE=packages.example.test/base-images/python:3.14-slim
NODE_IMAGE=packages.example.test/base-images/node:26-slim
UV_FROM=base
PYTHON_INDEX=https://packages.example.test/pypi/simple
NPM_REGISTRY=https://packages.example.test/npm/
TOKENIZER_SOURCE=none
MODEL_SOURCE=https://packages.example.test/models
COPILOT_RUNTIME_SOURCE=https://packages.example.test/github/copilot-cli/releases/download
IHUB_BUILD_SECRETS=netrc=~/build/netrc ca=~/build/ca.pem apt=~/build/apt.sources
```

| Line | When it is left out | What is fetched from there |
|------|---------------------|----------------------------|
| `PYTHON_IMAGE` | `docker.io/library/python:3.14-slim-trixie` | the image the app is built on and runs on |
| `NODE_IMAGE` | `docker.io/library/node:26-trixie-slim` | the image the UI is built on |
| `UV_IMAGE` | `ghcr.io/astral-sh/uv:0.10.8` | uv, which installs the Python packages |
| `UV_FROM` | `image` | nothing. `base` takes the uv that `PYTHON_IMAGE` holds, or installs it from `PYTHON_INDEX` where that image holds none, and `UV_IMAGE` is then never pulled |
| `ODBC_DRIVER` | `wheel` | nothing of its own: ODBC Driver 18 is Microsoft's wheel of it and comes from `PYTHON_INDEX`. `none` leaves it out |
| `NPM_REGISTRY` | `https://registry.npmjs.org/` | the UI's packages |
| `PYTHON_INDEX` | `https://pypi.org/simple` | the locked Python packages and the build backend |
| `DEBIAN_MIRROR` | `http://deb.debian.org` | Debian's packages, under `/debian` and `/debian-security` |
| `TOKENIZER_SOURCE` | `https://openaipublic.blob.core.windows.net` | tiktoken's encodings, under `/encodings`. `none` leaves them out |
| `MODEL_SOURCE` | `https://huggingface.co` | the embedding model, by Hugging Face's client. `none` leaves it out |
| `COPILOT_RUNTIME_SOURCE` | `https://github.com/github/copilot-cli/releases/download` | the Copilot runtime and its checksums. `none` leaves it out |
| `CONTAINER_ENGINE` | whichever is installed | nothing: `docker` or `podman` builds and runs |
| `IHUB_BUILD_SECRETS` | no secret | nothing: the files a build reads and does not keep |

- The first three are images, each named whole: registry, path, and the tag
  or digest it is pulled by. A registry of your own may hold an image under
  another name or tag than the public one, so the name is the machine's to
  give, and what the image must hold is the Dockerfile's to say. Before
  anything is installed, a build looks at what it was given and stops with
  the reason when that is something else: `PYTHON_IMAGE holds Python 3.13 on
  Debian GNU/Linux 12 (bookworm). This image is built on Python 3.14 on
  Debian 13.` Node.js must be 26, and uv 0.10.8 or newer. A new base image is
  still a change to the Dockerfile: its defaults and those checks move
  together. Sign in to a private registry with the engine itself
  (`docker login`, `podman login`) before building.
- An image of your own may differ from the public one in ways the build
  allows for. It may run as a user other than root: each stage of the
  Dockerfile says who it runs as, root while the image is built and user
  10001 when it runs. It may set `NODE_ENV=production`: the UI's build tools
  are installed all the same. And it may hold uv already: `UV_FROM=base`
  uses that one, and the build then pulls two images and no third.
- `UV_FROM=base` also builds on a Python image that holds no uv, as the
  public one does not. The build then installs uv itself, with that image's
  pip, from `PYTHON_INDEX` or from the index pip uses by itself. It installs
  the version `tools/container/uv.txt` pins and accepts only a file whose
  hash is written there. That happens in a stage the image that runs is not
  made from, so the image holds no uv that its Python image did not bring.
  An image with an older uv than the pinned one is given the pinned one the
  same way, and the build says which of the three it found. An image with
  neither uv nor pip stops the build, which names `UV_FROM=image` as the way
  out. A new version of uv is a change to that file, to the default of
  `UV_IMAGE` and to `tools/ci.sh` together. This way was built on the public
  Python image from pip's own index, and from an index behind a login and an
  authority of its own, given as `netrc` and `ca`: the image that runs held
  no uv, and the stage that installed it kept neither secret.
- Six lines are build arguments without a default, from `NPM_REGISTRY` to
  `COPILOT_RUNTIME_SOURCE`. Left out, npm, uv, apt, tiktoken, Hugging Face's
  client and the Copilot SDK each use their own public source, the one the
  table shows. A proxy stands in for that address and serves the same paths
  under it.
- The ODBC driver has no source of its own. It is Microsoft's own wheel of
  the driver, `mssql-python-odbc`, and comes from the Python index with the
  other packages: a build asks no package repository of Microsoft's and
  holds no key of one. It is the app's `odbc-driver`
  extra, so its version and hashes are in `uv.lock` like every other package.
  The wheel is made for another package to load and registers nothing, so
  the build registers the library it holds with unixODBC as
  `ODBC Driver 18 for SQL Server`, the name Microsoft's system package gives
  it: a connection string is the same as on a host with that package. Three system
  libraries are still needed, the driver manager pyodbc is linked with
  (`libodbc2`), Kerberos' (`libgssapi-krb5-2`) and `libcurl4`. They are
  Debian's own packages, and each is installed only where the Python image
  has none. `ODBC_DRIVER=none` installs no driver and no library: such an
  image serves a SQLite or PostgreSQL source and store, and says that it was
  built without the driver when Azure SQL is asked of it. It is also the
  line for a Python image that holds the driver already, which a build does
  not register a second time. A build that installs the driver loads it
  once at its end and stops when a library is missing.
- The last three sources are for what the image holds so that a container
  downloads nothing: tiktoken's encodings, the default embedding model and
  the Copilot runtime. A network may proxy none of them, so each may be
  `none`, and the image is built without that part. Without the encodings
  the app estimates token counts, and the run limits hold as they do with a
  count ([Token accounting and run limits](#token-accounting-and-run-limits)).
  Without the model, `fastembed:default` finds no files in the image: select
  another embedding model, or mount a folder that holds a model's files and
  name it with `FASTEMBED_CACHE_PATH`. Without the runtime nobody is offered
  their own Copilot, and **Your model** says why. `tools/image.py` prints
  what an image is built without, one line for each part:
  `without tokenizer files: token counts are estimates (TOKENIZER_SOURCE=none)`.
- System packages are installed by one step,
  `tools/container/system_packages.sh`, and nothing the base image holds
  already is upgraded by it. Where they come from a repository of your own
  that is no mirror of Debian's, give its sources file as the secret
  `apt=FILE`, in either format apt reads. apt then reads that file in place
  of every other source, so `tools/image.py` refuses it together with
  `DEBIAN_MIRROR`. Whether that
  repository's packages are taken without a signature is for your file to
  say (`Trusted: yes`): nothing in this repository says it. The login for
  it is a line of `netrc`, and the image keeps neither file.
- `tools/image.py` refuses a line no build reads, a value with a space in it,
  and an address that carries a user name or a token, because build arguments
  stay readable in the image's history. Credentials reach a build as secret
  files, which are gone when the step that reads them ends: `netrc` holds
  `machine <host> login <user> password <token>` lines for the Python index,
  the package repositories, the tokenizer source, the model source and the
  Copilot runtime source, `npmrc` is an `.npmrc` for the npm registry,
  `ca` is a PEM bundle of every authority the build should trust, for a
  network that inspects TLS, and `apt` is the sources file described above.
- On Windows, Podman's client cannot send a secret file to a build. A build
  that has secrets is run inside the Podman machine instead
  (`podman machine ssh`), which sees the drives of Windows under `/mnt`:
  `tools/image.py` names the checkout and each secret file as the machine
  reads them, `C:\Users\me\build\netrc` as `/mnt/c/Users/me/build/netrc`, so
  keep both on a local drive. `uv run tools/image.py --print` shows the
  command. The script sets `DOCKER_BUILDKIT=1` for Docker unless the
  environment already says which builder to use.
- Hugging Face's client reads no `.netrc` and says who is asking with a
  token. A proxy of the model source is sent the password of the `netrc` line
  for its host as that token, the way repository managers that proxy Hugging
  Face document it (`HF_TOKEN` with one of their own tokens). The client
  sends it to that host alone.
- The build uses `uv sync --frozen --no-install-workspace` to cache third-party
  packages before copying source. With `PYTHON_INDEX` set, this step uses
  `uv export` and `uv pip install --require-hashes` because frozen sync fetches
  the public URLs in `uv.lock` even when given another index. In both cases,
  `uv sync --frozen --no-editable` then installs the workspace packages as
  wheels. [Local plug-ins](#plug-ins-of-your-own) are installed last because
  they are outside the lock. npm fetches the files of `package-lock.json`
  from the registry it is given. Both proxies must serve the locked files.
- `docker build` and `docker compose up --build` do not read the file, and
  build from the public sources. Behind a proxy, build with
  `uv run tools/image.py` first: `docker compose up` then runs the image that
  is there.

`--sources FILE` reads another file for one run, and `--secret NAME=FILE`
gives one secret for one run. A pipeline has no checkout to keep the file in,
so `IHUB_BUILD_SOURCES` names it for every stage that builds the image.
`CONTAINER_ENGINE` and `IHUB_BUILD_SECRETS` in the environment take the
place of the file's lines of those names.

Both engines have built the image this way on a network with no way out: a
Docker network without a gateway, where public names did not resolve and a
public address by number could not be reached. The one host there was a
stand-in for a private repository manager: TLS under a certificate authority
of its own, one login for everything, a registry, and each source as a path,
which it fetched from the public source itself, redirects included.

The build file was the second example above. The two base images in the
registry stood in for approved ones: a Python image under another tag that
runs as user 10000 and holds uv 0.14, curl's library and Kerberos', and a
Node.js image that runs as user 1000 with `NODE_ENV=production`. Debian's
packages were served under one path of the stand-in's own and named by a
sources file, given as the secret `apt`. A provider plug-in of the machine's
own was in `plugins/`.

- Docker 29, with a BuildKit builder that had that network alone. The
  [container check](#check-the-image) then passed whole on that image, on the
  sample and on SQL Server, where a question was answered in T-SQL through the
  driver that came as a wheel.
- Podman 6.2 (rootful, in Podman's own image), after `podman login`, from an
  archive of the source with no git. The check then passed every part that
  needs no compose: what a build is sent, what the image is, the driver, the
  sign-in modes, the baked model and runtime with no network, and a container
  with nothing configured refusing API requests.

Both images held the same 77 Python distributions, 110 system packages, model
files and Copilot runtime. Beside a build from the public sources of that
day, which took the driver as Microsoft's system package, that is two
distributions more, Microsoft's wheel of the driver and the plug-in, five
system packages fewer, the driver's package and the unixODBC packages it
brings, which the wheel does without, and no tokenizer file. Every build
takes the driver as the wheel now. No layer, history line or
setting of either held the password. A proxy's address is in an image's
history where a step of the last stage was given one, as every build
argument is.

The rehearsal is why the model source is sent a token and why the Copilot
runtime's step looks for the credentials in its own home: neither had worked
behind a login. It is also why the app's `pyproject.toml` is copied with the
lock: uv 0.14 exports the lock for a package only where it finds that
package's project file, and stopped where uv 0.10.8 had gone on. Two more
things it showed: a registry address may have a path (`https://host/npm/`),
which npm keeps; and Python 3.13 and newer refuse an authority whose
certificate lacks the key usage extension, so with such an authority a step
that fetches over TLS fails with `CA cert does not include key usage
extension`.

What it leaves open is a real repository manager. Its repositories for system
packages, for GitHub's releases and for Hugging Face have rules of their own,
and the stand-in passed each source's own paths through. A first build behind
one is the check of those, of rootless Podman, and of Windows, where only the
command that `tools/image.py` hands to the Podman machine is tested. Starting
the sample under Podman is not checked either: nested in a container on a WSL2
kernel, Podman cannot set up a network other than its default one
(`netavark: nftables error`). `podman compose`, with Docker Compose as its
provider, created the sample's container there with every option of
`compose.yaml` (read-only, memory limit, all capabilities dropped, init, no
new privileges) and could not start it.

### Run the sample in a container

```bash
docker compose up        # or: podman compose up
```

`compose.yaml` runs the image on the offline licensing sample at
<http://127.0.0.1:8080>: a SQLite source, no model, the catalog in a volume
(`ihub-sample_catalog`) that outlives the container. `docker compose down`
stops it and `docker compose down -v` also forgets the catalog. The first run
builds the image; after changing code build again with `uv run tools/image.py`
or `docker compose up --build`. Port 8000 stays free for `uv run catalog
serve`. The command line runs the same way:
`docker compose run --rm app catalog store check`.

Three things about this file are deliberate, and
`apps/catalog/tests/test_container_files.py` holds it to them:

- It has no `${...}` placeholders and no `env_file`. Compose fills
  placeholders from a `.env` beside the compose file, and the one beside this
  file holds a developer's real settings and keys. With nothing to fill,
  nothing of it reaches the container.
- The sample uses persona sign-in, where whoever reaches the port picks a
  role, so the port is published to this machine only (`127.0.0.1:8080`).
- No argument of its health check holds a space, nor does one in the two
  compose files under `deploy`. An older Compose in front of Podman hands the
  check to the engine as one line, which the engine cuts at each space, so an
  argument with a space in it arrives as two and the container never turns
  healthy.

The container runs with a read-only root filesystem, no Linux capabilities and
a 2 GB memory limit, and its health check asks `GET /readyz`.

### Run it as production does, on SQL Server

```bash
docker compose -f deploy/compose.production-like.yaml up
docker compose -f deploy/compose.production-like.yaml --profile second up   # with a second app on port 8082
docker compose -f deploy/compose.production-like.yaml down -v
```

`deploy/compose.production-like.yaml` runs the same image at
<http://127.0.0.1:8081> against a SQL Server in a container, which stands in
for Azure SQL: the app reaches it through Microsoft's ODBC driver, speaks
T-SQL to it, and keeps its own state in it (`CATALOG_STORE=azure-sql`) instead
of in SQLite files. Use it to see a change work on the database kind a
deployment has, without an Azure subscription. What it sets up:

- `sqlserver`: SQL Server 2022 with Full-Text Search, built on first use from
  `tools/sqlserver-fulltext`. It is on no port of this machine; only the
  compose network reaches it. Allow about 3 GB of memory.
- `database`, which runs once: `deploy/production-like/setup.sql` creates the
  database and three logins, each with only what its job needs. This is the
  shape to give an Azure SQL database too: `catalog_loader` creates and fills
  the sample tables, `catalog_reader` is what the running app reads the
  source with (`SELECT` and `VIEW DEFINITION`, nothing else), and
  `catalog_store` owns the schema that holds the app's own state.
- `sample`, which runs once: `catalog load-sample` loads the public ClinVar
  sample as the loader.
- `app`, and `second` with `--profile second`: two app containers that share
  the store, as two replicas do. What one writes, the other reads.

The password in the file belongs to that throwaway, unpublished database and
is written out so the file needs no placeholders. Never reuse it. The
connection strings say `TrustServerCertificate=yes` because the local server
signs its own certificate; for Azure SQL it is `no`.

The app creates its store at its first start and publishes the sample's
catalog into it. When the two apps start together one of them does that and
the other waits (D-35 in [Designing for production scale](scale.md)). For a
workspace of your own nothing is published at the first start, and `catalog
store init` creates the store as a release step before any server starts.

### Run your own workspace in a container

```bash
cp .env.container.example .env.container      # then fill it in; git ignores it
[ -f model-profiles.json ] || echo '{}' > model-profiles.json
docker compose -f deploy/compose.workspace.yaml up
```

`deploy/compose.workspace.yaml` runs the image at <http://127.0.0.1:8083> on
the blank profile: your Azure SQL database, your models, and a catalog you
build. It reads its settings from `.env.container` at the repository root,
because it names that file, and never from `.env`. A container has no
Copilot sign-in, so there a person's own Copilot goes through
[Connect](../apps/catalog/README.md#connect-github-copilot-on-a-shared-server)
(`CATALOG_COPILOT=connect`), once `.env.container` holds a GitHub App's
settings; the sample's container turns it off.

- The app signs in to the database as a service principal
  (`CATALOG_AZURE_AUTH=service-principal`): Microsoft Entra checks a client
  secret, or a certificate and its private key, and the connection carries
  Entra's token. A container has no Azure CLI and no browser, so the `cli`
  and `browser` sign-ins of a checkout cannot work in one. In Azure the same
  image signs in as a managed identity (`managed-identity`) and keeps no
  credential. [Sign in as the app itself](azure_sql_workspace.md#sign-in-as-the-app-itself-a-service-principal-or-a-managed-identity)
  has the steps.
- A certificate and its key go in `certs/` at the repository root, which the
  container sees as `/certs`, read-only. Git ignores everything in that
  folder but its own `.gitignore`, and no build is sent it.
- The compose file itself fixes `CATALOG_PROFILE=blank`,
  `CATALOG_SOURCE=azure-sql`, `CATALOG_IDENTITY_MODE=demo`,
  `CATALOG_COPILOT=connect` and `IHUB_MODEL_PROFILES_FILE`. A line for one
  of them in `.env.container` changes nothing. Every other setting of
  `.env.example` can go in the file.
- `model-profiles.json` at the repository root is mounted read-only. It must
  exist; `{}` is a valid one that states nothing. Git ignores it.
- The catalog is kept in the volume `ihub-workspace_workspace`, apart from
  `data/` in the checkout, so a container and `uv run catalog serve` never
  write the same files.

To start from a copy of a workspace you already built with `uv run catalog
serve`, stop that server, then copy its files into the volume once, before
the first `up`:

```bash
docker compose -f deploy/compose.workspace.yaml run --rm --no-deps --user "$(id -u):0" \
    -v "$PWD/data/blank:/from:ro" app \
    sh -c 'mkdir -p /data/blank && cp -R /from/. /data/blank/ && chmod -R g+rwX /data/blank'
```

The copy runs as you, so it can read your files, and in group 0, which
`/data` belongs to; the `chmod` then lets the app's own user write them.
`data/blank` itself is only read.

### Check the image

```bash
uv run tools/container_check.py                    # build, then check on the sample
uv run tools/container_check.py production-like    # check on SQL Server instead
uv run tools/container_check.py all                # both
uv run tools/container_check.py --no-build         # check the image as built
uv run tools/container_check.py --keep             # leave the containers up afterwards
```

The check runs the image the way the compose files do, in compose projects of
its own (`ihub-check`, `ihub-check-production-like`) that it removes
afterwards, so the sample's catalog is not touched. The ports must be free:
8080 for the sample, 8081 and 8082 for production-like. It works with Docker
or Podman and needs the engine's `compose` command. It checks that:

- a build is sent no `.env`, `data/`, database file, key or dependency folder
  of the checkout (it copies the build context into a throwaway image and
  reads the list back);
- the image runs as user 10001, is labelled with this checkout's commit,
  refuses unknown callers by default and declares no health check;
- the image holds the ODBC driver and `libcurl`, which the driver loads to sign
  a service principal in to Microsoft Entra and does not declare as a
  dependency. An image built with `ODBC_DRIVER=none` is checked for
  saying so instead, and is not run on production-like. No check signs in to
  Entra itself: `catalog check-source` does, on your own database;
- as the user the image runs as, the app reads a service principal's
  certificate and key from two files made for the check; with no network, a
  service principal's sign-in says within seconds that Microsoft Entra is out
  of reach, and a managed identity's that no managed identity is here;
- with no network and nothing writable but `/tmp`, tokens are counted with
  the tokenizer, the embedding model in the image embeds a text and the
  Copilot runtime starts, signed in to nothing; for a part the build left
  out, the app estimates, holds no model, or says that it has no runtime;
- started with nothing configured, the app is up (`/healthz`) and answers 403
  to every API request, a chosen persona included;
- on the sample: the compose health check turns healthy, the port is published
  on `127.0.0.1` only, the UI and its script load, a question is answered over
  a server-sent event stream, only `/data` and `/tmp` can be written, and an
  edit is still there after the containers are removed and started again;
- on production-like: two apps started together on a store that does not
  exist yet publish the sample's catalog once, a question is answered in
  T-SQL through the ODBC driver, an edit made through one app is read through
  the other, the login the app reads the source with can read it and can
  neither change it nor see the store, and the database is on no port of this
  machine.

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
method for each configured model at `/api/status`: `tokenizer` or `heuristic`.

tiktoken downloads an encoding the first time it is asked for one, and sets no time limit on that
request. `TIKTOKEN_OFFLINE=1` stops it asking: an encoding is read from `TIKTOKEN_CACHE_DIR`, and one
that is not there is estimated at once, where the request would have waited for a network that does
not allow the address. The setting holds for the whole process, so a provider plug-in that loads an
encoding itself is refused the same way. The container image sets it. An estimate is corrected as a count is, by the profile's
safety margin at first and then by what the provider reported for earlier requests, so the run
limits below hold either way.

Set `IHUB_MODEL_PROFILES_FILE` to a JSON object keyed by the configured `provider:model`.
An alias can specify its underlying family independently of the wire API. This minimal example
selects an encoding and family for a deployment the app cannot tell by its name.

```json
{
  "openai:chat-large": {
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
model and a model behind a provider plug-in of one's own. The rates are
placeholders: use the ones in your contract.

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
  "own:chat-model": {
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
prefix. For any other provider, name the `family` whose
tokenizer is closest.

| Environment setting | Default | Scope |
| --- | ---: | --- |
| `ASSISTANT_INPUT_TOKEN_BUDGET` | Unset | Optional per-request input ceiling. Without a model window the input allowance is 32,768 tokens. |
| `ASSISTANT_TOOL_RESULT_RESERVE_TOKENS` | 2,048 | Context space reserved within a configured window for tool use. |
| `ASSISTANT_CONTEXT_SOFT_RATIO` | 0.75 | Fraction of input capacity at which optional context and older read results can be reduced. |
| `ASSISTANT_MAX_RUN_TOKENS`, `ASSISTANT_MAX_RUN_COST_USD` | Unset | Independent cumulative limits, including embeddings and estimated usage when a report is missing. |
| `ASSISTANT_MAX_MODEL_CALLS`, `ASSISTANT_MAX_TOOL_CALLS` | 8, 24 | Generation and tool invocations per run. Transport retries are tracked separately. The last model call of a turn that used tools is asked for the reply only (`tool_choice="none"`), so a turn that reaches the limit still says what it staged and what is left; if that call gives none, the reply lists what was saved and asks for "continue". |
| `ASSISTANT_MAX_CONTEXT_REFRESHES`, `ASSISTANT_MAX_CONTEXT_RETRIES` | 2, 2 | Fresh exchanges and retries after a provider context rejection. Provider context retries are capped at two. |
| `ASSISTANT_MAX_RUN_SECONDS` | Unset | Wall-clock limit shared with provider slot waits, timeouts and retries. |
| `ASSISTANT_MAX_REQUEST_BYTES`, `ASSISTANT_MAX_TOOL_RESULT_BYTES` | 4,194,304 and 6,000 | Encoded HTTP request body limit and byte limit for an individual recorded tool result. |
| `ASSISTANT_HISTORY_TURNS`, `ANSWERING_HISTORY_TURNS` | 3 and 5 | Latest turns of a conversation shown whole with a follow-up. 0 keeps and shows no history for that agent. |
| `ASSISTANT_HISTORY_TURN_TOKENS`, `ANSWERING_HISTORY_TURN_TOKENS` | 1,500 and 400 | Most one earlier turn counts for when shown again. |
| `ASSISTANT_HISTORY_TOKENS`, `ANSWERING_HISTORY_TOKENS` | 6,000 and 2,000 | Most the whole shown conversation counts for. |
| `IHUB_CONVERSATION_RETENTION_DAYS` | 30 | Days a conversation is kept after its last turn and an investigation after it was started, or `NEVER`. |
| `ANSWERING_SUMMARY` | true | Whether an answer may be summarized by the chat model. A summary takes at most 4 model calls and 6 queries of the rows, within the run limits above. |
| `POLARS_MAX_THREADS` | 4, or the CPU count when lower | Threads Polars uses to analyse an answer's rows for its summary. Read when the first frame is made. |
| `DESCRIBING_MAX_MODEL_CALLS`, `DESCRIBING_MAX_RUN_COST_USD` | 1,000 and unset | What one go of a model's fill-in of a data dictionary import may spend: model calls, and money when the chat model has a price. A go that reaches either ends there and keeps what it wrote; continuing it is a new go. |
| `INVESTIGATION_READS`, `INVESTIGATION_SECONDS` | 3 and 120 | What one investigation may do: definitions its agent may read beside those it is given (0 to 10), and how long it runs (10 to 600 seconds). |

Each dataset a fill-in describes is a run under the `ASSISTANT_*` limits
above, and the go as a whole has the `DESCRIBING_*` budget. An investigation has
the smaller of its own limits and those.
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
