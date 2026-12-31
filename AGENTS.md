# Working in Intelligence Hub

Start with the [workspace development guide](docs/workspace.md) for the package
map, request flow, configuration, tests and release process. The root README
contains runnable catalog walkthroughs. Each package README covers its public
API and operating assumptions.

Use Python 3.14 or newer and run uv commands from the workspace root. The
lockfile and shared development tools belong at the root. Runtime dependencies
belong in the member that imports them. Keep concrete provider selection in
`apps/catalog`. The semantic library receives its AI services by injection.

Plain `uv sync --frozen` includes Polars, which `ihub-semantic` requires to
analyse an answer's rows, and Azure SQL, Entra and PostgreSQL support because the app
depends on `ihub-semantic[azure-sql,postgres]` for its default source and its store. The semantic library
keeps those dependencies optional for other consumers. It also includes the GitHub Copilot SDK and fastembed
with ONNX Runtime, through the app's `ihub-copilot` and `ihub-fastembed` plug-ins. Use
`uv sync --frozen --all-packages --all-extras` for every workspace integration.
Sync removes unselected packages. Selecting only `--package catalog-app` excludes
the root development tools. See the workspace guide for narrower installations.

OpenAI generation uses the Responses API. Select `openai:<model>` with
`OPENAI_BASE_URL` and `OPENAI_API_KEY`. The app maps historical
`LLM_MODEL` plus `LLM_BASE_URL` settings to the same `openai:<model>` provider.
The configured endpoint must serve `POST /responses`.
OpenAI embeddings use the separate `openai` embedder entry point.

`ChatModel` and `ChatRequest` are provider-neutral generation contracts.
Preserve returned assistant `Message` objects when extending tool-loop
history. The Responses codec replays their `provider_data` to carry forward
encrypted reasoning and function calls. Route generation and embedding usage through the semantic accountant.
Estimate opaque continuation state from retained output usage. Count HTTP bytes
separately for payload limits. Opt-in content capture includes continuation items. See the
[provider guide](packages/ihub-providers/README.md) for the wire contract,
state ownership and fixture-based verification.

