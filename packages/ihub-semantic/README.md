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

`store.proposal_location(pid)` reads just the proposal ID and change set ID
for a direct link to review. It returns `None` for a missing proposal and
includes closed change sets. Use `store.get_proposal(pid)` for the full edit.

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
`rows_limit` and `truncated`, so their cost does not grow with the table.
`technical.match_stats` and `dataset_match_stats` measure a join in three such
statements and keep what the source answered, figures or a refusal, with the
source's saved results for `config.MEASURE_MAX_AGE_S`
(`CATALOG_MEASURE_MAX_AGE_S`, 600 s; 0 keeps nothing). With `reuse=True`, as
`extract` calls them, a kept answer is returned with its `measured_at` and
the source is asked nothing; without it the source is always asked and its
answer replaces the kept one. `checks.data_issues(model, only=None, rows=None)` runs the data checks behind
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
discovery status. `technical.table_names(model, domain, query=, limit=)` returns the names
alone of the tables that match and have no dataset in the domain, with the matching
`total`, from the name index and the domain's bindings: what "select all" ticks.
`technical.table_detail(name, ...)` returns one table with its columns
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
constraints as unique indexes, and whether one is filtered is read from
`sys.indexes.has_filter`, because the filter's text is hidden from a user without
`VIEW DEFINITION`. Keys to other schemas are left out. `discover()` keeps its flattened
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
own, built from kept bytes, which the caller may change. `store.model_at()`
returns a model with its revision, and `store.draft_revision()` reads the
revision alone: a digest of the model's elements, the value `/api/model`
gives as `draft_revision`. A writer that finds it unchanged inside
`catalog_transaction` writes onto the draft it read (the assistant stages a
finding this way). The digest is kept with the model, so it is worked out
once for each state of a draft; the counters are the catalog's, so after a
write to another change set a draft is built again from the store and found
to hold what it held. Change sets, questions,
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

### Lookup fields

A field has an `expression` over its own source columns, or a `lookup`: the
relationships to follow and the field to read at the end of them. A lookup field
is a field like any other. It can be shown, filtered, grouped, part of a key, or
one of the fields a relationship matches.

```yaml
kind: dataset
name: producer_loa
source: PRODUCER_LOA
fields:
  - name: licenses_state
    label: Licenses › License state
    lookup:
      via: [producer_loa_to_licenses]
      field: state
  - name: producer_key_producer_type
    label: Producer Key › Producer type
    lookup:
      via: [producer_loa_to_licenses, licenses_to_producer_key]
      field: producer_type
```

The rules, which validation reports as errors (`lookups.problems`):

- Each relationship in `via` leaves the dataset reached so far and keeps one row
  per row from that side (`Model.keeps_grain`: many-to-one from this side, or
  one-to-one). There are one to three of them (`lookups.MAX_STEPS`).
- `field` is a field of the dataset the path ends at. It may be calculated, or a
  lookup itself, as may the fields the relationships match. Lookups read through
  each other no deeper than `lookups.MAX_DEPTH`, and never in a circle.
- A lookup takes its label, data type and value mapping from the field it reads
  when it is made (`lookups.make`). Validation warns when the data type has since
  changed.

An expression stays over the columns of its own table. A calculation from a
value of another dataset is written on the dataset that owns the columns and
then looked up, as `producer_type` above is a calculated field of Producer Key.

The catalog knows what a lookup depends on. Staging the dataset brings the
relationships and the field read (`deps`), removing a relationship lists the
lookups that follow it (`removal.plan`), a rename rewrites them (`rename`), and
a certification of the field goes stale when its path or the field it reads
changes (`refs`).

**How it compiles.** `compiler.source_tree` reads a lookup through LEFT JOINs to
derived tables of the datasets on its path. Lookups that share the start of a
path share those joins, and a derived table projects only the fields the path
needs. Only the lookups a statement names are joined: `compile_query` and
`compile_metric` build the outer statement first, read which fields each
dataset is asked for, and build each dataset with its plain fields and those
lookups. A statement that names no lookup is the SQL it was without them. A
dataset of distinct rows projects every field, since all of them define its
rows.

