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
| Logical | `Dataset` | Fields over one physical table or view. `filter` keeps some source rows. `distinct: true` keeps one row per distinct combination of the fields, after the filter, as in `SELECT DISTINCT`; counts, metrics, joins and key checks then see those rows. A field may look a value up in another table with a scalar subquery written for `ANSI_SQL`. Datasets are the only tabular object: SQL that reads several tables is a verified query, or a database view a dataset then reads. |
| Logical | `Relationship` | `cardinality` (`many_to_one`, `one_to_one`, `many_to_many`) and `join_type` (`left_outer`, `inner`) are extra keys. Grain behaviour follows from them. |
| Logical | `Metric` | An Ossie expression such as `COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A')`. `dataset` names its home dataset. |
| Logical | `ValueMapping` | Business labels for stored codes. A field links to it by `value_mapping`. |
| Logical | `VerifiedQuery` | A vetted question and SQL that runs as written, in the shape of Snowflake's `verified_queries`. `parameters` declare `:name` placeholders with a reviewed default. An optional `semantic_query` is the typed equivalent, which validation compiles and compares but never executes. `status` is `draft`, `evidence`, `verified` or `retired`. |
| Logical | `Test` | A question with the answer the catalog must keep giving. |

`compiler.source_tree` is the single reading of a dataset, so a
distinct dataset is de-duplicated everywhere. `RowsQuery.distinct` de-duplicates a
listing, and with `count` it counts distinct combinations of the chosen columns. An
aggregate over several distinct fields, such as `COUNT(DISTINCT a, b)`, is rejected
because SQL Server and SQLite cannot run it. `technical.key_check(dataset, fields)`
counts a dataset's rows and repeated key values, says whether the repeats are identical
copies and returns the most repeated values. When the repeats differ, `differences`
names the other fields that tell them apart, and whether one alone completes the key.
`key_check`, `technical.profile` and `technical.sample_values` read the first
`config.CHECK_MAX_ROWS` rows of the table or dataset (`max_rows` overrides it) and return
`rows_limit` and `truncated`, so their cost does not grow with the table. `checks.data_issues(model, only=None, rows=None)` runs the data checks behind
`validation.validate_data`: primary key uniqueness, values without a mapping and declared
many-to-one or one-to-one cardinality. Each reads at most `rows`
(`config.CHECK_MAX_ROWS`, `CATALOG_CHECK_MAX_ROWS`) rows of a dataset, after its filter
and de-duplication. A violation found there says so, and a dataset or relationship whose
check reached the limit gets an `info` issue saying how many rows were checked.
`checks.plan(model, about=None, kinds=...)` lists the model's data checks and tests,
or those about some refs, each with a content key: a digest of the definitions it
reads and of the saved fingerprints of its tables (`SqlSource.saved()`). It reads no
data. `checks.cached(plan)` returns the results kept under those keys in the
snapshot file and the checks without one; `checks.run(plan, budget_s)` runs checks
in order, keeps each result and starts none after the budget
(`config.CHECK_BUDGET_S`), reporting each as a `progress` step. `checks.summary`
counts what is pending. `checks.affected(published, plan)` keeps the checks of a
draft whose key the published model lacks: what a change can alter, which change
set review, publishing and Knowledge Studio validation run. Kept results are dropped after 30 days, and
`seed.reset()` clears them with the demo data. A test's key covers what it
references and the datasets and value mappings behind them; a change elsewhere in
its domain that alters how its question is routed shows when the checks run again.
`technical.match_stats(left, right, pairs, max_rows=None)` measures a join in three
statements, with no correlated subquery; `dataset_match_stats` and `table_match_stats`
read each side's first `CHECK_MAX_ROWS` rows and report `left_truncated`,
`right_truncated`, `right_rows` and `rows_limit`. `technical.datatype(sql_type)` maps a
source column type to an Ossie datatype. `technical.table_page(model, domain, query=, offset=, limit=,
published=)` returns one page of source tables (at most `PAGE_LIMIT`, 200) searched by
table name and then column name, with each table's column count, row count and binding,
the matching total, the domain's published and draft counts over the schema, and the
discovery status. `technical.table_detail(name, ...)` returns one table with its columns
and keys. They and `technical.columns(table)` attach the datatype to each column; `columns`
reads metadata only. Nothing lists every table with its columns and row counts at once.

