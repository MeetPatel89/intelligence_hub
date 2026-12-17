# Working in Intelligence Hub

Start with the [workspace development guide](docs/workspace.md) for the package
map, request flow, configuration, tests and release process. The root README
contains runnable catalog walkthroughs. Each package README covers its public
API and operating assumptions.

Use Python 3.13 or newer and run uv commands from the workspace root. The
lockfile and shared development tools belong at the root. Runtime dependencies
belong in the member that imports them. Keep concrete provider selection in
`apps/catalog`. The semantic library receives its AI services by injection.

Plain `uv sync --frozen` includes Polars, which `ihub-semantic` requires to
analyse an answer's rows, and Azure SQL, Entra and PostgreSQL support because the app
depends on `ihub-semantic[azure-sql,postgres]` for its default source and its store. The semantic library
keeps those dependencies optional for other consumers. Use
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

Every assistant turn, every answer and every Knowledge Studio interpretation
and validation is recorded as a run by `ihub_semantic.runlog` into `runs.db`. Add a step with `tracing.span`, and put
what it read or wrote in the step's data with `tracing.attach`, never in the
live progress event. A run's `meta` must stay free of text: prompts, results
and other bodies go through `runlog.Content`. `IHUB_CAPTURE_CONTENT` keeps run
content unless it is false, `IHUB_RUN_RETENTION_DAYS` prunes it, and
`IHUB_RUN_RESULT_ROWS` limits the rows of an answer a run keeps. See
[Agent runs](apps/catalog/README.md#agent-runs).

Verify / ask and the modeling assistant keep conversations on the server
(`ihub_semantic.conversation`, `conversations.db`). A request joins one with
`session` and `turn`. Change what a follow-up is shown only in
`conversation.window`, and keep every store read bounded. A turn keeps the
question with a reply or a plan and its outcome, never result rows. The
`ASSISTANT_HISTORY_*` and `ANSWERING_HISTORY_*` settings limit size and never
refuse a request. See [Conversations](apps/catalog/README.md#conversations).

An answer's summary (`ihub_semantic.insight`) is written by the model from
figures of the rows, never from the rows. Hold an answer's rows as a frame only
through `ihub_semantic.frames`, the one module that imports Polars, and give
the model a profile or the output of a typed `FrameQuery`, each within its
budget. No SQL or code from the model runs over a frame. A summary never
changes or fails its answer, and what it wrote goes to the run record, not to
a conversation turn. See [Answer summaries](apps/catalog/README.md#answer-summaries).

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

Run `uv run tools/check.py` for import contracts, isolated package tests and
the complete regression suite. Run `npm --prefix apps/catalog/ui run build`
after changing the React UI. Update the owning package guide and the workspace
guide when an interface, environment setting or developer workflow changes.
