# ihub-semantic

The semantic catalog owns the catalog schema, authoring workflow, SQL compilation,
source adapters and modeling workflow evaluation. Install the `azure-sql` extra
to connect to SQL Server using ODBC and Entra authentication. The catalog app
selects that extra as a required dependency because its default source is
Azure SQL. Other library consumers can use SQLite with the base installation.

A `Model` represents one published version or draft. Editors submit proposals to
`store.py`. Validation and review precede publication. The planner proposes a
typed `SemanticQuery` and the compiler resolves its references against the catalog.
`runtime.py` executes that SQL through the selected source and records a trace.

## Object model

Objects follow [Apache Ossie](https://github.com/apache/ossie) (core-spec
`0.3.0.dev0`) wherever Ossie defines the concept. Ossie keys are used verbatim:
`name`, `source`, `primary_key`, `unique_keys`, `fields` with
`expression: {sql, dialects}`, `datatype`, `dimension.is_time`, `ai_context`, and
relationships with `from` (the many side), `to`, `from_columns` and `to_columns`.
Keys Ossie does not define are plain extra keys. Documents carry
`apiVersion: catalog/v2`. `models.py` holds the pydantic models and
`json_schema()` exports them.

| Layer | Kind | Notes |
|---|---|---|
| Business | `Domain`, `Concept` | A concept binds business meaning to catalog objects. |
| Logical | `Dataset` | Fields over one physical table. `filter` keeps some source rows. `distinct: true` keeps one row per distinct combination of the fields, after the filter, as in `SELECT DISTINCT`; counts, metrics, joins and key checks then see those rows. |
| Logical | `BaseQuery` | An Ossie dataset whose `source` is a reviewed SELECT. Its output columns are its fields, so it can be filtered, related and measured like a dataset. |
| Logical | `Relationship` | `cardinality` (`many_to_one`, `one_to_one`, `many_to_many`) and `join_type` (`left_outer`, `inner`) are extra keys. Grain behaviour follows from them. |
| Logical | `Metric` | An Ossie expression such as `COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A')`. `dataset` names its home dataset or base query. |
| Logical | `ValueMapping` | Business labels for stored codes. A field links to it by `value_mapping`. |
| Logical | `VerifiedQuery` | A vetted question and SQL that runs as written, in the shape of Snowflake's `verified_queries`. `parameters` declare `:name` placeholders with a reviewed default. An optional `semantic_query` is the typed equivalent, which validation compiles and compares but never executes. `status` is `draft`, `evidence`, `verified` or `retired`. |
| Logical | `Test` | A question with the answer the catalog must keep giving. |

`compiler.source_tree` is the single reading of a dataset or base query, so a
distinct dataset is de-duplicated everywhere. `RowsQuery.distinct` de-duplicates a
listing, and with `count` it counts distinct combinations of the chosen columns. An
aggregate over several distinct fields, such as `COUNT(DISTINCT a, b)`, is rejected
because SQL Server and SQLite cannot run it. `technical.key_check(dataset, fields)`
counts a dataset's rows and repeated key values, says whether the repeats are identical
copies and returns the most repeated values. When the repeats differ, `differences`
names the other fields that tell them apart, and whether one alone completes the key. `technical.datatype(sql_type)` maps a
source column type to an Ossie datatype. `technical.tables()` and
`technical.columns(table)` attach it to each column; `columns` reads metadata only.

`base_query.draft(sql, dialect, parameters)` prepares a new base query. It
reads the SELECT's output columns by running it as a subquery against the
active source, then proposes fields with `extract.discovered_field` and
datatypes inferred from sample values. It lists what stops the SQL being a base
query. Given a verified query's parameter declarations, it inlines their
defaults with `compiler.literal_sql`.