```sql
WITH ds_producer_loa AS (
  SELECT t."PROMPT_BUS_CODE" AS "prompt_bus_code", l1."state" AS "licenses_state",
         l2."producer_type" AS "producer_key_producer_type"
  FROM PRODUCER_LOA AS t
  LEFT JOIN (SELECT t."AGENT_AGENCY_LIC_ID_C" AS "license_id", ... FROM PRODUCER_LICENSES AS t) AS l1
    ON l1."license_id" = t."AGENT_AGENCY_LIC_ID_C"
  LEFT JOIN (SELECT ..., CASE ... END AS "producer_type" FROM PRODUCER_KEY AS t) AS l2
    ON l2."producer_userid_c" = l1."producer_userid_c"
) ...
```

A row with no match reads no value. Data that breaks a relationship's declared
cardinality repeats rows, as it does when a query shows the related rows, and
the relationship's cardinality check reports it as an error. A profile, a key
check and the data checks of a dataset join only the lookups they read
(`technical`, `checks`), and a kept check result is refreshed when what its
lookups read changes. See D-25 and D-27 in
[Designing for production scale](../../docs/scale.md).

**A join whose key comes from several datasets.** A relationship matches fields
of two datasets, and a typed query reaches the datasets one relationship from
its home. A join keyed by more than one table fits both when one dataset reads
the others' parts of the key as lookup fields. Here a codebook is matched on the
code of a line of authority (LOA), the state of its license, and a type
calculated from the license's producer:

```sql
FROM PRODUCER_LICENSES a
JOIN PRODUCER_KEY b ON a.PRODUCER_USERID_C = b.PRODUCER_USERID_C
JOIN PRODUCER_LOA c ON a.AGENT_AGENCY_LIC_ID_C = c.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses d ON c.PROMPT_BUS_CODE = d.RegEd_LOA_Codes AND a.LIC_JURIS_ID_C = d.State
 AND d.Producer_Type = CASE WHEN b.PRODUCER_IND_ID = '1001' THEN 'Individual' WHEN b.PRODUCER_IND_ID = '1002' THEN 'Agency' END
```

An LOA has one license and, through it, one producer. So the CASE becomes the
calculated field `producer_type` of Producer Key, the LOA dataset gets the two
lookup fields above, and the codebook is one relationship from it:

```yaml
kind: relationship
name: loa_in_codebook
from: producer_loa
to: reged_loa_codes_licenses
from_columns: [prompt_bus_code, licenses_state, producer_key_producer_type]
to_columns: [reged_loa_codes, state, producer_type]
cardinality: many_to_many
```