The source adapter reads structure into a saved snapshot (`schema_store`,
`source_schema.db` in the source's `cache_dir`, which `active_source()` sets to the data
directory). Discovery reads one fingerprint per table and view in one statement, then
reflects only the objects whose fingerprint changed, in batches of
`CATALOG_DISCOVERY_BATCH` names, each statement limited by
`CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S`. One connection reads every batch unless
`CATALOG_DISCOVERY_WORKERS` asks for more, each with its own. A batch that times out
is halved; a single table that still times out is skipped and reported. SQL Server
foreign keys are read from `sys.foreign_key_columns`, because SQLAlchemy's query costs
seconds per batch at scale. [Schema discovery](../../docs/scale.md#schema-discovery) Every batch is saved as it finishes, so a discovery stopped by
`CATALOG_DISCOVERY_BUDGET_S`, a failure or a restart resumes where it was, and a
restarted server reads the file instead of the source. One discovery runs at a time.

Request paths never reflect the whole schema. `snapshot(wait_s)` (and
`db.source_schema()`) returns the saved tables as a `schema_store.Tables`: a sequence,
sorted by name, that parses a table from its saved JSON when it is read. Index it for a
page, iterate it to walk the schema, and use its `names` and `tag` (the snapshot's
revision) without parsing anything. Each table read is the reader's own. The snapshot
holds the schema once, as that JSON, and keeps nothing parsed, so derive what a path
needs of the whole schema once per `tag` (as search and the technical page's name index
do) instead of holding the tables. When they may be
stale it checks the fingerprints and starts a background discovery for what changed.
SQLite notices a change from the file itself; Azure SQL checks at most once a minute and
serves the saved schema while a change is read. While the first discovery runs it
raises `SourceNotReady` with the progress; a listing that times out raises
`SourceTimeout`; any other failure is raised again for a minute before discovery is
retried. `table(name)` (or `db.source_table`) returns one table as a copy, and on Azure
SQL looks up a table created since the last check. `metadata(names)` reads the named
objects' fingerprints in one statement and reflects only the changed ones, so it is
current and bounded by the names. `discover()` refreshes and returns a copy the caller
may change; it blocks while reading, so request paths do not call it.
`discovery_status()` reports the state (`empty`, `reading`, `ready`, `partial` or
`error`), tables done of total in the current pass, counts of what is saved, when it
was read, how long that took and its slowest batch. `scale()` counts the schema's
tables, views and columns and its widest table in one catalog statement.
`time_discovery()` reads the whole schema again into memory, leaving the saved
snapshot alone, and returns that read's status, for tuning the batch size. None of these count rows. `row_counts()` returns `{table: rows}` in a separate call; a table left out
has no known count. Azure SQL reads the rows the engine records in `sys.partitions` (heap
or clustered index, summed over partitions) in one query that needs no grant beyond seeing
the table, and sets `row_counts_estimated`. The figure can lag in-flight changes. SQLite
keeps no row statistics, so it counts exactly within a shared `ROW_COUNT_BUDGET_S` (2 s)
and leaves the remaining tables out once the budget is spent. `row_counts(names)` counts
only the named tables (on Azure SQL in statements of at most `CATALOG_DISCOVERY_BATCH`
names), which is what `table_page` and `table_detail` ask for. They attach `row_count`
(or `None`) and `row_count_estimated`. A failed count leaves the
counts empty instead of failing the listing. `COUNT(*)` evidence in extraction counts its
one table within the query budget, so it is always exact.

The source adapter's `foreign_keys(tables=None)` (or `db.source_foreign_keys()`) lists
declared foreign keys from the snapshot, with one entry per constraint, or only the keys
that start or end at one of `tables`:
`{name, table, columns, ref_table, ref_columns, unique}`, with columns in
constraint order. `unique` says the key columns include the table's primary key,
a unique constraint or an unfiltered unique index. SQL Server reports unique
constraints as unique indexes. Keys to other schemas are left out. `discover()` keeps its flattened
`foreign_keys` pairs unchanged, because release receipts fingerprint that
output. `extract.discovered_relationships(model, dataset, constraints)` turns
the constraints that link a dataset to other raw datasets in its domain into
relationship bodies. The holder of the key is `from`, and cardinality is
`one_to_one` when the key is `unique` or its fields include the holder's whole
`primary_key`, else `many_to_one`. It skips self-references, keys whose columns
no longer have a field reading them unchanged, and pairs the model already
relates on the same fields, whatever that relationship's cardinality.
`extract.seed_relationships` stages them. The publish route and `apply_option`
call it once, when a table becomes a dataset.

`Model.join_signature(rel)` identifies a relationship by its two datasets and
matched field pairs, regardless of direction. `Model.relationship_joining(a, b,
pairs)` finds the relationship with that signature. Validation reports a second
relationship with the same signature as an error.

`ai_context` holds `synonyms`, `instructions` and `examples`. Label and
description stay the primary display and agent text, and `cards.py` builds the
text retrieval sees from both. A value mapping's card (`cards.mapping_cards`)
tells each label with its stored codes, the synonyms people use and its
description, then the fields that use the mapping; one too long for the
embedding input is told in parts, as a wide source table is. `cards.planner_context` builds what the LLM planner
sees, in whole lines within `PLANNER_CONTEXT_TOKENS`: it takes the `question` to
keep the fields it names whole when a dataset is too wide to describe in full,
and ends each shortened list with how many it omitted. Detail follows relevance.
A described dataset's fields are told with their synonyms, key mark and examples,
and at most `VALUES_SHOWN` values with each value's synonyms, the ones the
question names first. The values the question names are resolved by lookup
(`values.bind`) and told ahead of the datasets with the codes to filter on.
`matched`, the other cards the question matched in `routing.rank_datasets`, puts
those metrics, relationships and concepts first in their lists with their
description, synonyms and instructions.

`cards.ATTRIBUTE_USE` declares how answering uses every attribute of every kind:
`search` (in a card dataset ranking or verified-query matching searches),
`prompt` (told to the LLM planner when its object is described or matched),
`resolve` (looked up to turn words into stored codes), or a sentence saying why
it is left out, as physical SQL and ownership records are.
`tests/test_attribute_coverage.py` walks the pydantic models and fails on an
attribute the table does not name, then builds a catalog in which every text
attribute is a word of its own and holds each declaration to where that word
turns up. Names, references, flags and SQL are declared and not checked by word. A release receipt does not cover a verified query's label, description or
`ai_context`, nor the `ai_context` of the datasets and fields it reads
(`studio/provenance.signed_body`), so guidance can improve without a new approval. `expressions.py` parses Ossie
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

`store.published_model()` and `store.draft_model()` return a parsed model kept
under revision counters that triggers raise on every write to `elements`,
`versions` and `proposals`, so repeated reads query and parse nothing and a
write from another process is seen at once. Each call returns a model of its
own, built from kept bytes, which the caller may change. Change sets, questions,
problem reports, decisions, revisions and versions are read a page at a time
with `store.page_*`, which return `{items, next, total}`; `store.list_*` return
the newest page. `store.certification_status(model, kind, id)` reads one
element's certifications and returns its state and that of its fields;
without them it covers the whole model. [Catalog store](../../docs/scale.md#catalog-store)

Format 4 removed the base query kind. `upgrade.retire_base_queries` turns a base
query over one table into a dataset of the same name (`upgrade.dataset_from_select`).
Any other becomes a draft verified query that keeps its SQL, and the relationships,
metrics and tests that depended on it are removed. The migration rewrites published
elements, history and every change set's proposals, re-signs receipts that were
valid, and writes a report beside the backup; `dry_run=True` reports without
writing. YAML, v1 and Ossie imports apply the same rule to SELECT sources and
reject SQL that cannot become a dataset.

### A join whose key comes from two datasets

A relationship matches fields of two datasets, and a typed query reaches the
datasets one relationship from its home. A lookup keyed by fields of two tables
fits both when the table between them carries the other's part of the key. Here
a codebook is matched on the code of a line of authority (LOA) and the state of
its license:

```sql
FROM PRODUCER_LICENSES a
JOIN PRODUCER_LOA b ON a.AGENT_AGENCY_LIC_ID_C = b.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses c ON b.PROMPT_BUS_CODE = c.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = c.State
```

An LOA has one license, so the LOA dataset reads the license's state as a field
of its own, and the codebook is then one relationship from it:

```yaml
kind: dataset
name: producer_loa
source: PRODUCER_LOA
fields:
  - name: license_state
    label: License state
    expression:
      dialects:
        - dialect: ANSI_SQL
          expression: >-
            (SELECT x."LIC_JURIS_ID_C" FROM PRODUCER_LICENSES AS x
            WHERE x."AGENT_AGENCY_LIC_ID_C" = t."AGENT_AGENCY_LIC_ID_C")
---
kind: relationship
name: loa_in_codebook
from: producer_loa
to: reged_loa_codes_licenses
from_columns: [prompt_bus_code, license_state]
to_columns: [reged_loa_codes, state]
cardinality: many_to_many
```

The join is a `RowsQuery` on `producer_loa` that includes the license and the
codebook, each through its relationship. The subquery must yield one value, so
its match has to be a key of the table it reads (here the license ID): declare
it as that dataset's `primary_key` or one of its `unique_keys`, which the data
checks test. Where the match is not a key, or the lookup needs more than
equalities, keep the SQL as a verified query or read a database view.

SQL Server leaves a looked-up field that a query does not use out of its plan.
One that is used costs a seek into the looked-up table for each row read, so
that table needs an index on the matched key, and a filter on the looked-up
field is applied after the lookup: filter the license through its relationship
instead (`include` or `related` with `where`). See D-25 in
[Designing for production scale](../../docs/scale.md).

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

## Answering a question

`runtime.ask` answers in this order:

1. **Verified queries.** An exact approved wording runs that verified query
   (`studio/consumption.select_recipe`). Otherwise retrieval ranks the verified
   queries, and up to three close ones come back as `suggestions`: a wording that
   shares at least two key terms with the question and covers most of its own
   terms, or an embedding similarity of at least 0.5. The response keeps an
   `error` key. The caller runs a suggestion with `verified_query=<name>` or
   declines with `route="catalog"`. A verified query runs only with a release
   receipt for its current definition (`consumption.gate`); in a change set,
   `drafts=True` lets developers and reviewers run draft verified queries,
   answered as planner `draft_recipe` with `approved: false`. `ask_query` applies
   the same gate to a typed `verified` call.
2. **Datasets.** `routing.rank_datasets` searches the cards in scope that say
   something about a dataset and reads the best `ROUTING_HITS` (200) of them:
   dataset and field cards, and the cards of the metrics, value mappings,
   relationships and concepts that point at a dataset
   (`routing.targets`: a metric's home, the fields that use a mapping, a
   relationship's two sides, a concept's bindings).
   So a question that names a dataset only by a metric's synonym, a value's
   synonym or a concept's term still reaches it. Words are read and
   ranked by `ihub_retrieval` (BM25F) from the word index the store keeps
   (`storage.fulltext`): a card is searched as what the object is called
   (its label, name and synonyms), what the card says and the example
   questions it gives (`cards.search_parts`), and the words a question is
   asked with ("how many", "show me", "are there") are left out, so they
   cannot outvote the words it is about. A dataset scores its best word
   and meaning match among the cards credited to it, relative to the top; a
   relationship counts for half with each side. Datasets within
   `DATASET_TIE_MARGIN` (10%) are tied and the one the question names earliest
   wins. `matched` lists the other cards that matched, for the planner. With no match, the named dataset, the identifier-default
   dataset or the first dataset answers, with a note. Every answer carries
   `routing` with the decision, the choice, the reason and the candidates. The
   ranking keeps the best `CANDIDATES` (50) datasets, the chosen one among them,
   and `total`, the number in scope; a question nothing answers names eight
   datasets and counts the rest.
3. **Planning.** `planner.plan_question` uses the LLM planner when asked and a
   chat model with JSON output is configured; otherwise the rule-based planner.
   The rules apply identifiers, the values the question names and explicit dates (`dates.py`:
   "between 1st September 2025 and 31st December 2025", "after 2025-03-01",
   "in March 2024") to the one date field the question names or the dataset has,
   and say in the notes what they could not apply. The LLM planner sees the top
   four ranked datasets in full, with field types, codes and AI context, and
   today's date; a plan that fails to parse or compile is sent back once with
   the reason, which for a plan that does not fit the schema names each field
   at fault (`semantic_query.rejection_reason`). A key the model sends as
   `null` is read as left out when its field has a default and null is not one
   of its values. Either planner can decline: the model by answering
   `{"type": "none", "reason": ...}`, which is final and not handed to the
   rules, and the rules when no catalog text matched, no dataset is named and
   no condition was found. Both raise `planner.Unanswerable`, which `ask`
   returns as an error with `unanswerable: true` and the domain's `examples`.

`values.py` finds the values a question names. `values.lexicon(model)` indexes
every label, synonym and stored code of every value mapping once for a catalog's
content, with the fields that use each mapping. `values.bind(question, model,
base, consumed)` yields the ones `base` or a dataset one relationship away can
filter on, longest phrase first, each part of the question read once. Labels and
synonyms match in any case, a code as written and only from two characters, and
a phrase only as whole words. Both planners read it, so a word means the same
to each.

`tracing.py` records a run while a `collect()` block is active and does
nothing otherwise. A record holds timed steps, each with a kind (`step`,
`context`, `model`, `tool`, `retrieval`, `sql`), short facts in `detail` and
the bodies it read or wrote in `data`; every model and embedding call with its
request and response; every retrieval candidate; and what the planner model
saw and returned. `export` returns the part a developer sees with an answer,
without bodies.

### Recorded runs

`runlog.record(agent, account, user=..., session=..., input=...)` wraps one
run of the modeling assistant (`assistant`), the answering agent (`answering`)
or Knowledge Studio (`studio`) and stores its record through `run_store.py`,
in `runs.db` on SQLite or the configured database
([Where state is kept](#where-state-is-kept)). `transport="background"` marks work that no request waits on. The run is added as `running` when it begins
and completed when it ends, with the status the wrapped code gives it through
`run.finish(status, output)`. An exception that leaves the block is recorded
as `error`, `stopped` or `limit` and raised again. Code that handles a failure
itself and carries on calls `runlog.fail(error)` so the run still shows it. A
recorder inside another does nothing, and storing never fails a run.
`studio.workflow` records one run for each query it interprets, each in its
own thread and context, and one for a validation.

A stored run has a row of facts to list and filter by, a `meta` document and
its `content`. `meta` holds no text: steps, calls, usage, limits, names of
tools and datasets, sizes and statuses. Each prompt, message, tool argument,
tool result, SQL statement and error message is replaced there by a reference
with its size, `{"$text": key, "chars": n}` or `{"$json": key, "bytes": n}`,
and stored once in `content` under that key, so a system prompt sent on every
call of a run is stored once. With `Services.run_content` false, or after
`run_store.prune(days)`, a run has no `content` and is otherwise the same.
`Message.provider_data` is never stored, only its size.
`runlog.answer_summary(result, keep)` keeps the rows of an answer as one body:
every row, or the first `Services.run_result_rows`, and never more than
`runlog.ROWS_LIMIT` characters, and the answer's summary with them when it has
one. `seed.seed_catalog` clears the runs with the catalog.

`progress.py` reports a run to a person waiting on it, as it happens. Inside
`progress.listen(callback, cancelled)` each step sends
`{"type": "step", "id", "state": "start", "label", "depth", "detail"?}` and,
when it ends, the same `id` with `state` `done`, `error` or `stopped` and
`duration_ms`. Text the model writes while working arrives as
`{"type": "thought", "source": "note" | "reasoning", "text"}`. Trace spans
report their names only, never their details, so answer stages are safe to
show any role. The modeling assistant reports context gathering, each model
call ("Thinking") and each tool with a label from `assistant.TOOL_LABELS` and
its distinguishing argument. Setting `cancelled` makes the assistant stop
before its next model or tool call with `stop_reason: "stopped"`, keeping
proposals already saved. Without a listener these calls do nothing.

### Conversations

`conversation.open(agent, session, turn, user, question=...)` ties one turn to
its stored conversation and returns a `Thread`: the turns asked before it, and
`complete(...)` to keep what came of it. It returns None when the request names
no turn or the agent's history is off. `runtime.ask(..., history=thread)` and
`assistant.chat(..., session=..., turn=...)` read a follow-up with those turns.

`conversation.window(units, budget, measure, room=...)` is the whole policy for
what is shown again: the latest turns whole, a few before them as excerpts,
the rest counted, within a `budgets.HistoryBudget` (`turns`, `turn_tokens`,
`tokens`). Replace it to summarize or to keep a memory. `Services` takes
`assistant_history` and `answering_history`; without them the budgets come
from `ASSISTANT_HISTORY_*` and `ANSWERING_HISTORY_*`.

Conversations are stored through `conversation_store.ConversationStore`: `begin`
reserves a turn atomically in the order asked, `finish` keeps its outcome only
for the newest attempt, `earlier` reads a bounded number of turns, `get` reads
one, and `prune` and `clear` remove them. A turn's `continued` says its plan
depended on the turns before it; `conversation.stored_turn` reads a person's
turn for code that must know, such as saving a test. The default,
`SqlConversationStore`, keeps them where the deployment keeps its state (see
[Where state is kept](#where-state-is-kept)): the file `conversations.db` on
SQLite. Every write takes the store's one-writer lock and waits at most a
second for it. Supply another implementation as `Services.conversations`.

## Typed contract

`semantic_query.py` defines what an agent may ask for. Its `SemanticQuery` is
a union discriminated by `type`:

- `rows`: a dataset with columns, filters, `related` (EXISTS or
  NOT EXISTS across a relationship), `include` (columns across a
  relationship), `count`, `distinct`, `order_by` and `limit`.
- `metric`: metrics from one home dataset, with dimensions (home fields, or
  `other.field` along a many-to-one path) and an optional time `grain`.
- `verified`: a verified query by name, with parameter values.

Filters are an AND-list of `{field, op, values}` on any field. On a field with a
value mapping, `planner.hold_values` holds `in`, `not_in`, `eq` and `ne` to the
mapping's stored codes before a model's plan or a caller's typed query is
compiled: a label or synonym becomes its codes, a code in another case becomes
the code when only one matches, and any other value is used as written with a
note, since a mapping can be incomplete. For a model's rows plan the notes also
name a value the question says that no filter uses; nothing is added to the
plan. When a model's plan finds nothing, `planner.written_as_given` names the
text it compared with a field that lists no values, since the model had nothing
to choose a stored value from. The compiler binds values by the field's data
type: ISO dates for date fields (a date alone on a date-time field means the whole
day), numbers for numeric fields, true or false for booleans. Reversed `between`
bounds are put in order and noted; a value of the wrong form fails with the field
and the expected form. On SQL Server the parameter is cast to the column type. `compiler.compile_semantic` builds one sqlglot
tree and renders it for the source dialect with bound parameters. The model
never writes executed SQL: the planner, the assistant's `run_query` tool and
`POST /api/ask` all go through this contract.

A rows or metric plan returns `config.ANSWER_ROWS` rows (`CATALOG_ANSWER_ROWS`,
200) unless it names a `limit`, which may be `config.ANSWER_MAX_ROWS` at most
(`CATALOG_ANSWER_MAX_ROWS`, 50,000, the ceiling of one source read).
`compiler.compile_total(query, model)` compiles the count of the rows the same
plan has without its limit, as one statement.

### Summarizing an answer

`insight.summarize(question, result, model, domain)` has the chat model write
about an answer `runtime.ask` returned: `{status: "ok", text, highlights,
context, follow_ups, basis, queries}`, or `status` `failed`, `stopped` or
`limit` with a `reason`. It never raises, so a caller keeps its answer.
`runtime.ask` does not call it; the app does when a request asks
(`insight.available()` says whether a chat model is configured and
`Services.answer_summary` allows it).

The model is given figures, never the rows. `frames.frame_of(columns, rows)`
holds the rows as a Polars frame (at most `frames.MAX_CELLS`, the first rows of
a larger answer), `frames.profile` describes each column and
`frames.profile_text` renders that to a budget in whole lines. The model may
call one tool, `query_result`, with a `frames.FrameQuery`: `filters`,
`group_by` (a column, or a date column by day, week, month, quarter or year),
`measures` (`count`, `count_distinct`, `sum`, `mean`, `median`, `min`, `max`,
`std`, `quantile`), `share`, `columns`, `distinct`, `order_by` and `limit`.
`frames.run(frame, query, byte_limit)` answers it with at most
`frames.QUERY_ROWS` (50) rows within the byte limit and raises `ValueError`
with what to change for a column the frame lacks or a number asked of text. No
SQL and no code from the model runs. `insight.basis_of` says how many rows the
summary describes and, for an answer at its limit, counts the rows behind it on
the source. The catalog section is `cards.planner_context` for the datasets the
answer used and the ones a relationship away. A summary takes at most
`insight.MODEL_CALLS` (4) calls and `insight.QUERIES` (6) queries on the
request's accountant, and its steps are spans of the run being recorded.

Polars is a required dependency, imported when the first frame is made and by
`frames` alone. It uses `POLARS_MAX_THREADS` threads, 4 at most unless the
environment sets it, so a summary does not take every core of a server.

The public ClinVar snapshot and the modeling evaluation cases ship inside the wheel.
The source databases, catalog history and credentials belong to the deployment.
See the repository README for profile setup and the end-to-end walkthrough.

Edits to one object in one change set are applied first come, first served.
`store.merge_proposal` compares each changed path with the editor's `base`. A
change to a different path merges. A change to a path that someone else changed
first raises `ConflictError`. When `add_proposal` raises it, each conflict
carries `where` (the field in words), `changed_by` and `changed_at`. The person
recorded is the author of the change set's latest live proposal that touched
that path, or else whoever published the current revision. The message says
the same, and the API answers 409.

## Workbench authoring

Pass `workbench={"sql": ..., "dialect": ..., "question": ...}` to
`assistant.chat` to discuss the editor's query. The context builder includes
this section in full. When the required context (the selection, its required
dependencies, the workbench, the user and a reported issue) exceeds the budget,
the dependencies and then the selection shrink a level at a time
(`assistant_context.LEVELS`): without prose and with only key, join and named
fields whole and the other fields by name, then names only, then counts. One
"Shortened definitions" section ahead of them points the model to `get_element`,
so a dataset with hundreds of relationships costs a line per dependency. Each
step is a `required_context` compaction in the budget and each shortened part
names its `rendering`. The workbench SQL is
never shortened, and the model call stops only when the smallest renderings
still exceed the budget. An empty catalog or an active domain with no datasets gets guidance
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
  For a join whose key comes from two tables already in the query, the finding
  offers the looked-up field and the one relationship of
  [A join whose key comes from two datasets](#a-join-whose-key-comes-from-two-datasets)
  as a single option when one of the two is matched on its declared key
  (`extract.lookup_finding`, built by `ihub_semantic.lookups`, which Knowledge
  Studio's lowering shares). Without a declared key the finding names the key
  to declare. The assistant takes that option and never splits such a join into
  relationships on part of its key.
- `ask_owner` routes a question to a role with a brief for whoever answers:
  `text` (the question in one sentence), `background` (what is being modelled,
  what is proposed, what depends on the answer), `evidence` (measured facts
  with figures), `options` as `{label, effect}` and `technical` (physical
  names and join conditions). A question to a business owner with no
  background, or with table or column names outside `technical`, is returned
  to the model once per element and run with the labels to write instead
  (`assistant.physical_names`); the second wording is kept, so a weak model
  cannot dead-end. At the end of the turn `store.link_question` records the
  turn's proposals and run on each question it asked. The brief is kept in the
  question's `evidence` column, so an existing store needs no change.
- `list_source_tables` searches source tables by part of a table or column
  name (`query`) and returns one page of at most `TABLES_PER_CALL` (50) with
  column and row counts, dataset mappings, `matched_columns` and the matching
  `total`, through `technical.table_page`; rows are counted for that page only.
  `row_count_estimated` marks a count read from database statistics.
  `describe_table` returns discovered columns, keys and references for one
  table (`technical.table_detail`). For paged results, pass `next_offset` back
  as `offset`; every page fits the tool result budget.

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

## Search and the vector index

`retrieval.documents(model, tables)` makes one search document per catalog
object, per dataset field and per discovered source table. Its text is the
object's card: `cards.card`, `cards.field_card`, or `cards.table_cards` (table
name, key, typed columns and references). A table whose card is longer than
the embedding input (`TABLE_CARD_CHARS`, 8,000 characters) is told in parts,
each within the limit and each naming the table and its key, so every column
is embedded. The parts are documents of their own that share the table's ref,
and a search answers with the table once, by its best part. Built lists are kept for the four
most recent models, so treat them as read-only. A model is named by a digest
of its content in binary form (`retrieval.model_key`), computed on each search
because models are changed in place. The source tables are named by the
revision of the saved snapshot (`schema_store.Tables.tag`, read by
`retrieval.tables_key`), so no search reads the tables to know whether they
changed; a list from elsewhere is named by its content. The table cards are
built once per snapshot revision and shared by every model and draft.
`retrieval.search(model, query, domain=, kinds=)` decides which of
these documents the caller may see, then ranks them with `ihub_retrieval`.
Each part is indexed once as an `ihub_retrieval.Corpus`
(`retrieval.corpora(model, tables)`), and what a domain and kinds may see is a
`Scope` kept with the model's cards, 16 at most. A search therefore reads the
postings of its words and a bounded number of nearest vectors. Compare words
with `ihub_retrieval.terms`, which stems as the index does; keep no word list
or tokenizer of your own.
Pass `anchor=<ref>` to also rank documents similar to the object a person is
working on; the anchor itself is not returned.
Pass `explain=True` to add `stages`, what each stage of that search produced
(`ihub_retrieval.Stages`), with every document told by its ref, kind, label
and card `part`: the question's terms, the word ranking with each card's
counts, the vector ranking with each cosine, the anchor ranking and the
fusion. Each fused card says what became of it: `hit`, `part` (another card
of a table or value mapping that a better card already answered), `anchor`,
`cut` (past the hits asked for once parts were merged) or `below` (past what
was asked of the fusion). Stages are not traced; a run keeps the hits.
[How retrieval works](../../docs/retrieval.md) explains each stage, and its
notebooks show them for a question on a catalog you choose.

Vectors are keyed by the text they embed, in one collection per embedding
endpoint and model. Every domain, kind filter, draft and published version
shares it. A draft edit adds a vector for each changed card, and the published
vector stays in place. Publishing embeds nothing new.

`indexing.Indexer(services)` keeps the index current in a server process.
`start()` launches one daemon thread. It indexes the published catalog, each
open change set's draft and the source tables. It runs again shortly after
each catalog change, and every ten minutes, when it also re-reads the source
schema. A source whose inputs and stored vectors are unchanged costs a
signature check. After a publish or reset the thread removes vectors that
nothing uses. `status()` reports state, documents, indexed, pending, skipped,
the last sync and an error without provider detail. `nudge()` asks for a pass,
and `stop()` ends the thread. Each embedding batch is charged to its own
`indexing` run.

Attach the indexer as `ai.Services(index=indexer)`. A search then embeds at
most 16 missing cards itself. It matches any others by words with a warning,
and nudges the indexer. It reads source tables through the indexer from the
source's saved snapshot; the indexer keeps no copy of its own. After a failed
discovery, searches use catalog definitions only for
`indexing.DISCOVERY_RETRY_S` (60 seconds) before the indexer asks again, so an
unreachable source does not hold up every request. While the schema is still
being read, searches cover catalog definitions with a warning saying so, and the
indexer passes again after `retry_s` to index the source tables once they are
read. The assistant's `describe_table` and
`list_source_tables` tools still read the source directly. Without an indexer,
a search embeds whatever it is missing, as library callers and tests expect.
`indexing.sync(tables)` and `indexing.status(tables)` make one full pass or
report coverage without embedding.

`db.on_change(listener)` calls the listener after each committed catalog
change. A proposal, decision, conflict resolution or change set move sends
`{"change_set": id}`. A publish sends `{"published": version}`, and reseeding
sends `{"reset": True}`. Inside `catalog_transaction`, events wait for the
commit, and a rollback drops them.

The assistant's automatic catalog search uses the latest message and the
current selection as its anchor. Without a message, the selection's label is
the query. Candidates leave out what the prompt already holds: the selection,
its own fields and its required dependencies.

## Where state is kept

`ihub_semantic.storage` is the one place that knows which database holds the
library's own state: SQLite files, or a schema of one PostgreSQL or Azure SQL
database. This is never the source a catalog describes.

| Module | Holds |
| --- | --- |
| `storage.settings` | `StoreSettings.from_env()` reads `CATALOG_STORE` (`sqlite`, `postgresql`, `azure-sql`), `CATALOG_STORE_DSN`, `CATALOG_STORE_SCHEMA` (default `ihub`) and `CATALOG_STORE_AZURE_AUTH` / `_SERVER` / `_DATABASE`. `describe()` gives the kind, schema, host and database, never a credential |
| `storage.tables` | Every table and index, defined once as SQLAlchemy Core tables in `MetaData` groups: `CATALOG`, `RUNS`, `CONVERSATIONS`, `SNAPSHOT`, and `SEARCH` for the word index on a server |
| `storage.engine` | `Database` and `Conn`: connections, the one-writer lock, snapshot reads, upserts, counters and layout versions. Everything the three databases do differently is here |
| `storage.fulltext` | The word index search cards are found by, and the one module that writes full-text statements, one form for each database |

A store is real unless it was made to be thrown away (`ihub_semantic.scratch`):
a SQLite file under the system's temporary directory or under a directory that
`scratch.directory()` or `scratch.mark()` marked, or a server schema named
`ihub_t_…`. Two rules hold on that, whatever was imported first:

- A process running tests (`scratch.testing()`: pytest's `PYTEST_VERSION`, or
  `CATALOG_TESTING`) does not read the checkout's `.env`, gets a temporary data
  directory when none is given, and raises `storage.NotDisposable` when it
  would open a real store.
- Code that deletes what a store holds calls `storage.require_emptying(database,
  what)` first, which raises for a real store. `seed.reset(operator=True)` is
  the one way through: it copies a real workspace's SQLite files aside
  (`storage.keep_copies`) and needs `schema=` to name a server store.

`storage.database(store, path)` returns the `Database` of one store. On SQLite
it opens `path`; on a server every store shares one pooled engine. Write a
statement as a Core expression over `storage.tables` and run it in
`with database.connect() as conn:`, which commits on leaving and rolls back on
an error.

| Need | Use | SQLite | PostgreSQL | Azure SQL |
| --- | --- | --- | --- | --- |
| One writer at a time | `connect(write=True)` | `BEGIN IMMEDIATE` | `pg_advisory_xact_lock` | `sp_getapplock` |
| Several reads of one state | `connect(snapshot=True)` | `BEGIN` | `REPEATABLE READ` | `SNAPSHOT` isolation |
| A bounded wait | `LockTimeout` after the store's limit | busy timeout | `lock_timeout` | `SET LOCK_TIMEOUT` |
| Write a row that may exist | `conn.upsert`, `conn.insert_new` | `ON CONFLICT` | `ON CONFLICT` | `MERGE`, repeated when the key has just appeared |
| The order rows were added in | the `rowid` column | SQLite's rowid | identity column | identity column |
| A value of a JSON text column | `database.json_text` | `json_extract` | `jsonb ->>` | `JSON_VALUE` |
| The items of a JSON array column | `database.json_items` | `json_each` | `jsonb_array_elements` | `OPENJSON` |
| Rows that keep the numbers they bring | `database.keeping_numbers` | given rowid | `setval` afterwards | `IDENTITY_INSERT` |
| A key too long to index | `storage.TooLong`, a `ValueError` | kept | kept | refused past 400 characters |
| A layout version | `database.layout`, `set_layout` | `PRAGMA user_version` | `store_versions` table | `store_versions` table |

### The word index

Search finds cards by their words in an index the store keeps
(`storage.fulltext.current()`, an `ihub_core.TextIndex`). A card's text is read
into words by the app (`ihub_retrieval.analysis`: Unicode and case folded,
identifiers in their parts, Snowball English stems), so each database is told to
index it word for word, with no stemmer or stop list of its own, and a question
finds the same cards on all three. The database answers which texts hold a word
and offers each word's best 200. The score is BM25F, computed by the app
(`ihub_retrieval.ranking`): only SQLite's own rank is BM25.

| | SQLite | PostgreSQL | Azure SQL |
| --- | --- | --- | --- |
| Where | `search.db`, an FTS5 file | `search_*` tables of the schema | `search_*` tables of the schema |
| The index | FTS5, `unicode61` | a generated `tsvector` (`simple`), GIN | a full-text index, neutral language, no stop list, in the catalog `<schema>_search` |
| Candidates of a word | `MATCH`, by `bm25` | `@@`, by `ts_rank_cd` | `CONTAINSTABLE`, by its rank |
| How many texts hold a word | `fts5vocab` | `search_words`, written with the texts | `search_words`, written with the texts |
| Words spelt alike | an FTS5 `trigram` table | `pg_trgm` when the extension is there, else `search_grams` | `search_grams` |
| When a written text is found | at once | at once | after the index is filled in the background; until then the search reads it itself (`unsettled`) |

A text is kept once under a digest of what the card is called, what it says and
its examples (`ihub_retrieval.Document.word_key`), so the published model, the
drafts and the source tables share the index and an edit writes only the cards
whose text changed. The index is derived: `seed.reset` empties it,
`catalog store copy` does not copy it, and searches and the indexer write it
again. SQL Server reads a run of digits as a number, so `00003` and `3` would be
one word there: `SqlServerIndex` keeps a number as letters, and reads it back.
The same checks hold all three (`ihub_retrieval.testing.TextIndexChecks`,
`tests/test_fulltext.py`). Supply another index as `Services.words`.
`fulltext.records()` reads every record of the deployment's index without
writing anything (an SQLite file opened read-only, a server's index only when it
is made), as the retrieval notebooks do to rank a configured catalog as its
server does.

`current()` gives the store's index with a copy of it in this process's memory
(`storage.fulltext.Mirror` over `ihub_retrieval.MemoryIndex`). The indexer
starts it (`fulltext.serve()`), and from then on a search asks the store
nothing:

- The copy is filled from `search_texts` in pages of `LOAD_ROWS` (2,000) by
  `rowid`, in a background thread. Until it is filled every call goes to the
  store, and a command that never calls `serve()` always searches the store.
- A write goes to the store, then to the copy.
- A search asks which texts of its scope the index holds. Those the copy
  lacks are read from the store by key, so a text another instance wrote is
  found by the search that needs it.
- `search_totals.revision` goes up with every write. While searches arrive
  the copy reads it at most every `FOLLOW_S` (5 s); when it moved it reads
  the keys after the last `rowid` it saw and the texts it lacks, and compares
  all keys when the counts still differ (a prune elsewhere). So how rare a
  word counts may trail another instance by a few seconds.
- `CATALOG_SEARCH_MEMORY_MB` (256) bounds the copy. Past it the copy is
  dropped and the store answers; 0 gives no copy at all. NumPy is needed
  (`ihub-retrieval[numpy]`, which the app installs); without it the store
  answers.

An index that a copy follows offers `state()`, `after(place, limit)`,
`rows(place, limit)` and `read(ids)` besides `TextIndex`: all three stores'
indexes do. A shared cache such as Redis would be one more `TextIndex` held
to the same checks, fed the same way.

`storage.Held` keeps one SQLite connection open for a store written in many
small steps, since closing the last connection of a WAL file checkpoints it.
The schema snapshot uses it. The snapshot of the deployment's source (the one
whose `cache_dir` is the data directory) is saved in the deployment's store. A
source given a directory of its own keeps its snapshot in a file there.

Rules that keep one statement right on all three:

- A name, id or ref is a `Key` column. It compares by code point everywhere,
  so ids differ by case and a prefix is one index range. Ask for a prefix as a
  range (`>= "a/"` and `< "a0"`), never with `LIKE`, which ignores ASCII case
  on SQLite. SQL Server cannot index unbounded text, so a key holds at most
  400 characters there.
- `conn.upsert` replaces a row where it is, so it keeps its `rowid` and its
  place in a list. SQLite's `INSERT OR REPLACE` gave it a new one. Where the
  new place is wanted, delete the row and insert it: publishing writes an
  object that way, so a model lists its objects in the order they were last
  written.
- A read whose order shows anywhere has an `ORDER BY`. SQLite returns a
  table's rows in the order they were added and the servers in any order, and
  the dataset a question is sent to can turn on which dataset comes first.
- Compare with a value that may be None on purpose only: Core writes
  `column == None` as `IS NULL`, where SQL text with a bound NULL matched
  nothing.
- On SQL Server a writer of a row that may exist takes no key-range lock.
  Writers of different rows deadlocked on one, so `conn.upsert` repeats its
  statement when the key has just appeared instead.
- The catalog and the conversations take their store's one-writer lock before
  the first write of a transaction, on every database, as writers of one
  SQLite file wait for each other. Runs and the snapshot write whole rows that
  depend on no read, and do not.
- A multi-row write is split to stay within 500 bind parameters.
- Times are ISO-8601 text written by the application, never by the database.

`packages/ihub-semantic/tests/test_storage.py` holds each row of the table to
a test. It runs on SQLite always, and on a server when
`CATALOG_TEST_STORE_POSTGRES_DSN` (a `postgresql://` URI) or
`CATALOG_TEST_STORE_MSSQL_DSN` (an ODBC connection string) names a database
kept for tests. Each test makes a schema of its own there and drops it.
PostgreSQL needs the `postgres` extra (`psycopg` 3); Azure SQL the `azure-sql`
extra.

`store_admin` is what `catalog store init`, `check` and `copy` run: it creates
the four stores in the configured place, reports what each holds, and copies
a data directory's SQLite files there (`store_admin.copy`), one store in one
transaction, with row counts and the published model compared afterwards.
`migrate.py` upgrades older object formats and runs on a SQLite catalog only;
a server store is created at the current format.

## Embedding the catalog in another application

The domain imports model and vector contracts from `ihub_core` and ranking
from `ihub_retrieval`. It reads deployment paths and the historical
`CATALOG_*` settings in `config.py`. Select those settings before importing
catalog persistence modules. Importing `ihub_core` or a provider codec has
no catalog configuration side effects.

Use `with ai.use(ai.Services(chat=model, embedder=encoder, store=vectors)):`
around a request or test to supply implementations. Add `index=` for a
running `indexing.Indexer`. Nested contexts restore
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

`python -m ihub_semantic.evaluate_answers` does the same for answering. Its
cases (`assets/answering_cases.json`) ask for a value, a field, a metric or a
dataset only by a synonym or a concept, written into the licensing fixture for
the run. A plan is scored on what it reads: the dataset, the stored codes each
filter holds and which way it cuts, the grouping or the metric, and that no
filter on a field with listed values holds a code the catalog does not list.
Offline, the rule planner answers the cases it can, some asked in a word or two
and some as a full sentence, and the others are skipped.
With `--llm` the configured chat model plans every case, which calls the
provider.

## Query-first builder

`ihub_semantic.studio` supports individual queries and durable batch sessions over the existing
proposal store. Each reviewed query becomes a `VerifiedQuery`, and lowering
(`studio/modeling.py`) turns what it can express into catalog objects:
relationships for joins, metrics for counts (a column count becomes
`COUNT(x) FILTER (WHERE ...)`, a distinct-tuple count over one table a distinct
dataset plus a `COUNT(*)` metric, an outer `WHERE EXISTS` a relationship used by
`related`) and a `semantic_query` for the verified query. A join keyed by
two tables, or by a joined table, is told from the table between them
(`Lowering.told_from`): the table that holds one row of the other, matched on
the other's declared key, becomes the home of the typed query and reads the
other's part of the key as a looked-up field (`Candidates.lookup_field`, from
`ihub_semantic.lookups`, which query extraction uses for the same join), as in
[A join whose key comes from two datasets](#a-join-whose-key-comes-from-two-datasets).
Without a declared key the query stays reviewed SQL and its issue names the key
to declare. Validation pairs the compiled columns with the SQL's by table
column, since such a query lists its home's columns first. Approved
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