`ai_context` holds `synonyms`, `instructions` and `examples`. Label and
description stay the primary display and agent text, and `cards.py` builds the
text retrieval and the planner see from both. `expressions.py` parses Ossie
expressions with sqlglot, checks them against the portable subset (validated
against Ossie's conformance fixtures) and renders them for the source dialect.

Authored YAML refers to objects by bare name and to fields as `dataset.field`.
System addresses such as certifications and decisions use `refs.py`
(`dataset:licenses/fields/status`). `deps.py` is the single dependency walker
used by validation, rename, cards, Studio drafts and release receipts;
`deps.dependents(model, ref)` is its inverse. `removal.plan(model, kind, id)` says
what a deletion takes with it (a domain's objects, a dataset's relationships) and
what it leaves pointing at nothing. `removal.deleted` and `removal.restore` read
`element_history` to list published deletions and the bodies that bring them back.
`store.abandon_change_set` and `store.reopen_change_set` move a change set between
`open` and `abandoned` and log it in its `reviews`.

`files.py` writes and reads the catalog as one file per object
(`<domain>/<folder>/<name>.yaml`). The app's `catalog export|validate|diff|apply`
commands use it so a catalog can live in git and CI. SQLite change sets remain
the system of record. `upgrade.py` converts `catalog/v1` bundles, and
`migrate.py` upgrades a stored catalog in place after making a backup.
`store.require_current()` refuses to start on an older format.

### Apache Ossie export and import

`ossie.py` writes one strict Ossie document per domain (`export_domain`) and
reads one back (`import_document`) as objects ready for `files.propose`. Our
extra keys travel in `nonportable_extensions` under the `INTELLIGENCE_HUB`
vendor. Value mappings, verified queries, concepts and tests ride whole in the
model's extension, so a round trip changes nothing. A document from another
tool imports with the defaults the module docstring lists. The export report
counts what moved, and the import report lists the defaults applied and other
vendors' extensions it dropped. Ossie's field `label` is a categorization tag:
import keeps it as `ai_context.category` and export restores it. The pydantic
models mirror the vendored `ossie-schema.json`, and `test_ossie.py` compares
them.

## Typed contract

`semantic_query.py` defines what an agent may ask for. Its `SemanticQuery` is
a union discriminated by `type`:

- `rows`: a dataset or base query with columns, filters, `related` (EXISTS or
  NOT EXISTS across a relationship), `include` (columns across a
  relationship), `count`, `distinct`, `order_by` and `limit`.
- `metric`: metrics from one home dataset, with dimensions (home fields, or
  `other.field` along a many-to-one path) and an optional time `grain`.
- `verified`: a verified query by name, with parameter values.

Filters are an AND-list of `{field, op, values}`. The engine resolves
value-mapping labels to codes. `compiler.compile_semantic` builds one sqlglot
tree and renders it for the source dialect with bound parameters. The model
never writes executed SQL: the planner, the assistant's `run_query` tool and
`POST /api/ask` all go through this contract.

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
against `SemanticQuery`, then checks it with the catalog compiler. Provider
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
proposal store. Each reviewed query becomes a `VerifiedQuery`, and lowering
(`studio/modeling.py`) turns what it can express into catalog objects:
relationships for joins, metrics for counts (a column count becomes
`COUNT(x) FILTER (WHERE ...)`, a distinct-tuple count a base query plus a
`COUNT(*)` metric) and a `semantic_query` for the verified query. Approved
literal inputs become `:name` parameters whose reviewed value is the default.
Generated names describe what an object contains. Selective staging uses an
ordinary change set and records the generated bodies and proposal IDs owned by
each session. Only selected objects and their dependencies are merged into the
current draft. The standalone analyzer retains scoped SQLGlot evidence.
Checkpoints and immutable artifacts live in additional SQLite tables created
by `store.init()`. Published recipe execution requires an exact approval
receipt and current source bindings. The source adapter's `metadata(names)`
operation discovers specified tables and views without sampling their rows.
Studio uses `render_reviewed` for reference comparisons and approved execution.
Validation compares the reference result with the parameterized SQL and with the
compiled `semantic_query`, by typed values and column position.
On SQL Server it binds physical names while preserving the submitted T-SQL
expressions. Comparison reports record the input dialect and execution engine.
The [Studio guide](../../docs/knowledge_studio.md) includes the supported SQL
subset, validation semantics, role policy and runnable examples.