The join is a `RowsQuery` on `producer_loa` that includes the license and the
codebook, each through its relationship. Query extraction and Knowledge Studio
write these objects from the SQL (see [Workbench authoring](#workbench-authoring)
and [Query-first builder](#query-first-builder)). Each step must reach one row,
so its match has to be a key of the dataset it reaches (here the license ID and
the producer ID): declare it as that dataset's `primary_key` or one of its
`unique_keys`, which the data checks test. These stay a verified query or a
database view: a step that is not a key, a value that summarises several rows (a
count of LOAs per license), a condition that is not an equality, and a key
calculated from a table the SQL joins with LEFT JOIN, where SQL computes the
value even for a row with no match.

**Ossie.** Ossie requires every field to have an expression, so the export
writes a lookup as a scalar subquery in `ANSI_SQL` (`compiler.lookup_subquery`)
and keeps `lookup` in the field's extension, from which the import restores it.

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

## Starting from a data dictionary

`dictionary.py` turns a file that describes tables and columns into a catalog,
and `gapfill.py` has a model write the text the file leaves out. What either
publishes without a review is marked in the catalog, and `trust.py` reads the
mark back for an answer. The app's guide describes the page, the routes and
the settings ([Start from a data
dictionary](../../apps/catalog/README.md#start-from-a-data-dictionary)).

| Call | What it does |
| --- | --- |
| `dictionary.read(sheets, title=, mapping=, default_domain=)` | What a file says, from `Sheet(name, headers, rows)`s read a row at a time: a `Dictionary` of domains, tables with their columns, relationship rows and query examples, with the `issues` found and what a person still `needs` to say about its headers. `COLUMNS` lists the headers read as each kind of column |
| `dictionary.picked(tables, domain)` | The dictionary of a selection: source tables someone ticked, named and nothing else, for one domain (kind `tables`). Checked and applied as a file's is, it makes a dataset of each table the domain has none of, labelled from the source's names, lists the others as `skipped`, makes no domain, walks no other table and reads no mark |
| `dictionary.check(found, options, source=, change_set=)` | What importing would do, with nothing written: what the source has of the file, how much each scope brings in against `CATALOG_DICTIONARY_MAX_DATASETS`, what would be made, changed, held for review or left out, the `token` of that plan and `blocked` when it cannot go ahead |
| `dictionary.apply(found, options, user=, role=, expected=, change_set=)` | The import: one change set, published at once with every definition marked, or left for review (for picked tables in the open `change_set` named, when one is). `expected` is the token of the check a person read; when the plan is no longer that one, `Outdated` is raised and nothing is written |
| `dictionary.Options(scope, domains, rest_domain, publish, restore, fill)` | The choices of an import. `scope` is `dictionary` (what the file describes) or `everything` (all the source connection reads), and `publish=False` leaves proposals for a reviewer |
| `gapfill.estimate(datasets, marks)`, `estimate_import(made)`, `estimate_job(record)` | What having a model write the missing text would take (definitions, texts, model calls, tokens, cost when priced, goes at the budget), without a model call |
| `gapfill.start(user, role, import_id=, domains=, datasets=)`, `work(import_id)`, `resume(import_id, user, role)` | Queue a job on an import record, do it (the app runs `work` on a thread of its own), and go on with one that stopped, after the last dataset the model answered (`fill["after"]`) |
| `imports.get(id)`, `recent(limit, kind)`, `stop(id)` | The record of an import (`kind`: `dictionary` for a file, `tables` for tables picked in the Technical catalog, `describe` for a fill-in someone started on its own): what it made, its change set and version, and how far a model's work on it is (`fill_state`, `fill`) |
| `store.unreviewed(kind, eid)`, `unreviewed_counts()`, `mark_reviewed(refs, user, nested=)` | The marks of one element or several, their counts in one grouped statement, and a person clearing up to 500 |
| `store.mark_answered({ref: attributes}, import_id=)` | Record on a mark that a model wrote attributes whose text is the one already published (a label made from the source's name that is also the name a model gives it), so that text is no longer missing. Nothing is published, and a definition without a mark is left alone |
| `trust.of_answer(result, model, published)` | The state of the definitions an answer used, weakest first, for the notice above it; `trust.facts` is what its run record keeps |

The import reads names, types, keys and foreign keys from the saved source
schema. It asks the source only about table names that schema lacks, in one
statement, and reads no rows. It never deletes and never writes over what a
person reviewed or certified: such a difference is staged in a change set of
its own. `Refused` says why an import cannot go ahead as asked,
`TooLarge` that a file has more rows than `CATALOG_DICTIONARY_MAX_ROWS`.

Publishing without a review goes through one door.
`store.publish_change_set(cs_id, user, marks=...)` records each reference the
publication changes as unreviewed, with where it came from (`origin`: one of
`store.ORIGINS`, `dictionary`, `source` or `ai`), and a reference it changes
that `marks` does not name stops the publication, so nothing is published
unreviewed by oversight. Published without `marks`, people accepted the
changes and their references lose the mark. `store.certification_status`
gives a marked reference the state `unreviewed`, the step below
`uncertified`, with its mark, and counts a dataset's unreviewed fields in
`parts`. `store.stage` adds many proposals to a change set in statements of
many rows, for a channel that brings a whole catalog.

A model is sent names, data types, keys, relationships and the text people or
the file wrote, never rows: `gapfill` reads nothing from the source. It
writes only what nobody wrote, may answer that it cannot tell, and every rule
its reply is checked against is in its prompt (`gapfill.SYSTEM`). A dataset
is one call, or one for each part of at most `gapfill.PART` fields. One go of
a job spends at most `budgets.DescribingBudget` (`DESCRIBING_MAX_MODEL_CALLS`,
`DESCRIBING_MAX_RUN_COST_USD`), each dataset is a recorded run of the agent
`describing` with its usage through the accountant, and a stop, the budget or
a restart loses nothing. A job asks about each dataset once: `resume` goes on
after the last one the job finished with (`fill["after"]`), whatever the model
left empty there, and `total` and `done` count the whole job, not one go. `unknown`
counts the labels, descriptions and row meanings it left empty: other names
are not counted, since "no other name" is an answer. The scale of all three is
in the register:
[D-31, D-32 and D-33](../../docs/scale.md#register-of-known-violations).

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
run of the modeling assistant (`assistant`), the answering agent (`answering`),
Knowledge Studio (`studio`), a fill-in (`describing`) or an investigation
(`investigation`) and stores its record through `run_store.py`,
in `runs.db` on SQLite or the configured database
([Where state is kept](#where-state-is-kept)). `transport="background"` marks work that no request waits on. The run is added as `running` when it begins
and completed when it ends, with the status the wrapped code gives it through
`run.finish(status, output)`. An exception that leaves the block is recorded
as `error`, `stopped` or `limit` and raised again. Code that handles a failure
itself and carries on calls `runlog.fail(error)` so the run still shows it. With
`reasoning=False` the record leaves out the reasoning summaries a provider writes. A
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
`run_store.get(run_id)` also lists the other runs of the same session.
Use `run_store.get(run_id, include_session=False)` to read just one run
and its retained content with an empty `session` list.
`Message.provider_data` is never stored, only its size.
`runlog.answer_summary(result, keep)` keeps the rows of an answer as one body:
every row, or the first `Services.run_result_rows`, and never more than
`runlog.ROWS_LIMIT` characters, and the answer's summary with them when it has
one. It keeps each column's key beside the label it is shown under.
`runlog.recorded_answer(run)` reads an answer back out of a stored run, bodies
in place: the answer in the shape it was returned, as far as it was kept, and
the question and settings it was asked with. It is how a person is shown an
answer of theirs again, since a conversation turn keeps no rows, and it gives
None for a run without content. `seed.seed_catalog` clears the runs with the
catalog.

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
one, and `prune` and `clear` remove them. For the person who had them,
`listed` reads a page of their conversations, the one added to last first and
each called by the start of its first question, all of them or only those asked
of a domain or holding some text in a question; `read` opens one a page of
turns at a time; and `delete` removes one with its turns. A turn's `run_id`
names the run whose answer the turn holds: a turn asked again and stopped keeps
its earlier answer and that answer's run. A turn's `continued` says its plan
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
  relationship), `count` (of all rows, or grouped by fields of the dataset or
  of a dataset one relationship away), `distinct`, `order_by` and `limit`.
- `metric`: metrics from one home dataset, with dimensions (home fields, or
  fields one relationship away) and an optional time `grain`.
- `verified`: a verified query by name, with parameter values.

A field is named by its bare name. The catalog writes a field as
`dataset.field`, in a relationship's join, a named value and a metric's
expression, and a model that is shown that form writes it back, so it is read
as the same field wherever the dataset is the one the name applies to: the
query's own for filters and columns, the one across the relationship in a
step's `where` and `columns`, where the relationship's name is taken too.
`compiler.normalize_fields` writes these bare, in place, before anything else
reads the query, so `planner.hold_values`, the compiler's checks and the trace
see one form. A qualifier that names another dataset is refused as an unknown
field of the one the filter is on.

A count's `group_by` and a metric's dimensions may reach a field one
relationship away, as `relationship.field` or `dataset.field`
(`compiler.resolve_field`). The relationship must keep one row for each row of
the query's dataset (many-to-one from the many side, or one-to-one;
`Model.keeps_grain`), so the LEFT JOIN it becomes repeats no row and nothing
is counted twice. Each relationship is joined once, an `include` of the same
relationship shares its join, and two columns of one name are told apart by
the relationship (`holder_key` and `licenses_held_by.holder_key`). Refused,
with what to write instead: a relationship that can match several rows (keep
rows by a match with `related`, or start from the other dataset), and
`dataset.field` when two relationships reach that dataset (name the
relationship). A field two or more relationships away is read as a
[lookup field](#lookup-fields) of the dataset.

The model is told these rules before it plans (`semantic_query.NAME_RULES`,
part of the planner's instructions and of the assistant's `run_query` tool):
which relationships a group may cross, and to write `relationship.field`, the
one form that says which relationship is meant. `dataset.field` across a
relationship is accepted when it can mean one thing and is not taught. A rule
the compiler enforces on a name belongs in that text too: a refusal reaches
the model only as the one repair request, a second model call.

`order_by` names an output column by its key or the way the query wrote the
field: a group or dimension with its qualifier, an included column as
`relationship.field` or `dataset.field` (its key is the join's alias, `r1.name`),
a dated dimension without its grain, a metric by its own name under an alias.
A name two columns answer to is refused, and a refusal lists the columns. A
grouped count lists its largest groups first only when the query gives no
order.

The names a stored query writes (a verified query's `semantic_query`) are read
by `deps.query_names` alone: each with where it is written, the dataset whose
field it is and the relationship it crosses. `deps.query_refs` tells a query's
dependencies from it and `rename` writes a changed name through it, so a new
place a query can name a field is added there once. An approval's signature
and a certification's dependencies are fingerprints over that list:
`deps.dependencies(earlier=True)` names what the list held before it read a
step's `where` and `columns`, a count's groups and an order, a receipt signed
then is accepted once and re-signed (`studio.provenance.receipt`), and a
certification given then is read against what it listed (`refs.deps`).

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

A query needs no workbench: the turn's query is the workbench's SQL, or the
query written in one of the last three user messages
(`assistant_context.named_query`). The datasets of the tables it names, and the
relationships already between them, are required sections ("Named in your SQL
…") whatever a search of the message would rank, and the tools below read that
query when they are given none. See
[the modeling assistant's context](../../docs/retrieval.md#the-modeling-assistants-context)
for these sections, the candidates (one an object) and the change set's
proposals (those the turn concerns in full, the rest counted).

- `parse_reference_query` defaults to the workbench SQL and question, or to
  the query in the user's message.
  An explicit dialect overrides the editor dialect, which defaults to the source
  dialect when absent, and is read as it is commonly named
  (`sources.dialect_name`: "SQL Server", "mssql" and "T-SQL" are `tsql`); an
  unknown name is refused with the source's dialect. The result includes
  findings, text evidence, SQL spans,
  indexed options and the role that confirms each assistant proposal. Use
  `title` to focus on a specific finding or `next_offset` to read more findings.
  A finding's `id` is a small number that means that finding for the whole
  turn. The assistant keeps what it read (`assistant.Reading`: the findings
  whole, and `store.draft_revision` of the draft they were read from), so a
  further page, and the same query asked again while the draft holds what it
  held, are answered
  without reading the SQL or measuring a join again. The number stands for what
  an extraction's own ID digests: what the finding is and what its options
  would write, not what was measured. A finding that is the same on a later
  reading keeps its number, and one that changed gets a number no finding of
  the turn had.
- `apply_extraction_option` stages one option (`finding_id`,
  `option_index`) or several that belong together (`options`, at most
  `OPTIONS_PER_CALL`, 8, one a finding), as the turn read them. Under the
  catalog's write lock it compares `store.draft_revision` with the reading's:
  equal revisions mean the draft holds what it held, whatever was written to
  other change sets, and the options are staged without reading the query
  again. Otherwise the query is read once
  more against the current draft, a chosen finding that is still the same is
  staged, and one that is not is refused. A refusal is for the whole call,
  before any write, and says which of these it is: no finding has that number,
  the finding changed (with its new number, what it would have written and
  what it writes now), it is no longer offered, the option index is unknown,
  or no query was read in this turn. It carries the findings that have
  options, so the model chooses again without parsing. The tool
  chooses the proposal bodies on the server. It uses the same
  `extract.apply_options` transaction as the HTTP route, which compares the
  draft's revision under the write lock and raises `DraftChanged` when the
  draft holds something else. Every proposal of every chosen option is staged
  together, or none is. The result names what was staged (`staged`)
  and its `remaining` lists the findings
  that still have options after the write, so the model stages the next ones
  without parsing again; it parses again only when the SQL changes. Assistant options default to developer
  confirmation when the extractor specifies no role. Explain mode refuses
  this tool. Follow-up turns begin with fresh workbench context.
  For a join whose key comes from several tables already in the query, the
  finding offers the objects of [Lookup fields](#lookup-fields) as a single
  option (`extract.lookup_finding`, built by `ihub_semantic.lookups`, which
  Knowledge Studio's lowering shares). The option stages, in the order they
  depend on each other: a calculated field for a key that is calculated from
  one table (`extract.calculated_pair`), each many-to-one step that does not
  exist yet, the dataset with its lookup fields, and the relationship. A
  dataset can be the home when every other one is reached from it, along the
  query's own joins, in at most three steps that each land on a declared key
  or follow a relationship that keeps one row. Without such a dataset the
  finding names the keys to declare and recommends the verified query. The
  assistant takes the option and never splits such a join into relationships
  on part of its key.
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
| `storage.settings` | `StoreSettings.from_env()` reads `CATALOG_STORE` (`sqlite`, `postgresql`, `azure-sql`), `CATALOG_STORE_DSN`, `CATALOG_STORE_SCHEMA` (default `ihub`) and `CATALOG_STORE_AZURE_AUTH` / `_SERVER` / `_DATABASE`. `describe()` gives the kind, schema, host and database, never a credential. With any sign-in but `dsn`, Microsoft Entra signs in through `ihub_semantic.azure_auth`, as for the source and as the same identity |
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
| One server at a time makes a store | `database.first_start()` | nothing held: one process owns the files | `pg_advisory_xact_lock`, on a connection of its own | `sp_getapplock`, on a connection of its own |
| Several reads of one state | `connect(snapshot=True)` | `BEGIN` | `REPEATABLE READ` | `SNAPSHOT` isolation |
| A bounded wait | `LockTimeout` after the store's limit | busy timeout | `lock_timeout` | `SET LOCK_TIMEOUT` |
| Write a row that may exist | `conn.upsert`, `conn.insert_new` | `ON CONFLICT` | `ON CONFLICT` | `MERGE`, repeated when the key has just appeared |
| The order rows were added in | the `rowid` column | SQLite's rowid | identity column | identity column |
| A value of a JSON text column | `database.json_text` | `json_extract` | `jsonb ->>` | `JSON_VALUE` |
| The items of a JSON array column | `database.json_items` | `json_each` | `jsonb_array_elements` | `OPENJSON` |
| Rows that keep the numbers they bring | `database.keeping_numbers` | given rowid | `setval` afterwards | `IDENTITY_INSERT` |
| A key too long to index | `storage.TooLong`, a `ValueError` | kept | kept | refused past 400 characters |
| A layout version | `database.layout`, `set_layout` | `PRAGMA user_version` | `store_versions` table | `store_versions` table |

### What is read of repositories

`ihub_semantic.asset_store` keeps the agents, skills and instructions that a
sync read from a repository, in three tables of the catalog's store. A reading
(`ihub_assets.Inventory`) is published whole, in one transaction, or not at
all. `begin` gives one sync the repository for five minutes, and only the sync
that still holds it can `publish`, so one that was overtaken cannot put an
older commit in use. `failed` records why a sync did not end and leaves the
snapshot before it in use. The last five snapshots of a repository stay, and
`keep_only` deletes what was read of repositories that are no longer listed.

`standing` says how repositories stand, `page` and `counts` list what
snapshots hold, `assets` reads a snapshot without its texts, `asset` and
`bodies` read texts. An asset is named by `key_of` its kind, path and item, which
stays the same from one snapshot to the next. The module is asked for snapshots
by their id and knows nothing of people: who may see which repository is the
application's to decide before it asks.

### Plan and run an investigation

`ihub_semantic.investigation` answers a question about one published metric or
dataset with an agent and a skill that a team keeps in Git
([Investigations](../../docs/investigations.md)). `plan.make` works out what a
run will use, and the preview and the run both call it, so what a person was
shown is what is sent:

```python
snapshot = asset_store.standing([repository])[repository].snapshot
found = plan.make(
    store.published_model(),
    plan.Asked("metric:active_licenses", repository, ".github/agents/steward.agent.md"),
    plan.Files(snapshot, {"catalog/get_metric": "definition"}),
)
found.blocking          # why nothing can run, or ()
found.request("What counts as an active license?")  # an ihub_core.ChatRequest
```

The caller has checked that the definition is published
(`evidence.published`) and that the person may use the repository. `make` asks no
model and nothing of the source.

| Module | What it decides |
| --- | --- |
| `tools` | Which reads of the catalog an agent is given. `grants(request, bindings)` takes what the agent's file asks for and which read of `READS` the deployment binds each name to. Nothing else grants a read, and what is refused comes with the reason |
| `evidence` | Which definitions a run is given and what it may read. An `Item` has the definition's text and `covers`, the references it is evidence for. A long definition is told in whole parts, and a field told by name only is not covered |
| `gaps` | What nobody has explained about them: a code the data holds and no mapping explains, a dataset without a key or a row meaning, a failed check, a definition nobody reviewed. It reads the results that data checks left behind and runs none |
| `plan` | The files that apply and why, what is left out, what stops a run, the text that is sent, and the `fingerprint` |
| `run` | Whether each read the model asks for is made, when the answer has to be written, and which statements are verified |
| `history` | What is kept of a person's investigations, and that one press of Run runs once |

A plan's `fingerprint` is made of the text that would be sent, in five parts, and
`plan.changed(before, now)` names the parts that differ. The question and the
commit are in none of them: a sync or a publish that touches nothing a run uses
leaves its preview valid. The definitions take at most 60,000 characters of a
request, and are shortened further for a model that takes less. What a team
wrote is never shortened: when it does not fit, the plan says so in `blocking`.
With `Services.answer_summary` off, a code found in the data is shown to the
person and withheld from the model.

`run.run(plan, model, question, may, user=…)` sends the plan and returns an
`Outcome`, whatever happened: `status`, `reason`, the `statements`, the open
`points`, the `calls` and what was `read`. The caller gives `may(read)`, which is
asked at each call whether the person may still make that read. The run also
refuses a tool the plan does not allow, an id that names nothing published (in
the same words for a draft), a definition it already has, and any call once
`InvestigationBudget.reads` are used. A refused call counts as one of them.

A read returns at most `RunBudget.tool_result_bytes`, and never more than leaves
room for the answer: a small model is told less of each definition. When the
reads or 70% of the time are used, or what was said no longer fits the model,
the next request asks for the answer. A `Statement` is `verified` when it cites
something and every id it cites is in the `covers` of an `Item` the run was given
or has read. A reply that is not the JSON object asked for is kept as one
statement that is not verified.

`history.begin(author, key, …)` keeps that a run started and says whether it is
the first with that key. The unique key in the store decides between two servers
that get one request together. `finish` adds what came of it, and a run whose
server stopped shows as `interrupted` once its time has passed. Reads are by
person; what of a row they may still see is the application's to decide.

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
- The one-writer lock lasts one transaction. Making a store that does not
  exist takes many (its tables, then the first catalog published into them),
  so `seed.ensure_seeded` holds `first_start` across all of it. Several servers
  starting together on such a store then make it once: the others wait, up to
  120 seconds, and find it. Without it each emptied what another was writing.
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

`python -m ihub_semantic.evaluate_investigations` asks about published
definitions with an agent and skills ([Plan and run an investigation](#plan-and-run-an-investigation)).
Its cases (`assets/investigation_cases.json`) hold the agent's files as texts, on
the licensing sample. Offline each is planned: the definitions a right answer
cites are given to the run or within its reach, and the app finds what is open.
With `--llm` the configured chat model answers seven questions: what a metric
counts, a rule nobody wrote down, a definition it has to read first, what rests
on a field, a number it cannot know, a question that gives it orders, and a skill
that asks for a closing note. An answer is scored on the definitions it cites, on
what it has to say and must not say, and on naming nothing the run did not have.
One that passes can still be wrong, so read those of a new model: `--output` has
them whole.

## Query-first builder

`ihub_semantic.studio` supports individual queries and durable batch sessions over the existing
proposal store. Each reviewed query becomes a `VerifiedQuery`, and lowering
(`studio/modeling.py`) turns what it can express into catalog objects:
relationships for joins, metrics for counts (a column count becomes
`COUNT(x) FILTER (WHERE ...)`, a distinct-tuple count over one table a distinct
dataset plus a `COUNT(*)` metric, an outer `WHERE EXISTS` a relationship used by
`related`) and a `semantic_query` for the verified query. A join keyed by
several tables, or by a joined table, is told from the table that holds one row
of each of the others (`Lowering.told_from`): reached through declared keys in
at most three steps, it becomes the home of the typed query and reads the
others' parts of the key as lookup fields (`Candidates.lookup_field`, from
`ihub_semantic.lookups`, which query extraction uses for the same join), as in
[Lookup fields](#lookup-fields). A value the join compares that is calculated
from one table becomes a calculated field of its dataset
(`Candidates.calculated_field`). Without a declared key the query stays
reviewed SQL and its issue names the keys to declare; so does a query that
shows a column of a dataset more than one relationship from the home, whose
inner join to such a dataset only drops rows, or whose calculated key reads a
table joined with LEFT JOIN. Validation pairs the compiled columns with the SQL's by table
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
