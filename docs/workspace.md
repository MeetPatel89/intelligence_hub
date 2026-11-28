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
| `ihub-metiq` | Company settings, gateway headers, response parsing and provisional chat | [MetIQ plugin](../packages/ihub-metiq/README.md) |
| `ihub-vectorstore` | Vector validation, filters, scoring, atomic persistence and backend conformance tests | [Vector stores](../packages/ihub-vectorstore/README.md) |
| `ihub-observability` | Logging and recording sinks, content capture and completed-call records | [Observability](../packages/ihub-observability/README.md) |
| `ihub-retrieval` | Lexical ranking, index synchronization, dense scoring, fusion and lexical fallback | [Retrieval](../packages/ihub-retrieval/README.md) |
| `ihub-semantic` | Catalog model, SQL sources, proposals, publishing, assistant, planner and evaluation cases | [Semantic library](../packages/ihub-semantic/README.md) |
| `catalog-app` | FastAPI routes, service construction, environment mapping, CLI, React UI and end-to-end regression tests | [Catalog application](../apps/catalog/README.md) |

The distribution name contains hyphens. The Python import uses underscores.
The application imports as `catalog_api`. Each member has its own
`pyproject.toml`, `src/` and `tests/`. The app selects implementations.
The semantic library uses core and retrieval. Retrieval, vector storage,
telemetry and the provider kit each depend on core. MetIQ adds its codecs to
the kit through distribution entry points.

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

For a development checkout with all integrations, run this from the root.

```bash
uv sync --frozen --all-packages --all-extras
```

This includes the root development tools, all workspace members and their
extras. A narrower application installation uses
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

1. The UI under `apps/catalog/ui/src` sends the selected domain, change set,
   user and role to `catalog_api.app`. The API validates input and applies its
   role guard.
2. `ihub_semantic.store` constructs the published or draft `Model`. The
   assistant builds context from the selected element, dependencies, decision
   history and ranked documents. `ihub_semantic.retrieval.documents` creates
   catalog-specific records and applies the requested visibility scope before
   it calls the generic ranker.
3. The assistant's tool loop sends a neutral `ChatRequest` to the injected
   model. The protocol carries tool schemas, call IDs and results. The codec
   translates those to its vendor's wire format. Explain mode checks write
   tools before invoking them. The offline assistant exercises the same
   proposal and owner-question APIs.
   Keep returned assistant messages intact in the tool loop. Their opaque
   `provider_data` can contain continuation items required by reasoning models.
   The context budget includes this data and content capture treats it as
   part of the response.
   Initial context reserves room for tools and prioritizes recent conversation
   over optional search results. A large completed tool exchange can trigger
   a fresh exchange carrying recorded observations and mutation receipts.
   There are at most two restarts per turn. Active provider messages remain
   intact until that exchange completes. Run budgets distinguish prospective
   peak size, the current input estimate, and provider-reported token totals.
   The OpenAI Responses codec sends this history as ordered input items with
   `store: false`. It uses function `call_id` values to connect calls and
   results. The UI supplies text history when starting another HTTP request.
4. UI edits, YAML imports, SQL extraction and assistant proposals meet in
   `store.add_proposal`. Validation checks schema and references. A reviewer
   decides on proposals and publishes the change set. Publication records a
   version and updates certification and decision history.
5. For a business question, `planner.py` builds a typed plan, `compiler.py`
   resolves catalog references into SQL and `runtime.py` executes the query
   through the chosen source. The API returns both the results and their trace.

### Follow a workbench edit

`CatalogProvider` owns the editor and its last extraction. The per-profile
`<profile>.workbench` browser storage entry holds only SQL, dialect and question.
Findings and decisions live in memory. The query picker's saved entries come from
`model.elements.reference_query` in the selected domain and change set.

`GET /api/model` includes `cs_id` and a `draft_revision` fingerprint of the
model elements. Returning to the workbench checks the current revision. The
extract view refreshes findings after an option is staged or the revision
changes. A decision belongs to this query, domain and change set and uses
the finding kind, title and SQL spans so it can survive renumbering. The
server's finding ID serves a different purpose. It identifies the particular
query, finding and options the assistant is permitted to act on.

`POST /api/assistant` and `/api/assistant/context` accept an optional
`workbench` object with `sql`, `dialect` and `question`. The panel sends it
from the single-query editor. The full query counts against the required
context budget. Extraction and Technical catalog discovery use the backend's
configured source identity. Applying an extracted option writes to the
local catalog. [Semantic tool contracts](../packages/ihub-semantic/README.md#workbench-authoring)

## Configuration and data ownership

The historical catalog configuration is loaded when its `config.py` is first
imported. Set `CATALOG_HOME` or `CATALOG_DATA_DIR`, the profile and the source
before starting the Python process. The home supplies `.env` and the default
data directory. Exported variables take precedence. Installed applications
launched outside a checkout default to the current working directory.

The authoring database is `catalog.db` under the selected profile's data
directory. Licensing retains its original unsuffixed data path. The local
ClinVar and licensing sources have separate SQLite files. The blank Azure
profile stores authoring history locally and queries its configured database.
The packaged ClinVar CSVs and modeling evaluation cases live under
`ihub_semantic/assets`. The standalone producer fixture and its SQL generation
tools live under `samples/producer_licensing`.

Model configuration is read at application startup. FastAPI creates clients
and a transport once, then binds the service holder for each request. A new
embedding index lives in the profile's `vectors/` directory. It is derived
from the current model, including draft changes. Changing the endpoint or model
selects another collection. A deployment can rebuild that directory from its
catalog and source metadata. Keep the authoring database when replacing the
derived index. [Configuration variables and precedence](../apps/catalog/README.md)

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

For a new vector backend, implement the seven `VectorStore` operations and
run the shared conformance suite against a fresh store per test. Preserve
collection pins and complete a batch atomically. For a domain feature, test
model behavior with the fakes, and use the app regression suite for interactions
that cross SQL, HTTP, UI-facing response shapes or persisted state.

## Check a change

```bash
uv run tools/check.py
npm --prefix apps/catalog/ui run build
uv run python -m ihub_semantic.evaluate
```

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

Knowledge Studio uses the same catalog proposals, domain model, source adapters
and injected AI services as the workbench. Its workflow, immutable input
artifacts, revision guards, optional gateway identity and API routes are
documented in the [implementation and operations guide](knowledge_studio.md).
Run a disposable two-query workspace with
`uv run python samples/producer_licensing/studio_demo.py` after building the UI.
The dedicated browser check is `npm --prefix apps/catalog/ui run test:studio`.
