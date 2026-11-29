# ihub-semantic

The semantic catalog owns the catalog schema, authoring workflow, SQL compilation,
source adapters and modeling workflow evaluation. Install the `azure-sql` extra
to connect to SQL Server using ODBC and Entra authentication. The catalog app
selects that extra as a required dependency because its default source is
Azure SQL. Other library consumers can use SQLite with the base installation.

A `Model` represents one published version or draft. Editors submit proposals to
`store.py`. Validation and review precede publication. The planner produces a
typed plan and the compiler resolves its dataset, field and relationship references.
`runtime.py` executes that SQL through the selected source and records a trace.

The public ClinVar snapshot and the modeling evaluation cases ship inside the wheel.
The source databases, catalog history and credentials belong to the deployment.
See the repository README for profile setup and the end-to-end walkthrough.

## Workbench authoring

Pass `workbench={"sql": ..., "dialect": ..., "question": ...}` to
`assistant.chat` to discuss the editor's query. The context builder includes
this section in full or stops the model call if required context exceeds the
budget. An empty catalog or an active domain with no datasets gets guidance
for the first authoring step. Local catalog context remains available if the
source cannot be discovered.

- `parse_reference_query` defaults to the workbench SQL and question.
  An explicit dialect overrides the editor dialect, which defaults to the source
  dialect when absent. The result includes findings, text evidence, SQL spans,
  indexed options and the role that confirms each assistant proposal. Use
  `title` to focus on a specific finding or `next_offset` to read more findings.
- `apply_extraction_option(finding_id, title, option_index)` extracts the last
  parsed query again against the current draft in the active domain. A stale
  ID, title or invalid index yields a tool error before any write. The tool
  chooses the proposal bodies on the server. It uses the same
  `extract.apply_option` transaction as the HTTP route. Every proposal for
  one option is staged together. Assistant options default to developer
  confirmation when the extractor specifies no role. Explain mode refuses
  this tool. Follow-up turns begin with fresh workbench context.
- `list_source_tables` returns names, row counts and dataset mappings.
  `describe_table` returns discovered columns, keys and references for one
  table. For paged results, pass `next_offset` back as `offset`.

`accounting.run` scopes a `TokenAccountant` to an assistant turn, planner invocation or Studio artifact.
Nested retrieval and metered embedding batches contribute to the same run. Studio queries in a batch
remain independent. Standalone retrieval creates its own run. Each provider attempt uses the remaining
run deadline. An in-flight source tool can finish before the workflow checks its deadline again.

The accountant seeds its local correction from the most recent 200 eligible ledger samples per model,
operation and counting method. Until 20 samples exist, it uses the configured prior. The learned p95
ratio replaces the prior and is clamped to the profile ceiling. For an intact assistant exchange,
the last reported input anchors the next estimate. New text and estimated retained output are added
once. After compaction, a fresh estimate includes a separate allowance for each opaque message.
Missing output usage falls back to historical p95 output, then the profile reserve.

At 75% of capacity the assistant drops optional context and can shorten completed read results.
At the hard limit it can restart from saved observations and write receipts, then trim earlier history.
Active assistant messages and tool call IDs stay paired. A provider context rejection can trigger at
most two compact-and-retry attempts. Oversized required evidence remains available in the draft.

Catalog initialization adds the `model_calls` table and indexes to existing SQLite catalogs. Rows contain
numeric measurements, feature, model, run, actor, domain and sanitized error class. Prompts, SQL,
continuation payloads and returned source records are excluded. Per-call measurement is available even
if a later step stops. Assistant records link to those calls through their existing run ID. Version 2 of
the assistant budget includes estimates, usage, soft and hard limits, compactions and the stop reason.
Historical run records keep their original units. [Budget settings and replay](../../docs/workspace.md#token-accounting-and-run-limits)

## Embedding the catalog in another application

The domain imports model and vector contracts from `ihub_core` and ranking
from `ihub_retrieval`. It reads deployment paths and the historical
`CATALOG_*` settings in `config.py`. Select those settings before importing
catalog persistence modules. Importing `ihub_core` or a provider codec has
no catalog configuration side effects.

Use `with ai.use(ai.Services(chat=model, embedder=encoder, store=vectors)):`
around a request or test to supply implementations. Nested contexts restore
the previous services on exit. The assistant enters its native tool loop when
the model supports tools. The planner requests a JSON object, validates it
against the typed plan, then checks it with the catalog compiler. Provider
errors give the assistant a categorized reply and the planner a rule-based
fallback. The backend logs the exception. Human review and the proposal
pipeline apply to every model.

The catalog application selects OpenAI Responses with `IHUB_CHAT_MODEL=openai:<model>`.
Historical `LLM_MODEL` plus `LLM_BASE_URL` settings also select Responses.
The provider implements the neutral `ChatModel` contract. The assistant keeps each
returned message intact during its tool loop, including opaque `provider_data`
needed for reasoning continuation. The accountant estimates its retained tokens from output usage.
The Responses provider uses `store: false` and application-owned history.
The UI sends text history on subsequent HTTP requests, while each request's
tool loop retains complete provider output. The planner's JSON-object request
maps to Responses `text.format` through the selected codec.
[Application configuration](../../apps/catalog/README.md#model-selection-and-startup) ·
[Provider continuation contract](../ihub-providers/README.md#openai-conversation-state)

`python -m ihub_semantic.evaluate` runs the bundled cases offline in a
subprocess against a disposable catalog. With `--llm`, the worker resolves
the installed application's `ihub.semantic_wiring/catalog` entry point
after selecting its temporary data directory. This keeps evaluation usable
from the domain wheel and lets the application own live provider selection.

## Query-first builder

`ihub_semantic.studio` supports individual queries and durable batch sessions over the existing
proposal store. Its version-one query definition extends `reference_query`.
Rules and business concepts share normal catalog history and YAML export.
Selective staging uses an ordinary change set and records the generated bodies and
proposal IDs owned by each session. Only selected objects and their dependencies
are merged into the current draft. `count_non_null` binds the counted column and
its metric-specific population filters. The standalone analyzer retains scoped SQLGlot evidence. The compiler binds
approved fields, vocabularies, predicates, matching rules and metric grain.
Checkpoints and immutable artifacts live in additional SQLite tables created
by `store.init()`. Published recipe execution requires an exact approval
receipt and current source bindings. The source adapter's `metadata(names)`
operation discovers specified tables and views without sampling their rows.
Studio uses `render_reviewed` for reference comparisons and approved execution.
On SQL Server it binds physical names while preserving the submitted T-SQL
expressions. Comparison reports record the input dialect and execution engine.
The [Studio guide](../../docs/knowledge_studio.md) includes the supported SQL
subset, validation semantics, role policy and runnable examples.