A deployment has one chat model, or none, and one embedding model, set by
whoever configures it. A person may run their own requests on their GitHub
Copilot instead (`catalog_api.personal`, `ihub_copilot`): the choice is a row
for that person (`ihub_semantic.chat_choice`), and the request middleware binds
the deployment's services with the chat model replaced. Read the deployment's
own services from `request.state.deployment`. Never offer a person the
embedding model, choose no Copilot model for anyone, and keep `/api/status`
from asking Copilot anything. With `CATALOG_IDENTITY_MODE=demo` the Copilot is
the sign-in of the machine. A server uses no sign-in of its own: each person
connects their GitHub account through the deployment's GitHub App
(`catalog_api.connect`). Keep their tokens only through
`ihub_semantic.connections`, encrypted under `COPILOT_TOKEN_KEY`, and out of
every log, run record, telemetry event and error message. Accept what GitHub
returns only from the person who started, tell the page how it went in one of
`connect`'s fixed words, and renew a token only under the row's lease
(`connect.token`). Copilot offers no embedding model: `fastembed:<model>` runs
one inside the app (`ihub_fastembed`), and its default model and the Copilot
runtime are baked into the image unless its build left one out: offer nobody
their Copilot where `ihub_copilot.runtime_missing()` gives a reason. A test uses `ihub_copilot.testing.FakeSdk`,
a stand-in for GitHub (`connect.use_transport`) and a stand-in loader for
fastembed: none starts a runtime, signs in or downloads. See
[A person's own model](apps/catalog/README.md#a-persons-own-model) and D-36 to
D-38 in [Designing for production scale](docs/scale.md).

Every assistant turn, every answer and every Knowledge Studio interpretation
and validation is recorded as a run by `ihub_semantic.runlog` into `runs.db`. Add a step with `tracing.span`, and put
what it read or wrote in the step's data with `tracing.attach`, never in the
live progress event. A run's `meta` must stay free of text: prompts, results
and other bodies go through `runlog.Content`. `IHUB_CAPTURE_CONTENT` keeps run
content unless it is false, `IHUB_RUN_RETENTION_DAYS` prunes it, and
`IHUB_RUN_RESULT_ROWS` limits the rows of an answer a run keeps. See
[Agent runs](apps/catalog/README.md#agent-runs).

Ask and the modeling assistant keep conversations on the server
(`ihub_semantic.conversation`, `conversations.db`). A request joins one with
`session` and `turn`. Change what a follow-up is shown only in
`conversation.window`, and keep every store read bounded. A turn keeps the
question with a reply or a plan and its outcome, never result rows. The
`ASSISTANT_HISTORY_*` and `ANSWERING_HISTORY_*` settings limit size and never
refuse a request. A person reads and deletes only their own conversations
(`catalog_api.conversations`). An answer shown again is read from its run with
`runlog.recorded_answer`: keep it out of the turn, and let no other part of a
run leave `/api/runs`. Ask (`ui/src/pages/Ask.tsx`) names its conversation in
the address (`#/ask/<id>`): let the address decide which one is on the page,
and read an answer from its run only when it is shown. See
[Conversations](apps/catalog/README.md#conversations).

An answer's summary (`ihub_semantic.insight`) is written by the model from
figures of the rows, never from the rows. Hold an answer's rows as a frame only
through `ihub_semantic.frames`, the one module that imports Polars, and give
the model a profile or the output of a typed `FrameQuery`, each within its
budget. No SQL or code from the model runs over a frame. A summary never
changes or fails its answer, and what it wrote goes to the run record, not to
a conversation turn. See [Answer summaries](apps/catalog/README.md#answer-summaries).

An investigation (`ihub_semantic.investigation`, `catalog_api.investigations`)
answers a question about one published definition with an agent and skills a team
keeps in Git for GitHub Copilot. What a repository holds is data: `ihub_assets`
reads it by Copilot's rules and knows nothing of the catalog, no script of it
runs, no server it names is contacted, and that server's address, command,
headers and environment are never kept, shown or logged. Read GitHub only in
`catalog_api.github`, and of a repository only the branch that is listed for it
in the file `IHUB_REPOSITORIES_FILE` names. Ask `repositories.open_to` at each
request who may use a repository: that the app can fetch a file is no leave to
show it. A file asks for a read of the catalog and never grants one: decide what
a run may read in `investigation.tools` alone, and check it again at each call.
Plan only through `plan.make`, which the preview and the run both call, so that
its `fingerprint` stands for all that is sent. Give a run published definitions
and what kept check results leave open, never a draft, a row or a query of the
source. Say a rule an answer is checked against in `plan.RULES` too. A person
reads only their own investigations, and what one used and answered is withheld
once its repository is closed to them. A test uses a stand-in for GitHub
(`catalog_api.testing.GitHub`) and a scripted chat model. After a change to what
a run is told, run `python -m ihub_semantic.evaluate_investigations --llm`. See
[Investigations](docs/investigations.md) and D-41 to D-43 in
[Designing for production scale](docs/scale.md).

A field has an `expression` over its own source columns, or a `lookup` that
reads a field of a related dataset through one to three relationships that each
keep one row (`ihub_semantic.lookups`). Only `compiler.source_tree` writes a
lookup's SQL, as LEFT JOINs, and only for the lookups a statement names: pass the
model and the fields read to whatever reads a dataset (`technical`, `checks`),
and allow for a field without an `expression` wherever fields are read. A
calculation from another dataset's value is written on that dataset and looked
up. See [Lookup fields](packages/ihub-semantic/README.md#lookup-fields).

A typed query names a field bare, or as `dataset.field` the way the catalog
writes one, and a count's groups and a metric's dimensions may name a field one
relationship away that keeps one row. Read such a name only through
`compiler.resolve_field` and `compiler.normalize_fields`, and call
`normalize_fields` before anything reads a query that came from a model or a
caller. Say a rule the compiler enforces on a name in `semantic_query.NAME_RULES`
too, so a model is told it before it plans and not by a refusal. Read the names
of a stored query only through `deps.query_names`, which its dependencies and a
rename share: a new place a query can write a name is added there. Approvals and certifications are fingerprints over a query's
dependencies, so a change to what `deps.dependencies` returns needs the way
`earlier=True` gives one: what was recorded before must still read as it did.
See [Typed contract](packages/ihub-semantic/README.md#typed-contract).

The options of a reference query (`ihub_semantic.extract`) are staged only
through `extract.apply_options`, with the `draft_revision` of the draft they
were read from (`store.model_at`, `store.draft_revision`): it is compared
under the catalog's write lock, and the options are written together or not
at all. A query is read again whenever its draft changes, so measure a join
only through `technical.match_stats`, which keeps what the source answered
for `CATALOG_MEASURE_MAX_AGE_S`. Pass `reuse=True` where a query is read,
never where someone asked for a measurement. See D-28 and D-29 in
[Designing for production scale](docs/scale.md).

A catalog can start from a data dictionary (`ihub_semantic.dictionary`,
`catalog_api.dictionary_files`): a check that writes nothing, then one change
set, published at once or left for review. Publishing at once is the stated
exception to "machines propose, people accept". Whatever is published without
a person accepting it goes through `store.publish_change_set(..., marks=...)`
and stays `unreviewed` until someone reviews it: never publish for a person
by another path, and show the state only with the components of
`ui/src/trust.tsx`, as an icon with text. An import reads names, types and
keys from the saved schema and no rows from the source, never deletes, and
never writes over what a person reviewed. Tables ticked in the Technical
catalog are published together as such an import with no file
(`dictionary.picked`, kind `tables`): publish several datasets at once only
through it. A model filling gaps
(`ihub_semantic.gapfill`) is sent names, types, keys and written text, never
rows, writes only what nobody wrote, and spends a go's `DESCRIBING_*` budget
through the accountant, each dataset a recorded run. Say a rule its reply is
checked against in `gapfill.SYSTEM` too. See
[Start from a data dictionary](apps/catalog/README.md#start-from-a-data-dictionary)
and D-31 to D-34 in [Designing for production scale](docs/scale.md).

The app keeps its own state (catalog, runs, conversations, schema snapshot)
in SQLite files, or in the PostgreSQL or Azure SQL database `CATALOG_STORE`
names. Define a table once in `ihub_semantic.storage.tables` and write every
statement against these stores as a SQLAlchemy Core expression, never as SQL
text, so it runs on all three. What the databases do differently belongs in
`storage.engine`, and full-text statements in `storage.fulltext` alone. A server answers word searches from a
copy of the word index in its memory (`fulltext.Mirror`, bounded by `CATALOG_SEARCH_MEMORY_MB`): read and write
the index through `fulltext.current()` so the copy stays what the store holds. Give a read whose order shows an `ORDER BY`. Run
`packages/ihub-semantic/tests/test_storage.py` and `test_fulltext.py` and, for
a change to what is stored, the app suite with `CATALOG_TEST_STORE` on each server. See
[Where state is kept](packages/ihub-semantic/README.md#where-state-is-kept)
and [Check a change](docs/workspace.md#check-a-change).

Microsoft Entra signs the app in to Azure SQL, and `ihub_semantic.azure_auth`
is the one module that asks it for a token: as a person (`cli`, `browser`), or
as the app itself, a `service-principal` outside Azure (one proof: a client
secret, or a certificate and its private key) and a `managed-identity` on an
Azure resource. Each mode is one credential, never a chain that tries several.
Write no credential into a connection string, hold a private key in memory
only, and refuse settings that cannot work by name before any request. An
error names the setting to check and repeats nothing Entra or a file said. A
test answers Entra from a stand-in (`azure_auth.use_transport`) and never
signs in. See
[Sign in as the app itself](docs/azure_sql_workspace.md#sign-in-as-the-app-itself-a-service-principal-or-a-managed-identity).

A test never reaches real work. A process running tests does not read `.env`
and cannot open a store that was not made for tests, and nothing empties a real
store unless an operator asked (`ihub_semantic.scratch`,
`apps/catalog/tests/test_isolation.py`). Keep both true: open a store only
through `ihub_semantic.storage`, make a throwaway data directory with
`scratch.directory()`, call `storage.require_emptying` before deleting what a
store holds, and never make a test's safety depend on what is imported first.
For a script or command of your own, set `CATALOG_DATA_DIR` to a scratch
directory. See [Check a change](docs/workspace.md#check-a-change).

The app serves production databases: plan for 10,000 tables, 150,000 columns,
tables of 100M+ rows and a 500-dataset catalog. No request reflects the whole
schema or sends more than 500 bind parameters in one statement. Every source
statement has a time and row limit. Page loads and edits do bounded source work,
list endpoints page on the server, and prompt sections shrink to fit their
budget. Work that grows with tables, columns, rows or catalog elements needs a
scale check. Record what a change fixes or leaves in the register in
[Designing for production scale](docs/scale.md).

[How retrieval works](docs/retrieval.md) follows a question from search to
the prompt; its notebooks run in the suite, so save their outputs again
(`uv run tools/notebooks.py --write`) when a change alters what they show.

The app ships as one image (`Dockerfile`, `tools/image.py`) that holds no
settings and runs as it does in a checkout. The Dockerfile says what the image
is built from, versions included, and never where that is fetched: an image a
build starts from is a build argument with its public name for a default,
every other source an argument without a value, which leaves the tool its own
public source, and a machine names its own images and proxies in its own
`.env.build` (`.env.build.example` lists the names). A machine's image may
have another name, tag or user than the public one: say what an image must
hold as a check in the Dockerfile that stops the build with the reason, and
say who each stage runs as. Write no address in the Dockerfile or in a helper
of `tools/container`. `.dockerignore` admits
only what the build reads, and credentials reach a build as secrets alone. The image's ODBC driver is Microsoft's
wheel of it, locked with the other Python packages (`ODBC_DRIVER`): give a build no package repository or signing
key for it. Install a system package only in
`tools/container/system_packages.sh`, which a machine points at sources of its own, upgrade nothing a base
image holds, and trust no repository without its signature there. A container downloads nothing a build
could bake: the image sets `TIKTOKEN_OFFLINE` and `COPILOT_SKIP_CLI_DOWNLOAD`, a source may be `none`, and the app
does without that part and says so (`image.WITHOUT`). Keep it buildable by Docker and Podman alike, keep
`$` placeholders out of the compose files, and publish their ports on
`127.0.0.1` only. Run `uv run tools/check.py image` after changing the image
or a compose file. A check that a pipeline runs is a stage of
`tools/check.py`, named in `FAST` or `SLOW`: `.github/workflows/ci.yml` and
`azure-pipelines.yml` say only when and where the stages run, and name no
secret or private address, because the repository is public. See
[Container image](docs/workspace.md#container-image) and
[Pipelines](docs/workspace.md#pipelines).

The repository is public and says nothing of who runs the app. What belongs
to one deployment stays in files git ignores: its settings (`.env`,
`.env.container`), where its builds fetch from (`.env.build`, or the file
`IHUB_BUILD_SOURCES` names), a provider plug-in of its own (`plugins/`) and
its logo (`apps/catalog/ui/brand/`). Write no organisation's name, address,
product or person into a tracked file, a file name, a commit message or an
example, and describe a private network in general words. The `private`
stage (`tools/private_words.py`) compares tracked files, their names and
commits not yet pushed with a word list kept outside the repository
(`IHUB_PRIVATE_WORDS`, or `.private-words`): keep that list, and whatever is
on it, out of the repository, its commit messages and its logs. See
[Words that stay out of the repository](docs/workspace.md#words-that-stay-out-of-the-repository).

Run `uv run tools/check.py` for lint, the private word comparison, import
contracts, isolated package tests and the complete regression suite, or name
stages to run some of it (`--list`). Run `npm --prefix apps/catalog/ui run build`
after changing the React UI. Update the owning package guide and the workspace
guide when an interface, environment setting or developer workflow changes.
