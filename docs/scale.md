# Designing for production scale

Intelligence Hub is built for production databases. A source the app serves can
hold thousands of tables, tens of thousands of columns and tables of a hundred
million rows or more. A demo database of seven tables proves very little about
how the app behaves on one of those. This guide states the scale the app commits
to, the rules that keep it working there and how the checks enforce them.

The commitment follows an incident on an Azure SQL database with 1,198 tables and
13,688 columns in one schema. Listing the tables took 0.29 s, but reflecting their
columns timed out at both 5 s and 30 s, because every table name went into a single
reflection query. The app then reported the timeout as a sign-in or ODBC problem.

## Reference scale

Every change must keep working at this size:

| Dimension | Reference |
| --- | --- |
| Source tables and views, in one schema | 10,000 |
| Source columns | 150,000 |
| Widest table | 1,000 columns (SQL Server allows 1,024) |
| Rows in one table | 100,000,000 or more |
| Catalog datasets | 500 |
| Catalog fields | 7,500 |
| Catalog relationships | 600, with one dataset holding 200 of them |
| Catalog tests | 100 |
| Widest dataset | 400 fields |

The catalog figures assume roughly 5% of the source is modelled. The source
figures are about four times the database behind the incident, and above the
2,100-parameter limit of a SQL Server request. A design that only gets faster
fails there; a design that bounds its work does not.

## Rules

1. **No request path reflects the whole schema.** Requests read the saved schema
   snapshot or look up the tables they name. Reading the whole schema is a
   background job with progress, which resumes where it stopped.
2. **No statement sent to the source carries more than 500 bind parameters.**
   Reflection and lookups run in bounded batches.
3. **Every source statement has a time limit and a row limit.** A timeout is
   reported as a timeout, with what was read, never as a sign-in failure.
4. **Page loads and edits do bounded source work.** One sends at most
   `CATALOG_IMPLICIT_CHECKS` statements to the source. Checking the whole model
   against source data is an action somebody asks for, with a budget and progress.
5. **Every list endpoint is paged and searched on the server.** A response never
   grows with the number of tables, columns or catalog elements.
6. **Prompt sections have a bounded rendering.** A section the assistant needs is
   shortened to fit its budget (most relevant first, then names, then counts)
   instead of stopping the run.
7. **Scale is checked, not assumed.** A change that adds work proportional to
   tables, columns, rows or catalog elements adds a check at the reference scale.

A change is done when `uv run tools/check.py` passes, its scale checks pass at the
reference scale, and this guide's register says what it fixed or knowingly left.

## How the rules are enforced

The checks count work rather than time it: statements sent to the source, bind
parameters per statement, items and bytes per response, and prompt size against
the budget. Counts do not depend on the machine, so a check that passes on a
laptop passes in a pipeline.

A known violation is an expected failure that names its register ID. Fixing it
makes the check pass, which fails the run until the marker is removed and the
register is updated, so no fix or regression goes unnoticed.

## Running the scale checks

`uv run tools/check.py` runs them on the `small` schema (1,200 tables and views,
15,000 columns), the size of the incident, in each package's isolated pass, and on
the `reference` schema (10,000 tables and 150,000 columns) in the final full-suite
pass. A count past a limit fails at either size.

- `packages/ihub-semantic/tests/test_scale_source.py` checks discovery: how many
  names each reflection call is given, bind parameters per statement, whether a
  named lookup lists the whole schema, and whether a restarted source reflects
  again. On SQL Server it also compares discovery with SQLAlchemy's reflection and
  checks that each kind of schema change moves a table's fingerprint.
- `packages/ihub-semantic/tests/test_discovery.py` checks the snapshot on small
  schemas: results equal to SQLAlchemy's, incremental refresh, resume after a
  failure, the budget, timeouts and progress.
- `apps/catalog/tests/test_scale.py` runs in a fresh process on the generated
  schema with a catalog of the reference size published on it. It counts the
  statements each request path sends to the source and checks response sizes,
  prompt budgets and catalog query plans. A path that sends more than 200
  statements stops there, since it has already failed. A second process starts
  from an empty catalog and imports one of that size from a data dictionary,
  with a table of 1,000 columns, then has a scripted model fill its gaps and
  publishes 500 picked tables on top of it (D-31 to D-34). It also counts the
  statements and the bind parameters each request sends to the catalog's own
  store.

`ihub_semantic.scale_fixture` generates the schema and the catalog. The first run
builds the SQLite schema into the temp directory (about 5 s for `small`, about a
minute for `reference`) and later runs reuse it until the generator changes. Run a
single size with, for example,
`IHUB_SCALE=reference uv run pytest apps/catalog/tests/test_scale.py`.
`uv run tools/scale_source.py build` creates the schema on another database and
`measure` times batched reflection there. `uv run tools/scale_words.py
--profile reference --store postgresql` (or `azure-sql`, or `sqlite`) writes
the generated catalog's texts to a word index on a test database and times
the build and searches by words; with `--memory` it fills a copy in memory
and searches that, as a server does.

Set `CATALOG_TEST_SCALE_DSN` to an ODBC connection string to run the discovery
checks against SQL Server too, on a database where `tools/scale_source.py build`
has created the schema in `CATALOG_TEST_SCALE_SCHEMA` (default `dbo`). The
SQLite checks cannot catch SQL Server's parameter limit or its reflection
queries; run this before changing discovery. A local SQL Server in Docker is
enough:

```bash
docker run -d --name ihub-scale-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD="$PASSWORD" \
  -p 127.0.0.1:14333:1433 mcr.microsoft.com/mssql/server:2022-latest
DSN="Driver={ODBC Driver 18 for SQL Server};Server=127.0.0.1,14333;UID=sa;PWD=$PASSWORD;TrustServerCertificate=yes"
uv run tools/scale_source.py build --dsn "$DSN" --create-database ihub_scale --profile reference
CATALOG_TEST_SCALE_DSN="$DSN;Database=ihub_scale" uv run pytest packages/ihub-semantic/tests/test_scale_source.py
uv run tools/scale_source.py measure --dsn "$DSN;Database=ihub_scale" --schema dbo --kinds source
```

The request-path checks run on that database too, when started directly with
SQL Server as the app's source. They publish the reference catalog into
`CATALOG_DATA_DIR`, so give them an empty directory, and print one JSON line
with each check's result:

```bash
CATALOG_PROFILE=blank CATALOG_SOURCE=azure-sql CATALOG_AZURE_AUTH=dsn \
  CATALOG_SOURCE_DSN="$DSN;Database=ihub_scale" CATALOG_SOURCE_SCHEMA=dbo \
  CATALOG_DATA_DIR="$(mktemp -d)" IHUB_SCALE=reference \
  uv run python apps/catalog/tests/test_scale.py | tail -1
```

Add the word `dictionary` after the script's name for the checks of an import
(D-31 to D-34), which start from an empty directory of their own.

Run this way the checks clear the chat and embedding model settings, as the
test configuration does under pytest, so a provider selected in `.env` is never
called. `catalog serve` does read `.env`: started on a generated schema with an
embedding model configured, it embeds the generated catalog.

## Schema discovery

The source schema is read by a background job into a saved snapshot,
`source_schema.db` in the data directory (`ihub_semantic.schema_store`). Requests
read the snapshot, or look up the tables they name; none reflects the whole schema.

1. One statement reads a fingerprint of every table and view: on SQL Server its
   `modify_date` and checksums of its columns, foreign keys and indexes; on
   SQLite a hash of its DDL and its indexes' DDL.
2. Only objects whose fingerprint changed are reflected, in batches of
   `CATALOG_DISCOVERY_BATCH` names. Each batch has its own connection and
   statement time limit. A batch that times out is halved; a single table that
   still times out is skipped and named in the status.
3. Each batch is saved as it finishes. A discovery stopped by its budget, a failure
   or a restart resumes there, and a restarted server reads the file instead of
   the source.

The server starts a discovery at startup and every
`CATALOG_DISCOVERY_REFRESH_S`; `POST /api/technical/refresh` starts one at once.
While the first discovery runs, requests that need the schema answer HTTP 503
with `Retry-After` and the progress (`SourceNotReady`); search covers catalog
definitions meanwhile. A statement past its time limit answers HTTP 504
(`SourceTimeout`). `GET /api/status` reports the progress under `discovery`.
Afterwards Azure SQL serves the saved schema and checks for changes in the
background at most once a minute. SQLite notices a change from the file itself.
A failed read of a remote source is reported for a minute before it is tried
again; a local file is tried again at once.

| Setting | Default | Bounds |
| --- | --- | --- |
| `CATALOG_QUERY_TIMEOUT_S` | 5 | Time limit of one request-path source statement, 0.5 to 60 s |
| `CATALOG_ANSWER_ROWS` | 200 | Rows an answer returns when its plan names no limit, 1 to 50,000 |
| `CATALOG_ANSWER_MAX_ROWS` | 50,000 | Most rows a plan may ask for, 1 to 50,000 |
| `CATALOG_DISCOVERY_BATCH` | 200 | Tables per reflection statement, 1 to 400 |
| `CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S` | 30 | Time limit of one discovery statement, 1 to 600 s |
| `CATALOG_DISCOVERY_WORKERS` | 1 | Connections reading batches at once, 1 to 16 |
| `CATALOG_DISCOVERY_BUDGET_S` | 1800 | Time one discovery may take before it stops and resumes later |
| `CATALOG_DISCOVERY_REFRESH_S` | 600 | How often the server reads what changed while it runs, 10 s to a day |

An invalid value stops the server at startup with the setting's name and bounds.

SQLAlchemy's SQL Server foreign key query rebuilds `INFORMATION_SCHEMA` key
usage and every index of the database for each statement, so it cost seconds per
batch whatever the batch size. SQL Server discovery reads foreign keys from
`sys.foreign_key_columns` instead, and the SQL Server checks compare the result
with SQLAlchemy's. On SQLite, SQLAlchemy scans `sqlite_master` two or three times
per table; discovery reads each batch's DDL in one statement and keeps one
connection for the whole pass, because each new connection parses the whole
schema again.

### Measured at the reference scale

On SQL Server 2022 in Docker, on a 16-core machine, with 9,900 tables, 100 views
and 150,000 columns (`tools/scale_source.py measure`):

| What | Seconds | Slowest batch |
| --- | --- | --- |
| Fingerprints of all 10,000 objects, one statement | 0.25 | |
| Discovery in batches of 50, one connection | 22.5 | 0.26 |
| Discovery in batches of 200, one connection | 16.8 | 0.54 |
| Discovery in batches of 400, one connection | 23.9 | 3.7 |
| Discovery in batches of 50, 200 and 400, four connections | 95, 56 and 41 | 7.4, 10 and 13.5 |
| SQLAlchemy's foreign key query in batches of 50, one connection | 646 | 7.7 |
| The same on four connections | 164 | 6.9 |
| SQLAlchemy's foreign key query in batches of 200, one connection | stopped after 340 | |

Batches of 200 on one connection were fastest, so they are the defaults. Four
connections were slower at every batch size although the server had cores to
spare: concurrent catalog queries contend there. On SQLite the same schema takes
5.6 s to read the first time, 0.14 s to check when nothing changed and 0.33 s to
load after a restart.

Docker timings are not Azure SQL timings: the query shapes and parameter limits
carry over, the durations do not. Before raising the batch size or the number of
connections for a production database, measure there with
`uv run catalog check-source --discover`, which uses the server's own connection
settings and sign-in, or with `tools/scale_source.py measure --kinds source` and a
DSN.

### The schema in memory

The snapshot is in memory once, as the JSON each object is saved as: 19 MB for
10,000 tables and 150,000 columns, 1.9 KB a table. `db.source_schema()` returns
a sequence over it (`schema_store.Tables`) that parses a table when it is read,
so a page of the technical catalog parses a page, a walk of the whole schema
takes 53 ms and keeps nothing, and the foreign keys of one table parse only the
objects that refer to it (1.8 ms; 34 ms for the whole schema). What a path
needs of the whole schema is derived once per snapshot revision and kept under
its tag: the search cards and their index, and the technical page's index of
table and column names (3 MB).

Before this the schema was also held as a parsed list and as parsed keys.
After a search, a technical page and a key lookup the process held 136 MB for
the schema and its search documents; it now holds 71 MB: the 19 MB snapshot,
48 MB of search cards and index, and the name index.

The limit: all of it grows with the schema. A schema ten times the reference
needs the object bodies read from `source_schema.db` on demand, which holds
them already, and the search index in a search service.

## Source data checks

Data checks (`ihub_semantic.checks`: primary key uniqueness, values without a
mapping and declared many-to-one or one-to-one cardinality) read at most
`CATALOG_CHECK_MAX_ROWS` rows of each dataset, its first rows after its filter
and de-duplication. A violation among those rows is reported as usual and says
it was found in the first rows. A check that reached the limit never passes
silently: the dataset or relationship gets an `info` issue saying how many rows
were checked. Relationship evidence (`technical.match_stats`) joins the left side
against the right side grouped by its key, three statements per relationship, and
says when either side stopped at the limit. A relationship declared many-to-many
reads nothing, since the data cannot contradict it.

Reading a reference query (`extract`, for the SQL page and the assistant)
measures each of its joins this way, and a query is read again whenever its
draft changes. What the source answered, figures or a refusal such as a
timeout, is therefore kept with the source's saved results for
`CATALOG_MEASURE_MAX_AGE_S`, under a digest of both sides' SQL, the key and the
row limit, and a reading takes it and says when it was measured. A dataset
whose definition changed is other SQL and is measured anew. Measuring on
request (`POST /api/technical/cardinality`, the assistant's
`check_cardinality`, a data check) always asks the source and replaces what
was kept (D-29).

| Setting | Default | Bounds |
| --- | --- | --- |
| `CATALOG_CHECK_MAX_ROWS` | 1,000,000 | Rows of a dataset one data check reads, 1,000 to 100,000,000 |
| `CATALOG_MEASURE_MAX_AGE_S` | 600 | Seconds a join's measurement is taken again by a reading, 0 (never) to 86,400 |

Pages do not run checks: health, validation and change set review show the
results kept for each check under a content key, with a count of the checks that
have none (see the app guide's "Checks and tests"). Checks run on request and
before publishing, for what a change set affects, and start none after
`CATALOG_CHECK_BUDGET_S`. A page about one element may run that element's checks
while they fit in `CATALOG_IMPLICIT_CHECKS` statements.

| Setting | Default | Bounds |
| --- | --- | --- |
| `CATALOG_CHECK_BUDGET_S` | 120 | Time after which a run of checks starts no new one, 5 s to an hour |
| `CATALOG_IMPLICIT_CHECKS` | 8 | Source statements a page about one element may spend on its checks, 0 to 50 |

The column profile, `technical.key_check` and `technical.sample_values` (the
Profile button, the key verdict and the assistant's evidence) read the same
prefix. Their answers carry `rows_limit` and `truncated`, and the pages say
"first N rows" when the table has more. A prefix is deterministic and costs the
same on every engine; it follows the table's physical order, so it is evidence
about those rows, not a statistical sample of the table.

## Catalog store

The catalog grows with use: history gains a row per published revision,
proposals a row per edit, and decisions, questions and corrections a row per
event. Every lookup by something other than a primary key has an index
(`storage.tables`), and `test_store_scale.py` reads SQLite's query plan for each
lookup shape and fails on a table scan or on a sort of a whole index. `store.init`
adds the indexes to an existing database, so no migration is needed.

The catalog, the runs, the conversations and the schema snapshot are SQLite
files, or tables of one schema in PostgreSQL or Azure SQL (`CATALOG_STORE`).
The tables, indexes and statements are one definition for all three, so what
this section says of lookups and pages holds on each. On a server every
statement is also a network round trip, so the count per request matters
more than it did on a local file. The wait for a lock is a setting of the
database session, so a pooled connection is told it once and a read sends
only its own statements (`Database._bound_waits`); before, each transaction
began with that setting, which doubled the round trips of a read. Each
checkout of a pooled connection still pings it first (`pool_pre_ping`), so a
server that dropped an idle connection does not fail a request. A connection
that SQLAlchemy takes for new is not pinged, so the ODBC driver manager below
it is told to keep none of its own (`azure_auth.odbc`, D-44). Measured on the
500-dataset catalog (1,201 objects), statements sent to the store:

| Request | SQLite | PostgreSQL | Azure SQL |
| --- | ---: | ---: | ---: |
| `GET /api/model`, the model index | 3 | 2 | 2 |
| `GET /api/model/dataset/<id>` | 3 | 2 | 2 |
| `GET /api/model/search` | 2 | 1 | 1 |
| `POST /api/ask` | 2 | 1 | 1 |
| `GET /api/changesets` | 3 | 4 | 4 |
| `POST /api/edit`, one dataset | 10 | 10 | 10 |
| `POST /api/proposals/<id>/decide` | 10 | 10 | 10 |
| `POST /api/changesets/<id>/accept`, 500 proposals | 17 | 17 | 15 |
| `POST /api/changesets/<id>/publish`, 8 changed objects | 79 | 84 | 84 |

The first eight rows are what `test_scale.py` D-20 counts, run with the store
on each database. SQLite's counts include the statement that opens a read in
one committed state. The publish row was counted when each transaction on a
server still began by setting its lock wait, so a server sends somewhat fewer
now.

A read is the two counters and, only after a write, the rows; no request sends
a statement per dataset. Publishing sends about ten statements for each object
it changes (its revision, the object, its history row, the certifications it
revokes, the decision it records), most of them inside one transaction. That
is a limit by design: it grows with the change set, not with the catalog, and
is fine for tens of objects and about 5,000 round trips for a change set that
rewrites 500. `test_scale.py` D-20 holds the read and edit paths to a fixed
number of statements on the reference catalog.

The run inspector builds proposal links from recorded section titles and the
run's change set ID, with no lookup per row. Expanding an excerpt reads one
run by primary key, skipping the session list and feedback. Only the matching
section of the first recorded prompt is returned.

What a server store changes besides round trips:

- One writer at a time is a lock the app asks the database for
  (`pg_advisory_xact_lock`, `sp_getapplock`), taken before a transaction's
  first write and held until it ends. Authoring actions of every app instance
  on the store queue behind it, as they do on one SQLite file, for at most 5 s.
  Conversations take theirs for at most 1 s and drop the write otherwise, and
  runs take none: each run is rows of its own.
- A model is read in one committed state: `REPEATABLE READ` on PostgreSQL and
  `SNAPSHOT` isolation on SQL Server, which the database must allow
  (`catalog store check` says when it does not).
- Several instances share the kept model through the same two counters, so an
  edit made by one is seen by the others on their next read. Each instance
  keeps its own parsed copy in memory.
- `run_store.interrupt` marks every run still `running` as interrupted when an
  instance starts. With several instances on one store, a restart of one marks
  the runs another is still doing; they complete and overwrite the mark.
- Startup creates what is missing: about 50 `CREATE … IF NOT EXISTS`
  statements, or one catalog query on SQL Server, behind a lock so two
  instances starting together create each thing once.
- A key (a name, id or ref) holds at most 400 characters on SQL Server, which
  cannot index longer text.

`catalog store copy` reads the SQLite files in batches of 500 rows or 8 MB and
writes each store in one transaction, so a failed copy leaves nothing. The
recorded runs are the large store (a run's content is a compressed document
of up to megabytes, kept for `IHUB_RUN_RETENTION_DAYS`): on a database with a
small transaction log, copy them apart or leave them, with `--stores`.

Lists that grow with use are served a page at a time (`store.page_change_sets`,
`page_questions`, `page_corrections`, `page_decisions`, `page_history`,
`page_versions`). A page is `{items, next, total}`: at most 200 items, 50 unless
asked, newest first. `next` is an opaque cursor to pass back for the page after;
it names the position the page ended at, so reading page 40 costs the same as
page 1 and rows added while someone pages neither shift nor repeat one. Rows are
ordered by the order they were added in (the `rowid` column: SQLite's own, an
identity column on a server; or an element's revision), which never ties as timestamps do, and an index on each filtered
column keeps that order within a value. The `list_*` functions return the newest
page for callers that want the latest few. Record ids carry 48 random bits, so
ids do not collide as the tables reach millions of rows. A change set's id is
shown to people, so it starts at five characters and is drawn again, longer,
when that one is taken.

A model is read and parsed once per change, not once per call. Triggers on `elements`,
`versions` and `proposals` raise two revision counters in `meta` on every write,
whichever connection or process makes it. `store.published_model` and
`store.draft_model` read the counters and their rows in one snapshot and keep
the result under those counters, so a read at unchanged counters queries and
parses nothing and a write by another process is seen on the next read. There is no
time-based expiry, and nothing to clear by hand. Inside `catalog_transaction` a
model is kept only for that transaction, since its counters can be rolled back.
A replaced catalog has a new identity (`catalog_id`); restart the server
after restoring a backup over a running one, because a backup carries the
identity and counters it was taken at.

Adding a proposal extends the kept draft by that proposal when the counters show
nothing else happened, so a bulk of N proposals in one transaction replays the
change set once, not N times.

Every caller still gets a model of its own, which it may change freely. The
store keeps each model as bytes, which nothing can alter, and builds the caller's
copy from them; that costs about a fifth of a deep copy. The parsed form it also
keeps is read only by the store itself (three-way merges, decision snapshots)
and is never handed out. A kept model is therefore never shared between
requests, so no caller can change what another reads.

Measured on the 500-dataset catalog, before and after in one run: 400 proposals
in one transaction fell from 15.6 s to 0.17 s, reading a draft of 400 proposals
from 67 ms to 12 ms, and reading the published model from 17.5 ms to 14 ms. The
remaining cost of a read is the caller's copy, which grows with the catalog.

### Reading the model

No response carries the whole model. At the 500-dataset catalog it was 2.97 MB
with its certification state, and it was sent on every page load and after every
save. `GET /api/model` is now an index: every element, without the two parts
that have no bound per element, a dataset's fields and a value mapping's values.
The index is 0.68 MB at that catalog and takes 67 ms to build. What it leaves
out is read where it is used:

| Read | Bound | At the 500-dataset catalog |
| --- | --- | --- |
| `GET /api/model/{kind}/{id}`: one element whole | One element | 173 KB for the 400-field dataset, 4 KB for a 10-field one, 15 ms |
| `POST /api/model/cards`: the fields the Model view draws | 200 datasets, 12 fields each | 286 KB for 200 cards, 18 ms |
| `GET /api/model/search`: datasets, fields, relationships, metrics, values by name | 50 matches | 6 KB, 15 to 25 ms |
| `POST /api/model/certifications`: state of named references | 200 references | |

The index gives each dataset and value mapping a `digest` of its whole body and
of what is certified and drafted inside it. The browser keeps a whole element
under that digest (the 48 most recently used), so it reads one again exactly
when something in it changed, and never holds a stale one. `POST /api/edit`
refuses an index entry as `after` or `base`, so a dataset can never be saved
without its fields. Certification state is read per element through the primary
key of `certifications`.

The pages draw a window of what they hold. A list page shows 50 rows, more on
request, with a filter over the whole list; the sidebar names 20 datasets; a
picker lists the first 30 matches of a server search and asks for a narrower
text when there are more. The browser checks in `e2e/model-scale.spec.ts` run
against a 120-dataset domain.

Two limits remain. The index grows with the number of elements, about 1.3 KB an
element, so it passes 1 MiB near 750 datasets with their relationships; a
catalog beyond that needs the index split by domain. And each of these reads
copies the kept model before it answers (the 14 ms above), which also grows
with the catalog.

## Search index

### Search documents

A search reads one document per catalog object, dataset field and source
table: 18,515 at the reference scale. They are built once and kept in three
parts: the cards of a model's own elements, under a digest of the model's
content; the cards of the source tables, under the revision of the saved
snapshot; and the two as one list for a model. The table cards belong to no
model, so the published model and every draft share one copy.

The model's digest is computed on every search, because a model is changed in
place and a draft can carry the published version number. It serializes the
model in binary form, 2 MB and 6 ms for 500 datasets, where the earlier key
serialized the model and every table as JSON: 1.27 s at 10,000 tables, paid by
each search and by each pass of the indexer.

The limit: an edit to a draft changes its digest, so the cards of that model's
elements are built again at its next search (about 0.15 s for 8,500 cards).
Only the cards whose text changed are written to the word index: a dataset's
description is 20 texts at the reference catalog.

A table's card lists every column. One longer than the embedding input (8,000
characters, about 200 columns) is told in parts within it, each naming the
table, its place among the parts and the key: the 1,000-column table of the
generated schema has three. Each part is a document, so each is embedded
whole, and a search that matches several parts answers with the table once.

A value mapping's card lists every label with its codes, synonyms and
description, and the first ten fields that use it. A mapping longer than the
embedding input is told in parts the same way (`cards.mapping_cards`): one of
2,000 values with a synonym and a description each has 18.

### Searching

Words are kept by the word index of the app's store (`storage.fulltext`):
`search.db` beside the catalog on SQLite (FTS5), a `tsvector` column with a
GIN index on PostgreSQL, a full-text index on Azure SQL. Every app instance on
the store shares that index, and a restart builds nothing. A card's text
is held once, under a digest of what the reader made of it, so the published
model, every draft and the source tables share one copy and an edit writes
the cards it changed.

A server answers searches from a copy of that index in its own memory
(`fulltext.Mirror` over `ihub_retrieval.MemoryIndex`), as it answers vector
searches from the vector files it has read. The copy holds, for each word,
the texts that have it and how often in their names, body and examples, and
for each text the length of those parts: what BM25F needs, and not the texts.
A search then sends the store no statement at all.

- **Filling.** When the server starts, a background thread reads
  `search_texts` 2,000 rows a statement in `rowid` order. Until it is done the
  store answers, as below. Twelve statements and about a second at the
  reference scale; one more for every 2,000 texts.
- **Writing.** A write goes to the store and then to the copy.
- **Other instances.** A search asks for the texts of its scope; those the
  copy lacks are read from the store by key, 400 a statement, so a text
  another instance wrote is found by the first search that needs it. Every
  write raises `search_totals.revision`. While searches arrive the copy reads
  that one row at most every 5 seconds, off the request, and when it moved
  reads the keys after the last `rowid` it saw (5,000 a statement) and the
  texts it lacks. When it then holds another number of texts than the store,
  texts were deleted elsewhere, and it compares all keys, 5,000 a statement.
- **Memory.** About 12 bytes for each distinct word of a text, 330 for each
  distinct word of the index and 190 for each text: 22 MB at the reference
  scale (18,517 texts, 28,500 distinct words). `CATALOG_SEARCH_MEMORY_MB`
  (256) bounds it. Filling stops when the copy passes the bound, a copy that
  grows past it is dropped, and the store answers from then on, which
  `GET /api/status` says under `index.words.memory`. 0 keeps no copy.

The app reads the words of cards and questions alike
(`ihub_retrieval.analysis`), so every index holds the same words. A search
asks two things: how many texts hold each word of the question, and each
word's best 200 texts. A word most cards hold therefore brings 200 texts, not
all of them, and cannot crowd out a rare word. The texts offered are scored
with BM25F (`ihub_retrieval.ranking`). The copy in memory chooses a word's 200
by that word's own share of the BM25F score, over every text that holds the
word, and scores them from the counts it keeps. A database chooses them by its
own rank (PostgreSQL's has no rarity and SQL Server's is another formula), and
the app scores them from their texts, which it reads once into a cache bounded
by size (48 million characters; the reference catalog is 5.7 million). Both
ways give a text the same score, and the same question finds the same cards
whichever answers: `test_search_relevance.py` holds SQLite, PostgreSQL, SQL
Server and the copy in memory to the same five cards in the same order on
every labelled question.

A word that no text holds is looked up for a misspelling: the index offers
16 words spelt like it, and the app confirms one by edit distance. The first
four such words of a question are looked up. By the store that is a statement
for each, so a long question about something the catalog does not hold sends
four statements for them, not one a word.

The index holds the texts of every model and draft. A scope of up to 400
texts is given to the index to choose among. A larger one is filtered in the
app, and a word is asked about again, for four times as many, when fewer than
nine in ten of its candidates were in scope, twice at most.

A search finds what was just written. It writes up to 256 texts the index
lacks itself, reads up to 2,000 more in the app beside the index's
candidates, and past that answers with what is indexed and says the index is
still building. The indexer writes the rest in batches of 256 and prunes what
no model uses. On Azure SQL the store's full-text index is filled in the
background: asked directly, texts written in the last 30 seconds while it
reports changes pending are read in the app the same way, and when those are
more than 2,000 (just after a first build) an edit is not found until the
index has caught up. The copy in memory has a text as soon as it is written,
so a running server does not wait for that. A process remembers which texts
the index holds, so a pass over an unchanged catalog asks it nothing and a
search asks only for its words.

Rarity is counted over every text the index holds, each once: the model's
cards, the drafts' changed cards and the source tables together. The counts
are kept beside the texts in the same transaction on a server, and are FTS5's
own on SQLite.

Measured at the reference scale (18,517 texts) with `tools/scale_words.py`,
with and without `--memory`, the databases in containers on the machine that
ran the app and nothing else running. Times are the median and the 95th
percentile:

| | SQLite | PostgreSQL 17 | SQL Server 2022 |
| --- | --- | --- | --- |
| Writing every text | 2.0 s | 3.9 s in 432 statements | 7.4 s in 584 statements, and 23 s more until the full-text index had read them |
| A pass over an unchanged catalog, in a new process | 0.02 s | 0.13 s in 48 statements | 0.25 s in 48 statements |
| Filling the copy in memory | 0.7 s | 0.7 s in 12 statements | 1.1 s in 12 statements |
| **From memory:** a search for a name | 10.3 and 11.2 ms | 10.1 and 11.1 ms | 10.2 and 12.8 ms |
| a word 11,400 texts hold (`id`) | 10.2 and 10.9 ms | 9.6 and 11.1 ms | 9.5 and 10.3 ms |
| a misspelt word | 10.1 and 11.0 ms | 9.8 and 11.0 ms | 9.7 and 15.5 ms |
| statements a search sends | none | none | none |
| **By the store:** a search for a name | 16.3 and 19.3 ms | 21.9 and 25.7 ms | 23.8 and 37.5 ms |
| a word 11,400 texts hold (`id`) | 36.9 and 38.0 ms | 25.9 and 27.0 ms | 22.0 and 313 ms |
| a misspelt word | 50.1 and 62.5 ms | 36.9 and 41.0 ms | 26.8 and 42.6 ms |
| statements a search sends, with a misspelt word | none leave the process | 3, 5 | 4, 6 |

Every search time includes 7 ms for the model's digest
(`retrieval.model_key`), so the words of a search from memory take about
3 ms. The index each process built for itself before the store kept one took
8 ms a search and 9 ms for `id`.

The limits. From memory: the model's digest is now most of a search; each
server process holds its own copy and fills it at start; a word's rarity can
trail another instance's writes by the few seconds above, and after a quiet
spell by one search, though the texts a search needs are always read; and the
copy's size is counted from what it holds, not measured (22.3 MB counted
where Python had allocated 21.9 at the reference scale). By the store, which answers while
the copy is filled, where it is turned off or over its bound, and for
commands: a search is three to six round trips, and a database far from the
app adds its latency to each; SQL Server's first search of a common word
after a build took 300 ms; the first indexing pass of a process asks about
every text, 400 to a statement; and texts read in the app are kept in each
process, up to the cache's bound. Either way: a word that more than half of
the texts hold counts for almost nothing, which makes a catalog of a few
dozen cards rank mostly by its names and rarer words; on Azure SQL a number
is kept as letters, because its word breaker reads `00014` and `14` as one
word; and the vectors are still files in the server's memory.

### Vector files

`NumpyVectorStore` keeps a collection as immutable segments named by a
manifest, the layout of a log-structured store. A write adds a segment with
the records it changes and replaces the manifest, so a checkpoint of an
indexing pass puts its own 2,048 vectors on disk instead of the collection.
Rows that an upsert or a delete retires are listed in the manifest and skipped
by reads. A new segment is merged into the ones before it while they are less
than twice its size, which keeps the number of segments logarithmic and
rewrites each record a logarithmic number of times; a segment more than half
dead is rewritten without its dead rows.

Measured with 40,000 vectors of 1,536 dimensions (a 248 MB collection) written
in 20 checkpoints: the single-file layout wrote 2,664 MB, 10.7 times the
collection, and that multiple grew with the number of checkpoints. Segments
write 827 MB, 3.3 times the collection, in two files at the end. A query for
the best 50 scores every stored vector in 9 ms and sorts only the
candidates; restricted to 5,000 named records it takes 14 ms. A process that
opens the collection reads IDs in 16 ms and the vectors, 0.3 s, at its first
query.

The limits: a query without named records still scores every vector (exact
search, no approximate index), all vectors are held in memory once read, and
the manifest lists dead rows one by one, up to half of each segment. A
collection past a few hundred thousand vectors belongs in a vector database
behind the same `VectorStore` protocol.

## Value words

A question names a stored value by its code, its business label or a synonym. The
words are found by lookup (`ihub_semantic.values`): every phrase of every value
mapping is indexed once for a catalog's content, and a question is read by its
own words, two lookups for each word and each phrase length that starts with
it. The earlier matcher compiled one regular expression for every label, synonym
and code of the chosen dataset and its neighbours on each question, and again
when the model's plan was repaired: 15,000 scans of the question for a field
mapped to 5,000 codes with two phrases each.

The limits: the index holds every phrase of the catalog in memory and is built
again when the catalog's content changes (one pass over the mappings and the
fields), and finding the content's key costs the model digest of a search.

## Prompts

A prompt section that grows with the catalog is rendered to a budget in whole
lines, and says what it left out, so the model can tell a short list from a
shortened one. Nothing is cut at a character count.

The planner's context (`cards.planner_context`, 6,000 tokens at four characters
a token) describes up to four datasets in full, best first, and gives the
sections after them a quarter of the room when they need it. Fewer datasets are
described when they do not fit. When the best one alone does not fit, every
field is still told by name, label and type; the room left goes to whole lines
with description, stored codes and instructions, for the key first, then the
fields the question names (the ones sharing its rarer words ahead), then the
others in order. A dataset too wide for one line per field keeps lines for the key
and the named fields, lists the others by name and counts those it omits. The
other datasets, the relationships (those between described datasets first) and
the metrics are listed while they fit, each list ending with a count such as
"and 493 more datasets omitted".

Detail follows relevance, so what an author wrote reaches the planner without
every object being told in full. A field's line lists at most 30 values
(`VALUES_SHOWN`), each with its synonyms and the first 160 characters of what
it means, the ones the question names first, and counts the rest; the planner may write a counted value by its label, which
the plan check turns into codes (`planner.hold_values`). The values the
question names are resolved by lookup and told in the head, at most 20 lines
(`NAMED_VALUES`), with the codes to filter on. The metrics, relationships and
concepts the question matched in dataset ranking come first in their lists with
their description, synonyms and instructions; so do the metrics of the described
datasets and the relationships between them. The others keep one line. At most
five concepts are told (`CONCEPTS_SHOWN`): the matched ones, then those bound to
a described dataset.

The limit: the count is of characters, not the model's tokens, and the fields
the question names are found by its words, not by meaning. A field the question
describes without naming keeps its short line and the planner can still use it.

A conversation shown again with a follow-up (`conversation.window`) is bounded
however long it grows. The store reads the latest turns only: the agent's whole
turns plus six for excerpts. One turn counts for at most its turn budget and
all of them for at most the session budget, and never for more than the request
has left after its other context, so a long conversation shortens and is not
why a request fails. A reply is cut at a word and says how much is shown; a
plan is shown whole, then as one line, then not at all. A conversation keeps
its latest 200 turns and 32,000 characters of each text, and idle ones are
deleted after `IHUB_CONVERSATION_RETENTION_DAYS`.

The limits: turns are fitted by the local token counter, so the planner's
conversation can run a little over its budget in the provider's own count; the
assistant's is checked again as part of the whole request. The planner
describes the earlier plan's datasets (at most two) ahead of the question's
own, so with datasets too wide to share the context a follow-up that changes
subject sees its new dataset by one line until it names it. `conversations.db`
is one SQLite file: writers queue for at most a second, and a turn that cannot
be written is dropped, not the answer.

An answer's summary (`insight.summarize`) is written from figures of the rows,
not from the rows. The model is sent the question, how the answer was read, a
profile of the result and the catalog's description of the datasets the answer
used, and may ask typed queries of the rows (`frames.FrameQuery`); it is never
sent the result, except one of at most 30 rows that fits in 2,000 bytes. Every
part has a size of its own and none grows with the answer: the profile is at
most 6,000 characters in whole lines (the first 80 columns are profiled, the
rest are named while they fit and then counted), the catalog section is
`cards.planner_context` at 2,500 tokens, a summary takes at most four model
calls and six queries, and a query returns at most 50 rows within
`ASSISTANT_MAX_TOOL_RESULT_BYTES`. With a small context window each part takes
a quarter of what the model can read at most. The rows are held as a Polars
frame of at most 2 million cells (`frames.MAX_CELLS`): 50,000 rows of 40
columns, or the first 5,000 rows of a 400-column answer, and the summary says
when it read the first rows only. An answer that stopped at its limit is
counted on the source in one statement within the query time limit
(`compiler.compile_total`); when that times out the summary says the answer has
more rows and does not say how many.

Measured on an answer of 400 columns and 50,000 rows: 0.6 s for the count, the
frame, the profile and six queries together, a first prompt of 16,400
characters, and query outputs of 5,300 bytes at most. Framing 50,000 rows of 40
columns takes 0.5 s and a 17 MB frame, and about 160 MB of the process's memory
while it is built.

The limits: Polars analyses the rows an answer returned, 50,000 at most
(`CATALOG_ANSWER_MAX_ROWS`), and does not let the app read more. What is true
of a 100M-row table has to be computed by the source, and the summary can ask
the source one thing only, the count. Each summary being written holds its
frame until it is done, so many large answers summarized at once take that
memory each. The figures the model quotes are not checked against the query
outputs it was given.

## Register of known violations

Status is **open** until a change enforces the rule with a check, then
**enforced**. **Backlog** items degrade cost or answer quality at the reference
scale without failing; each is tracked by an expected-failure check where one can
be written deterministically. The check column names the test that fails while
the item stands.

Every item below is enforced: the scale checks run with no expected failure. A
newly found violation is added as a row with status open or backlog and an
expected-failure check that names it. The limits that remain by design are
stated at the end of each section above.

| ID | Where | What happens at the reference scale | Check | Status |
| --- | --- | --- | --- | --- |
| B-0 | `SqlSource._discover` | Bound every table name into each reflection statement; timed out at 1,198 tables and exceeded the 2,100-parameter limit above about 2,100. Discovery is now bounded, resumable and saved, and `/api/status` reports its progress | `test_scale_source.py`, `test_discovery.py`, `test_scale.py` B-0 | enforced |
| B-1 | `GET /api/health` | Ran every source-data check and every test on each UI change. Now reads kept results and counts the checks without one; nothing runs | `test_scale.py` B-1, `test_checks_api.py` | enforced |
| B-2 | `GET /api/validate`, Home, dataset editor | Ran whole-model source-data checks on page load and on every edit. Now structural validation plus kept results; the dataset editor asks about its own dataset, whose checks run while they fit in `CATALOG_IMPLICIT_CHECKS` statements | `test_scale.py` B-2, `test_checks_api.py` | enforced |
| B-3 | `validation.validate_data`, `technical.match_stats` | Serial full scans per dataset, field and relationship, and a correlated subquery per relationship. Every data check now reads a bounded prefix and says when it stopped there, and match statistics join a grouped derived table. The column profile and key check still read whole tables within the query time limit | `test_scale.py` B-3, `test_checks.py` | enforced |
| B-4 | Change set review and publish | Re-validated and re-ran every test on each view. Review shows kept results and the affected checks still pending; publish runs only the affected checks, within `CATALOG_CHECK_BUDGET_S`, and blocks on unfinished ones unless waived. A test's key does not cover how the rest of its domain routes its question; running the checks again on request catches that | `test_scale.py` B-4, `test_checks_api.py` | enforced |
| B-5 | `GET /api/technical/tables`, Technical page | Returned and rendered every table with every column in one response. Now a page of at most 200 tables (50 by default) searched by table and column name on the server, with row counts for that page only; columns and keys load for the selected table. While the first read runs the page lists the tables read so far with the progress | `test_scale.py` B-5, `test_technical_tables.py` | enforced |
| B-6 | Table publish and extraction | Reflected every foreign key, unique key and index of the schema; foreign keys now come from the snapshot | `test_scale_source.py`, `test_scale.py` B-6 | enforced |
| B-7 | Assistant `list_source_tables`, `describe_table` | Enumerated the whole schema by paging, beyond the run's tool budget, and counted every table's rows on each call. Now searched by table or column name through `technical.table_page`, at most 50 tables a call with rows counted for those only; `describe_table` reads one table. `technical.tables()` is gone | `test_scale.py` B-7, `test_technical_tables.py` | enforced |
| B-8 | Assistant required context | Stopped the run before any model call when a wide or highly related dataset was selected. Now the dependencies and then the selection shrink a level at a time (key and named fields, names only, counts with a pointer to `get_element`); the turn stops only when the smallest renderings do not fit. Workbench SQL is never shortened | `test_scale.py` B-8, `test_assistant_authoring.py` | enforced |
| B-9 | Knowledge Studio inference, validation and verification | Sent every column of every table a query reads; ran every data check and test on validation; gave a whole verification one 5 s deadline and reported a timeout as failed. Now inference sends the columns the query names and the keys, the rest by name or count, within 16 KB; validation runs the checks the draft affects within `CATALOG_CHECK_BUDGET_S`, and unfinished ones block until validated again; a verification gives each statement the source limit and the whole comparison the check budget, and a timeout is inconclusive. Candidate contracts in the prompt are still whole definitions, and `evaluate.py` (an offline harness over the licensing fixture) still runs every test | `test_scale.py` B-9, `test_studio_modeling.py`, `test_knowledge_studio.py` | enforced |
| B-10 | Search index, `catalog index` | The first search waited on whole-schema discovery; it now covers catalog definitions while the schema is read, and the indexer reads the saved snapshot instead of keeping its own copy | `test_scale.py` B-10, `test_indexing.py` | enforced |
| B-11 | Verified query answers | Each answer listed the whole schema twice; a named lookup now reads only the named objects | `test_scale_source.py` | enforced |
| D-1 | `routing.py` | Asked the search for every dataset and field card in scope, and kept every dataset as a candidate in the answer and the trace. A question now ranks the best 200 cards and keeps the best 50 datasets, the chosen one among them, with the number in scope; the "nothing matches" message names eight datasets and counts the rest | `test_scale.py` D-1, `test_routing.py` | enforced |
| D-2 | `retrieval.documents` | Serialized and hashed the model and every table on each search, 1.27 s at the reference scale. The model is now named by a digest of its binary form (6 ms) and the tables by the snapshot's revision; table cards are built once per revision and shared by every model | `test_scale.py` D-2 | enforced |
| D-3 | `ihub_retrieval` | Word and vector search scored every document on each search, and listed the vector collection to find texts without a vector. Documents are now indexed once, as an SQLite FTS5 table in memory, and searched through a kept scope; the vector store is asked for the nearest texts of a rank window, and for the texts it has, never for all of them. The words have since moved to the store's word index (D-21) | `test_scale.py` D-3, `test_retrieval.py` | enforced |
| D-4 | `numpy_store` | Rewrote the whole vector file at each checkpoint. A collection is now a manifest of immutable segments: a write adds a segment with its own records, and merges rewrite each record a logarithmic number of times | `test_stores.py` (ihub-vectorstore) | enforced |
| D-5 | `cards.table_cards` | Cards of wide tables were cut at 8,000 characters for embedding, so their later columns could be found by word but never by meaning. A card longer than the embedding input is now told in parts within it, each a search document, and a search answers with the table once | `test_scale.py` D-5, `test_cards.py` | enforced |
| D-6 | `cards.planner_context` | Was cut at a character count, mid-line, without saying what was dropped. It is now fitted to its budget in whole lines: fewer datasets in full, then a wide dataset's fields told more briefly with the key and the fields the question names kept whole, and each list ending with how many it omitted | `test_scale.py` D-6, `test_cards.py` | enforced |
| D-7 | `store.py` schema | History, proposals, change sets, questions, corrections and decisions had no index, so each lookup scanned its table. Every lookup shape now reads by index. `GET /api/proposals/<id>/location` reads two IDs by primary key in one statement. The UI groups the review in a single pass and can focus the last of 500 proposals without further requests | `test_scale.py` D-7 and D-20, `test_store_scale.py`, `e2e/proposals.spec.ts` | enforced |
| D-8 | `store.py` | The published and draft models were read and parsed on every call, and each proposal of a bulk replayed the whole change set. Models are kept under revision counters raised by triggers, and a proposal extends the kept draft | `test_scale.py` D-8, `test_store_scale.py` | enforced |
| D-9 | `/api/changesets`, `/api/decisions`, `/api/history`, `/api/questions`, `/api/corrections`, `/api/versions` | Returned every row. Each now returns a page of at most 200, newest first, with a cursor and a total. Listed problem reports carry their steps' wording, not the recorded answer. A listed question carries its brief and the IDs of at most 20 linked proposals with their total, never the proposals, so a page of 200 briefed questions with 30 proposals each stays under 512 KB. A question's card reads those 20 by ID without their bodies (`/api/questions/{id}/proposals`, two statements, under 64 KB over the reference datasets), and a list opens that read for its first three cards only. `/api/deleted` read every object's latest body and now reads deletions by index, newest 200 | `test_scale.py` D-9 list pages, `test_store_scale.py` | enforced |
| D-9 | `/api/model` | Returned the whole model, 2.97 MB at the reference catalog. It is now an index without datasets' fields and value mappings' values (0.68 MB); whole elements, diagram cards, search and field certification are separate bounded reads. The index still grows with the number of elements and passes 1 MiB near 750 datasets | `test_scale.py` D-9 model bytes, `test_model_index.py` | enforced |
| D-10 | Sidebar, Search, Datasets, Objects, relationship and definition forms | Drew every dataset, field or relationship of the model. List pages now draw 50 rows with **Show more** and a filter, the sidebar names 20 datasets and links to the rest, and datasets, fields, value mappings and bindings are chosen from the first 30 matches of a server search. The header search and the Model view's find ask the server. A dataset still shows its own fields and relationships. Selecting one of 200 relationships for the assistant and resizing the panel use the loaded index without extra object reads. The import query selector and **Show all** in the Model view still show all entries | `e2e/model-scale.spec.ts` (lists, pickers and relationship selection), `e2e/modeling.spec.ts` (pickers) | enforced |
| D-11 | `/api/validate`, change set review, the publish refusal | Returned every issue of the model. Each now returns a page of at most 500 issues, 100 unless asked, errors first, with the count at each level. Health and validation also recomputed structural validation, 0.45 s on the 500-dataset catalog, on every page load; it is kept until the model's content or the saved schema changes | `test_scale.py` D-11, `test_checks_api.py` | enforced |
| D-12 | Schema snapshot | Held in memory as saved JSON, again as a parsed list for search and the technical page, and as parsed keys: 136 MB at the reference scale with the search documents. The snapshot is now held once, as the JSON, and a table is parsed when it is read; search and the technical page keep what they derive under the snapshot's revision (71 MB in all). Memory still grows with the schema, 1.9 KB a table | `test_scale.py` D-12 | enforced |
| D-13 | `technical.profile`, `technical.key_check`, `technical.sample_values` | Read whole tables within `CATALOG_QUERY_TIMEOUT_S`, so on a very large table they timed out instead of answering. Now each reads the first `CATALOG_CHECK_MAX_ROWS` rows and reports `truncated` | `test_scale.py` D-13, `test_checks.py` | enforced |
| D-14 | Knowledge Studio inference | Candidate contracts went into the prompt as whole definitions, so a 400-field dataset among them was sent with every field (82 KB at the reference catalog). `inference.prompt_contracts` now sends a dataset by its key, the fields that are contracts themselves and the fields the query reads, with the others by name or by count, within `CONTRACT_BYTES` (16 KB); every key is kept | `test_scale.py` D-14, `test_studio_modeling.py` | enforced |
| D-15 | Follow-up questions | New with server-kept conversations: a follow-up could have carried every earlier turn, and each plan of a wide dataset names every column. The store is read for a fixed number of turns, the shown conversation stays within its token budgets and the request's remaining room, and no plan is cut part way | `test_scale.py` D-15, `test_conversations.py` | enforced |
| D-16 | `planner` value matching | Compiled one regular expression per label, synonym and code of the chosen dataset and its direct relationships for every question, and once more for a repaired plan. Value words are now found by lookup in an index built once per catalog content (`values.Lexicon`), by the words of the question | `test_values.py` | enforced |
| D-18 | `cards.planner_context` field lines | Wrote every value of a field's mapping on its line, so a field mapped to thousands of codes lost its whole line to the budget, and wrote no synonym at all. A line now lists 30 values with their synonyms, the ones the question names first, and counts the rest | `test_cards.py` | enforced |
| D-17 | `cards.card` for a value mapping | Listed the first 40 labels and every synonym on one line, so the labels after them were not searchable and a long card was cut at 8,000 characters for embedding. The card now tells every label with its codes, synonyms and description, in parts within the embedding input when it is long | `test_cards.py` | enforced |
| D-19 | Word search (`ihub_retrieval`) | Kept a tokenizer, a 13-word stop list and a scoring formula of its own. The words a question is asked with ("how many … are there") are rare in the cards, so they outweighed the words the question was about and sent it to the wrong dataset, and a second stop list in `studio/consumption.py` disagreed with the first. Words are now read, stemmed and ranked by SQLite FTS5 in memory, with the Snowball English stop list left out of the question. A word in a name counts a fixed amount, so a long card does not hide its name. A search is one statement answering in one row, so searches of one index run side by side on four connections. The reader and the ranking have since moved into the app, the same for every database (D-21) | `test_retrieval.py`, the full-sentence cases of `evaluate_answers`, `test_scale.py` D-3 and D-5 | enforced |
| D-20 | The app's own stores | Were SQLite files only, written with SQL text in sixteen modules, so several app instances could not share a catalog. They are now one set of table definitions and Core statements that run on SQLite, PostgreSQL and Azure SQL (`CATALOG_STORE`). On a server each statement is a round trip: a request reads the model in 2 to 4 statements and an edit sends 11, whatever the catalog's size. Found on the way: a model read without an `ORDER BY` listed datasets in any order on a server, which moved routing; and a serializable `MERGE` deadlocked concurrent run records on SQL Server | `test_storage.py` on each database, `test_scale.py` D-20, the app suite with `CATALOG_TEST_STORE` | enforced |
| D-21 | Word search (`storage.fulltext`, `ihub_retrieval`) | Each app process built an FTS5 index of every card in its own memory at its first search, whatever `CATALOG_STORE` was: a second instance built a second index, a restart built it again, and the words were read by SQLite's stemmer alone. The words are now kept by the configured store (FTS5, a `tsvector` with a GIN index, or a full-text index), each text once under a digest of itself, written by the indexer and by the search that finds one missing. A search asks for the counts of its words and each word's best 200 texts and ranks those in the app with BM25F, so the three databases give the same order; an unknown word is checked for a misspelling in one more statement. At 18,517 texts a search by the store takes 16 to 24 ms at the median and the first build 2 to 8 s. Found on the way: a table asked for by its name came after the relationships named after it until names were scaled by length, and a process forgot what the index held after every prune | `test_scale.py` D-21, `test_fulltext.py` and `test_search_relevance.py` on each database, `tools/scale_words.py` | enforced |
| D-22 | Word search on a server (`storage.fulltext.Mirror`, `ihub_retrieval.MemoryIndex`) | With the index in the store, a search took 17 to 26 ms where the index a process built for itself had taken 8, and sent a PostgreSQL or Azure SQL store 6 to 8 statements (9 to 11 with a misspelt word), half of them setting the lock wait of the read that followed. A pooled connection is now told its lock wait once, and a server answers searches from a copy of the index in its memory: filled in the background at start, written with the store, following other instances by the store's count of writes, and bounded by `CATALOG_SEARCH_MEMORY_MB`. At 18,517 texts a search takes 10 ms on every store, 7 of them the model's digest, and sends no statement; the copy takes 22 MB and 12 statements to fill. Left: the digest, and a copy for each process | `test_scale.py` D-22, `test_fulltext.py` and `test_search_relevance.py` on each database, `test_memory_index.py`, `tools/scale_words.py --memory` | enforced |
| D-23 | Search stages (`explain=True`), the retrieval notebooks | New: a search can say what each of its stages produced. Each ranking in the stages holds at most the rank window (200, or four times the limit) whatever the catalog holds, nothing is gathered without `explain`, and no request asks for it. A notebook opened on a configured catalog is developer work, not a request path: it copies the published model or one draft, the saved schema and every record of the store's word index into memory (as a server's copy holds them, 22 MB at the reference scale), adds the cards the index lacks, and embeds every card (offline by a stand-in; with the configured models it stops past `embed_limit`, 500 cards, unless told more). Left: on a large catalog `lab.open` passes all of that through one JSON file and fits the stand-in in the notebook's process, in memory and time that grow with the catalog; it has been run on the samples and a seeded scratch catalog only | `test_explain.py` (window), `test_lab.py` (embed limit) | enforced |
| D-24 | Answer summaries (`insight`, `frames`), `POST /api/ask` | New: with `summary: true` an answer is followed by a summary the model writes from a profile of the rows and typed queries over them, never from the rows. The prompt, each query's output, the calls and the queries are bounded whatever the answer holds; a frame holds at most 2 million cells, the first rows of a wider and longer answer; the source is sent at most one more statement, a count behind the answer's limit, within the query time limit; and a stream sends the rows once, in the `partial` event, with a closing `result` of a few KB. The rows an answer returns are now settings (`CATALOG_ANSWER_ROWS`, `CATALOG_ANSWER_MAX_ROWS`), with 50,000 still the most. Left: an answer is one statement and one response, so nothing reads past 50,000 rows; each summary in progress holds its frame in memory; the model's figures are not checked against the outputs it was given | `test_scale.py` D-24, `test_answer_summary.py`, `test_frames.py` | enforced |
| D-25 | Knowledge Studio and query extraction of a join keyed by several tables (`studio/modeling.py`, `extract.lookup_finding`, `studio/verification.py`) | New: a reviewed join whose key comes from several tables is told from the table that holds one row of each of the others, which reads their parts of the key as lookup fields (D-27), up to three declared-key steps away. Lowering and extraction walk the query's own joins and read nothing of the source to choose that table; extraction measures the new relationship and each step it would add once, on a bounded prefix, as it does any relationship, and does not offer a step whose declared key the rows read contradict; validation still sends the reviewed SQL and the compiled query once each within the comparison's row and time limits, and the data checks of the dataset that gained the fields read their bounded prefix. Left: not run on a 100M-row table; a filter on a lookup field is applied after its joins and reads every row of the dataset, where a filter on the other dataset through its relationship does not | `test_scale.py` D-25, `test_studio_modeling.py`, `test_flows.py` | enforced |
| D-26 | The modeling assistant's turn context (`assistant_context.build`, `store.proposals_about`, `store.proposal_counts`) | Described every proposal of the active change set into every turn (one statement reading every body, 29 proposals took 12,200 characters of a turn about four tables), and offered the eight best search hits as candidates, several of them cards of one dataset. Now three statements read a change set's proposals, at most 21 bodies, whatever it holds: the newest 20 about what the turn concerns, and two aggregates that count the rest by status and by element. New with it: the tables the turn's query names are looked up by name, the first 12 of them, each dataset a required section that starts shortened when it is wide and shrinks with the dependencies; tables with no dataset are read from the saved schema snapshot with no source statement. At the reference size a query naming 17 tables, the widest dataset among them, names 12, sends the source nothing and needs 12,731 of 32,768 tokens; a 500-proposal change set is read in three statements and 20 bodies. Left: the candidates' search is unchanged (one search of at most 30 hits a turn); open questions are still filtered from the newest page of them | `test_scale.py` D-26, `test_store_scale.py`, `test_assistant_authoring.py` | enforced |
| D-27 | Lookup fields (`lookups`, `compiler.source_tree`, `technical`, `checks`) | New: a field can read a field of a related dataset through one to three relationships that each keep one row. It compiles to LEFT JOINs to derived tables that project only the fields a path needs, and only for the lookups a statement names, so a statement that names none is the SQL it was (earlier a looked-up field was a scalar subquery in every statement of its dataset, which SQL Server spooled when the matched column had no index). Lookups that share the start of a path share its joins, and a nesting of lookups stops at six. Validation follows each lookup field's path in the model alone: on the 500-dataset catalog with 1,515 lookup fields in 327 datasets it sends the source nothing and takes 0.5 s, as it did without them, and a query that names every lookup of its dataset compiles in 8 ms, with at most 6 joins. A profile and a key check join only the lookups they read and still read the first `CATALOG_CHECK_MAX_ROWS` rows. Left: a lookup that is read costs a join for each step, so the dataset it reaches needs an index on the matched key, without which the database scans or hashes that table once per statement, inside the statement's time limit; a key check over a lookup field joins before it counts; a declared cardinality that the data does not bear out repeats rows, which the relationship's cardinality check reports from its bounded prefix and nothing stops at query time; measured on an Azure SQL source on 2026-12-20 is plan shape, not speed, over tables of 2,039, 1,100, 2,735 and 50 rows: a statement that names no lookup reads its own table alone; one that names a one-step lookup adds one join and a two-step lookup two, hash joins over scans at that size; the typed form of a four-table join keyed through the chain returned the reviewed SQL's 2,735 rows exactly. Filtered to one row of the home, the home and one looked-up table are read by index seeks and the other is still scanned, because its matched column is the second column of a composite primary key and has no index of its own | `test_scale.py` D-27, `test_semantic_query.py`, `test_lookups.py` | enforced |
| D-28 | The modeling assistant reading and staging a reference query (`assistant._read`, `assistant._apply_finding`, `store.draft_revision`) | Every reading of a query measures each of its joins on the source (three statements a join, each over a bounded prefix), and the assistant read the query again for every further page of its findings, for every staging (once to check that the chosen finding was still what the model had read, and once to list what remains) and after every refused staging. The model named a finding by a 12-character digest it had to copy, miscopied it in five live turns of five, and each refusal cost two more readings: staging one finding of a four-table query on Azure SQL took five readings, 60 source statements and five model calls. Now the turn keeps what it read, with the revision of the draft it read from (a digest of its elements, kept with the model the counters of D-8 find), and names each finding to the model by a small number. A further page and the same query asked again send the source nothing while the draft holds what it held; a staging compares the revisions under the catalog's write lock, one statement on the store while nothing was written and a draft built again from the store after a write to another change set, and reads the query again only when this draft changed; a wrong number is refused from memory. The same Azure turn on 2026-12-20: two readings, 19 source statements, three model calls. What a turn keeps is one reading, the findings of one query with their proposal bodies, until the request ends. The reading that lists what remains after a staging measured every join again; what a reading measured is now kept (D-29) | `test_scale.py` D-28, `test_workbench_assistant.py`, `test_store_scale.py` | enforced |
| D-29 | Reading a reference query again, and staging from the SQL page (`technical.match_stats`, `extract.apply_options`, `store.draft_revision`) | A query is read again whenever its draft changes: by the assistant after every staging and for every follow-up message, and by the SQL page after every accept. Each reading measured every join on the source (three statements a join, each over up to `CATALOG_CHECK_MAX_ROWS` rows of a side). "Accept all safe" sent one request and one transaction for each finding, none with the draft's revision, so a failure part of the way left the earlier ones staged. Now what the source answered to a measurement, figures or a refusal, is kept with the source's saved results for `CATALOG_MEASURE_MAX_AGE_S` (600 s) under a digest of both sides' SQL, the key and the row limit: a reading sends one statement to the saved results for each join, and three to the source only for a join that has no answer young enough; measuring on request always asks the source. The SQL page sends its choices, 200 at most, in one request with the revision of the draft they were read from, and they are staged in one transaction or not at all. A draft's revision is a digest of its elements, worked out once for each state of a draft and kept with the model: about 30 ms for the 500-dataset catalog, and 16 ms to build a draft again and find it unchanged after a write to another change set. At that catalog a second reading of a query with two joins sends the source nothing where it sent 6 statements, and so does the reading after a staging. On Azure SQL on 2026-12-21 the turn of D-28 took two readings, 16 source statements and three model calls; the query read again from the SQL page afterwards sent the source nothing and took 0.01 s, where a reading had taken 12 statements and about 1.3 s; and a staging after a write to another change set read the query once, for what remains, and sent nothing. Left: a dataset whose definition changed in any way, a field added, is other SQL, so its joins are measured once more; a kept refusal is told again for the same time unless someone measures on request; evidence can be as old as the setting allows, and says when it was measured; after a write to another change set a draft is still built again from the store at its next read (D-8), which a write counter for each change set would save | `test_scale.py` D-29, `test_checks.py`, `test_flows.py`, `test_workbench_assistant.py`, `test_store_scale.py` | enforced |
| D-30 | A count grouped by a related field, and the names of a typed query (`compiler.resolve_field`, `compiler.normalize_fields`, `deps.query_names`) | New: a count's groups, like a metric's dimensions, may name a field one relationship away, and a field written `dataset.field` is read as the field. Two questions on a larger catalog were refused for writing just that. A name is resolved in the model alone: a relationship by its name, a dataset by the relationships of the query's dataset. Each relationship a statement groups across is one LEFT JOIN on the relationship's key, the statement metric dimensions already sent, under the row and time limits of any answer, and a statement that names no related field is the SQL it was. Only a relationship that keeps one row for each row is joined, so no row is counted twice; one that can match several is refused before any SQL is written. What a stored query depends on, and a rename of what it names, read the model alone. At the reference catalog each of the 600 relationships compiles to one join (4 ms a statement), a count of the 10,000-row child by its parent's code is one statement returning 1,981 groups that add up to 10,000, and its dependencies are read with no source statement. The planner's instructions and the query shape, which is also part of the assistant's `run_query` tool, grew by about 100 and 110 tokens (406 and 447 characters), a fixed size; the shape says which relationships a group may cross and to name the relationship, so a plan the compiler would refuse is not written, and one that is costs the single repair request. Left: the join needs an index on the matched key of the dataset reached, as a lookup does (D-27), without which the database scans or hashes that table once per statement, inside the time limit; a declared cardinality the data does not bear out repeats rows, which the relationship's cardinality check reports from its bounded prefix and nothing stops at query time; a group two or more relationships away is still a lookup field; not run on a 100M-row table | `test_scale.py` D-30, `test_semantic_query.py`, `test_planner.py`, `test_query_names.py` | enforced |
| D-31 | Importing a data dictionary (`dictionary.read`, `dictionary.plan`, `dictionary.apply`, `catalog_api.dictionary_files`, `store.stage`, `store.publish_change_set`) | New: a file with a row for each domain, table, column, relationship and query example becomes a catalog in one change set, published at once or left for review. A file is at most 20 MiB (a workbook may unpack to 200 MiB), 40 sheets, 200 columns and `CATALOG_DICTIONARY_MAX_ROWS` rows (200,000), and is read a sheet and a row at a time: a longer one is refused at the limit without being read to its end. Tables and columns are found by name in the saved schema, 400 names a statement, and types, keys and foreign keys come from there: a check and an import read no table, and ask the source one statement only about names the saved schema lacks (none at all when more than 400 are missing). A check writes nothing and says what each choice brings in. A catalog is built for `CATALOG_DICTIONARY_MAX_DATASETS` datasets (500; 2,000 at most): a file above that asks which of its domains to import, and "everything this connection can see" above it is shown with its numbers and refused (9,900 datasets and 150,000 fields on the 10,000-table schema, refused after 3 statements), because the model index passes 1 MiB near 750 datasets (D-9). An import stages its elements in runs of rows (`store.stage`) and publishes them with their marks in one transaction, no statement with more than 500 parameters. Measured on SQLite with the generated schema: a file of 7,460 rows (552 KB) describing 499 tables is checked in 6 statements and about 1 s, with a 1.8 KB answer whatever the file holds (lists are cut to 50 and problems to 200), and imported in 266 statements and 2.1 s as 499 datasets, 6,960 fields and 391 relationships, 7,851 definitions marked unreviewed; a table of 1,000 columns is one dataset in 65 statements and 0.24 s; the same file checked again is 3 statements and nothing to do. With the catalog's own state on a server (PostgreSQL 17 and SQL Server 2022 in containers on the machine that ran the import, 2026-12-23), an import of 499 tables and 6,610 columns took 2.4 s in 221 statements on PostgreSQL and 2.7 s in 117 on SQL Server, where an upsert is one prepared MERGE sent with an array of rows, against 2.1 s in 222 on SQLite. Left: "Publish now" runs no source data check, so a key or a cardinality the file states is taken on trust until someone runs the checks; a plan holds what the file says and the published model in memory and reads every unreviewed mark once (8,853 rows at this size); "everything" above the limit waits for an index that pages; the servers measured were a round trip of well under a millisecond away, and on a store 5 ms away the import's 221 statements add about a second, part of it under the catalog's write lock | `test_scale.py` D-31 (both checks), `test_dictionary.py`, `test_dictionary_files.py`, `test_dictionary_api.py` | enforced |
| D-32 | The unreviewed mark (`store.unreviewed`, `store.unreviewed_counts`, `store.mark_reviewed`, `store.certification_status`, `trust`, `/api/review`) | New: a definition published without a person's review has one row in `unreviewed` saying where it came from (the dictionary, the source's own names, or a model), so the mark grows with the catalog: 8,853 rows after the import of D-31 and its fill-in. No page reads them all. The model index carries each dataset's counts, not a reference for each field (0.63 MB at 500 datasets with every definition marked, 4 statements). Home and the banners read totals from one grouped statement (`/api/review`: 404 bytes, 3 statements). A dataset's page reads the marks of that dataset alone: 0.49 MB and 4 statements for the 1,000-field dataset with every field marked, 0.45 MB before a model described a third of them. An answer reads the marks of the definitions it used (4 statements) and its `trust` block lists 30 at most (`trust.LISTED`; 1.4 KB for an answer that used 6). "Mark reviewed" takes 500 references a request (`REVIEWED_AT_ONCE`; 501 are refused): 500 are cleared in 10 statements of at most 401 parameters, and a dataset with its 1,000 fields in 8 statements, by its prefix and not by naming them. Left: the 1,000-field dataset is still a response of about 0.5 MB, as it is without marks, and its Fields tab filters what it loaded; nothing reviews a domain's 7,000 definitions in one action, by design: a person reviews a dataset or the fields they select | `test_scale.py` D-32, `test_unreviewed.py`, `test_store_scale.py`, `test_dictionary_api.py` | enforced |
| D-33 | A model writing the text definitions lack (`gapfill`, `budgets.DescribingBudget`, `imports`) | New: after an import, or from a domain or dataset page, a model writes the labels, descriptions and row meanings that are missing. It is sent names, types, keys, relationships and the text the file gave, never rows, so the source receives no statement. A dataset is one call, or one for each part of a wide one: 60 fields at most (`gapfill.PART`), 16,000 characters of them (`PART_CHARS`) and no more than the model has room to answer (22 fields a call with the test model's profile). Every prompt of the 500-dataset catalog was built without a model: 508 prompts, the largest 11,215 characters, under the bound of the instructions plus 16,000 for the part, 2,000 for the dataset's other fields, 12 relationships and two headings. The estimate a person sees before starting is counted the same way: 511 calls, 5,932 texts for 2,966 definitions, about 535,000 input and 201,000 output tokens for the 499 datasets, and 16 calls for the 334 undescribed fields of the 1,000-column table. A go spends at most `DESCRIBING_MAX_MODEL_CALLS` calls (1,000) and `DESCRIBING_MAX_RUN_COST_USD`, four datasets at a time, and what it wrote is staged as proposals and published every 50 datasets. With a scripted model and a budget of 40 calls the go ended at exactly 40 calls with 40 datasets described, 459 left and nothing lost, and the page says 13 goes; the 1,000-column table took the 16 calls estimated, the largest request 6,892 characters, 668 texts written. A job asks about each dataset once: the next go starts after the last dataset the job finished with (`fill["after"]`, moved and counted together as each is passed, so a go that ends on an error or loses its worker is as right as one that ends on its budget), whatever the model left empty there, so the calls of a job are those of its estimate however many goes it takes and however much the model declines. A dataset that all a go may spend wrote nothing for is counted as failed and passed, so no budget holds a job in one place. A label the model writes exactly as the import made it from the source's name changes nothing that could be published, so its mark is told instead (`store.mark_answered`, one read and one write a dataset) and no later job asks for it. The job and its estimates read the marks of the datasets they cover, not the catalog's. Each dataset described is a recorded run: about 21 store statements a dataset (852 for 40), 93 for the wide table. Run with a real reasoning model (`openai:gpt-6-luna`) on the licensing sample with everything brought in, 7 datasets and 43 definitions, at 3 calls a go: 3 goes, the 7 calls estimated, each dataset asked once, 25 seconds of work, 10,372 tokens for an estimate of 10,931 and $0.0027 for an estimate of $0.0025, 84 texts written and 4 left empty, and a job started afterwards had the two definitions those belong to to ask about. Left: the time is the model's, about 510 calls four at a time for 500 datasets, 2 to 8 seconds a call with that model; reasoning tokens are not in the estimate (2,816 of the 4,081 output tokens that model was billed for), so a reasoning model can cost more than the page says; a go runs in a thread of the server, so one a restart ended reads as interrupted two minutes later (`imports.STALE_S`), keeps what it wrote and waits for someone to continue it; a model that sees names and no rows writes what the names suggest, which is why its text is marked until a person reviews it | `test_scale.py` D-33, `test_gapfill.py`, `test_dictionary_api.py` | enforced |
| D-34 | Publishing tables picked in the Technical catalog (`dictionary.picked`, `technical.table_names`, `POST /api/technical/datasets/check`, `POST /api/technical/datasets`) | New: tables ticked in the Technical catalog are published as datasets in one action, where each took a visit to its own page before. A selection is a data dictionary that names tables and says nothing about them, so it takes the import's path and its bounds (D-31): names, types, keys and foreign keys come from the saved schema, no statement goes to the source, the elements are staged in runs of rows and published with their marks in one transaction, and no statement has more than 500 parameters. A request names at most 2,000 tables (`catalog_api.dictionary.PICKED`, the most `CATALOG_DICTIONARY_MAX_DATASETS` can be set to), and the catalog holds at most `CATALOG_DICTIONARY_MAX_DATASETS` datasets (500) afterwards: over that the check says how many it would be, and nothing is written. The page keeps the names ticked, not the tables, and "Select all that match" asks the server for names alone (`technical.table_names`: the name index and the domain's bindings, no column and no row count), as many as the catalog has room for. A pick writes only tables the domain has no dataset of, so unlike a file's import it does not walk the rest of the schema and does not read the catalog's unreviewed marks. Measured on SQLite with the 9,900-table schema and a catalog already at 500 datasets and 8,401 fields: with no room left "select all" returns no name, and five tables are refused after 2 store statements; with room for 500 more, the 500 names are a 10 KB answer after 2 store statements in 17 ms, the check of 500 tables is 2 store statements and 0.95 s with a 1.6 KB answer (lists are cut to 50), and publishing them is 219 statements of at most 480 parameters in 2.5 s: 500 datasets, 6,624 fields and 64 relationships from the declared foreign keys, 7,188 definitions marked unreviewed with the origin `source`, and a 29 KB answer that names the 500 datasets. Into a domain that is itself a draft they go as drafts of its change set: with a 511-table SQLite source, "select all" ticked the 495 there was room for, their check took 0.5 s and adding them 0.8 s. Checked again, the same selection is nothing to do after 4 statements, with 500 tables skipped and 50 of them listed. The writes are those of an import, measured on PostgreSQL and SQL Server under D-31. Run once with a real model (`openai:gpt-6-luna`, 2026-12-24) on the seven-table licensing sample: "select all" ticked 7 tables, the check took 0.02 s, publishing made 7 datasets, 92 fields and the 3 relationships the source declares in 0.07 s with 102 definitions unreviewed, and the fill-in made the 8 calls its estimate said, wrote 193 texts in 22 s for 15,520 tokens and about half a cent, and left the rest empty. Left: tables published this way have a label made from the source's name, no description, and only the keys and relationships the source declares (64 for 500 tables here, and none on a source that declares no foreign key), so answers rest on names until a model (D-33) or a person writes the rest, and nothing checks their data until someone runs the checks; a catalog raised past 500 datasets has a model index over 1 MiB (D-9), which is why the limit is 500 unless an operator raises it; a pick published at once does not skip a table that is only a draft in someone's open change set, so that draft later meets a published dataset of the same table, as it does after a file's import; the page of a change set with 496 proposals is a 3.7 MB answer in 2.7 s; the fill-in's record names the datasets made, up to the catalog limit of names in one record; not measured on the two server stores at this size | `test_scale.py` D-34, `test_pick_tables.py`, `e2e/technical.spec.ts` | enforced |
| D-35 | First start of several app instances on one store (`seed.ensure_seeded`, `storage.Database.first_start`) | Two app containers started together on a SQL Server store that held no catalog each saw none, and each published the first one: each emptied the catalog's tables and wrote the sample's change set, so one emptied what the other was in the middle of writing and stopped at startup with `TypeError: 'NoneType' object is not subscriptable` (2 of 3 starts of `deploy/compose.production-like.yaml` with two apps). The one-writer lock did not cover it, because it lasts one transaction and a first start is many. `ensure_seeded` now holds `first_start` across all of it: a lock by the store's name, held on a connection of its own, so one server makes the store and the others wait up to 120 s and then find it. A start on a store that exists holds it for the few statements that check the layout. Measured with three servers starting together on a store with no catalog: one published change set and a whole model on PostgreSQL 17 in 2.4 s and on SQL Server 2022 in 6.8 s, 3 runs of 3 on each; without the lock the same check failed 3 runs of 3 on each. Left: a server that waits longer than 120 s stops with `LockTimeout` and has to be started again; a blank workspace publishes nothing at its first start, and `catalog store init` as a release step is still the way to make its store before any server starts; `catalog store init` run before the first start of a sample profile leaves that catalog empty, because a store that exists is not seeded | `test_storage.py` on each database, `test_first_start.py` with `CATALOG_TEST_STORE` on PostgreSQL and SQL Server, `tools/container_check.py production-like` | enforced |
| D-36 | An embedding model inside the app's process (`ihub_fastembed`, `fastembed:<model>`) | New: a deployment that reaches no embedding API, such as one whose people work on GitHub Copilot, embeds with an open model run on the CPU inside the app. Its cost is the app's own processor and memory, so it is bounded there: the model computes on four cores at most (`FASTEMBED_THREADS`), 32 texts at once, and reads a text in windows of at most 512 tokens (`FASTEMBED_WINDOW_TOKENS`). fastembed cuts a text at the model's limit, 512 tokens or about 2,000 characters, without saying so, and cards are up to 8,000: a longer one is read whole in several windows whose vectors are averaged, so nothing of a wide table's card is dropped. The window is also what bounds memory for a model that accepts 8,192 tokens: `nomic-embed-text-v1.5-Q` peaked at 3.4 GB on 400 cards of the 1,200-table fixture read whole and at 0.8 GB in windows. Measured with the default `bge-small-en-v1.5` (67 MB of files, 384 numbers a text) on every card of the reference catalog, 18,517 texts and 1.94 million tokens: 5.9 minutes on four cores of a laptop, 53 texts a second, the slowest batch of 32 took 2.4 s, the process peaked at 0.54 GB, 109 texts were read in windows (9 at most) and the vectors take 28 MB. A question is embedded in 4 to 5 ms. Search by it on 34 questions reworded to share no word with their card found 71% among the first five, where words alone found 21% and `openai:text-embedding-3-small` 76%; the table is in the package guide. Left: the build shares the server's cores for those minutes, once for a catalog and again only for cards that change; each app process loads its own copy of the model, 0.24 GB with the library that runs it; the models measured read English; one vector for a long card moves little for one column among a hundred, which is found by its words; the 19 labelled lookups by a generated name that a search by words and meaning loses on the scale fixture are lost with the OpenAI model as well (21), so they belong to how the two rankings are combined, not to this model | `packages/ihub-fastembed/tests/test_fastembed.py` (windows, their bound, nothing lost) | enforced |
| D-37 | A person's own chat model (`catalog_api.personal`, `ihub_semantic.chat_choice`, `/api/me/chat`) | New: a person may run their own requests on their GitHub Copilot instead of the deployment's chat model. Every API request has to know its caller's choice, which is a row in the store: read for each request it would be one more statement on every page load and edit. A person's choice is kept in the process for 15 seconds, for 5,000 people at most, so a person costs one read by primary key in that time whatever they do, and the instance that writes a choice follows it at once. A request builds its own Copilot client, which holds nothing: the runtime, its sessions and its model list are one for the process (`ihub_copilot.Runtime`), with 8 model calls at once for the process and 4 for a person, 64 sessions waiting at tool requests at most, and a model list kept 10 minutes for each of 512 accounts. `/api/status` and the dialog's first read ask Copilot nothing; the runtime starts when someone asks for their models or makes a call. Left: every person on Copilot shares one runtime process on an app instance, so its limits are that instance's, not the deployment's; a choice written on one instance is followed by another up to 15 seconds later | `test_personal_chat.py` (one read for several requests, another instance's choice followed) | enforced |
| D-38 | A person's GitHub token on a shared server (`catalog_api.connect`, `ihub_semantic.connections`) | New: on a server each person's Copilot calls carry their own GitHub token, kept encrypted in the store. A model call opens one Copilot session, and a session asks for the token once: one read of one row by primary key and one decryption a call, on a worker thread and never on the Copilot runtime's loop, so one person's renewal does not hold up another's call. A token with less than 90 minutes left is renewed, which spends its refresh token: one caller takes a 30-second lease on the row with a conditional update and asks GitHub (15-second limit), and every other caller for that person, on any instance, reads the row again four times a second for at most 20 seconds. Those callers each hold one worker thread, and at most 8 calls run at once in a process, so a renewal holds 8 threads at most. Connecting, disconnecting and the dialog cost a fixed number of statements. Left: GitHub ends the old token the moment a renewal succeeds, so a call of the same person that started on it within that second fails and is asked again; a process that stops between GitHub's answer and the write loses the pair, and that person connects again | `test_copilot_connect.py` (four callers, one renewal; GitHub unreachable; refused) | enforced |
| D-39 | A person's own conversations, listed and opened again (`catalog_api.conversations`, `conversation_store.listed` and `read`, `runlog.recorded_answer`) | New: a person's conversations are listed and one is opened again, which are reads that grow with how much that person has asked. The list is a page of at most 50 of one person's conversations, read by position after a cursor, with their count: 2 statements whatever is kept, for the first page and a deep one alike. One person's conversations are one range of the index that names a conversation by its author, and `IHUB_CONVERSATION_RETENTION_DAYS` bounds how many there are. A conversation opens with a page of at most 50 turns and 100,000 characters of questions, in 3 statements: at its longest, 200 turns with questions of 32,000 characters each, a page is 4 turns and 97 KB. An answer shown again reads one turn, its one run and what the answer rests on as an answer reads that (D-20): 8 statements, and never more rows than the run kept (2 MB). None of these asks the source or a model. The Ask page asks for 30 conversations at a time, and once per pause in typing while they are searched. It opens a conversation with its latest 20 turns and reads the answers of the latest three by itself, 24 statements however long the conversation is; an earlier answer is read when the person asks for it. Left: a search (`q`) reads the questions of that person's conversations with no index to narrow it, 19 ms over 250 conversations holding 6 MB of questions on SQLite; and ordering the list sorts that person's conversations for each page, since no index is kept on when a conversation was last added to | `test_scale.py` D-39, `test_conversations_api.py`, `test_conversations.py`, `chat.spec.ts` (the answers a page reads) | enforced |
| D-40 | Accepting every proposal of a change set (`store.accept_proposals`, `POST /api/changesets/<id>/accept`) | New: ticking tables or importing a dictionary leaves one proposal for each dataset, and each was accepted by a request of its own: 10 statements and a reload of the change set's page, so about 5,000 statements for 500. They are now accepted together, those the page showed that the person's role may accept, in one transaction that holds the catalog's write lock: the pending proposals are read once with their changes and without their bodies, the draft once, and the decisions are written 400 proposals to a statement and their outcomes 96 rows to one. 500 take 17 statements and 0.2 s on SQLite, 17 and 0.1 s on PostgreSQL and 15 and 0.24 s on SQL Server, all on this machine, and no statement has more than 480 parameters. A request names at most 10,000 proposals. Left: the page of a change set shows every proposal it has, so with 496 of them it is a 3.7 MB answer that takes 2.7 s to read again afterwards | `test_scale.py` D-20 (`accept_all`), `test_store_scale.py`, `technical.spec.ts` |
| D-41 | The agent files of listed repositories (`catalog_api.repositories.sync`, `asset_store`, `/api/repositories`, `/api/assets`, `/api/investigations/choices`) | New: a sync reads a repository's branch and keeps it as one snapshot. At its limits, 1,000 files for a coding assistant among 20,000 others, it asks GitHub 1,002 times: for the branch, for the tree and for each file once, six at a time. When the branch has not moved it asks once. The files are written 34 to a statement: 38 statements in all, and none has more than 468 parameters. With 50 such repositories, the most one file may list, a page of 50 to 200 assets is 4 statements and 20 to 80 KB, and what a person can pick from is at most 100 agents and 100 skills, 9 statements and 35 KB, with a search for the others. The list of repositories named the last 200 changed files of each, 1.3 MB for 50. It names the first 20 and counts them all: 165 KB. The files are made sense of within the same two minutes and any one of them may ask for so much (100 files named with `@`, 100 servers, 100 patterns written out), so a repository made to be slow stays cheap: 990 instructions that name 100 files each take 1.1 s to sync and 0.13 s a page. Left: a sync of a branch that moved reads every file again, 1,002 of the 5,000 requests GitHub allows one person in an hour; front matter is read at 0.3 MB a second, 22 s for 6 MB of it; a preview that names 20 files takes 6 s against 990 instructions that each have the hardest pattern there can be; and a page puts every matching asset of the listed repositories in order for each request, since no index serves a search in names and descriptions, 0.1 s over 50,000 files on SQLite | `test_scale.py` D-41, `test_repositories.py` | enforced |
| D-42 | Planning and running an investigation (`investigation.plan`, `investigation.run`, `investigation.evidence`, `store.certification_status`) | New: a run is given a definition, what it rests on and a team's files, and may read more. The definitions take at most 60,000 characters and are shortened, down to 3,000, until the files, the question and the reads that are left fit what the chat model takes. The files are never cut: with more than fit, nothing runs and the preview says so. For the dataset with 200 relationships, a skill with its references and the instructions of 8 folders, a run is given 25 definitions and told of 30 of the 396 near them, its two requests are 21,500 and 25,300 tokens of the test model's 32,768, each read returns at most 6,000 bytes and a fourth is refused. Five such skills need 60,600 tokens and are refused whole. No statement goes to the source: what is open is read from kept check results. How far each definition was reviewed took two statements a definition, 62 statements for that preview and 246 when the definitions had to be shortened. They are now read a kind at a time: 16 statements for the preview, 21 with shortening and 40 for the run. Left: a preview is planned again at each change of the form, and reads the list of the snapshot's files for it, 1,000 rows without their texts in one statement | `test_scale.py` D-42, `test_investigation_plan.py`, `test_investigation_run.py` | enforced |
| D-43 | A person's own investigations, listed and opened again (`investigation.history`, `/api/investigations`) | New: what one person ran is kept as long as their conversations (`IHUB_CONVERSATION_RETENTION_DAYS`) and listed for them alone. A page of 30 to 100 is read by position with its count, 2 statements and 9 to 22 KB, without what the runs used or answered. One at its longest, 40 statements of 600 characters that cite 25 definitions each, with 50 open points all sent to their owners, opens in 4 statements and 109 KB: the owners' answers are read together. Left: as for conversations (D-39), a search reads that person's questions with no index to narrow it, 6 ms over 250 on SQLite | `test_scale.py` D-43, `test_investigation_history.py` | enforced |
| D-44 | Connections to Azure SQL and SQL Server that nobody used for a while (`azure_auth.odbc`, `AzureSqlSource.make_engine`, `storage.engine.server_engine`) | The ODBC driver manager kept a second pool under SQLAlchemy's. It was meant to be off and was on: pyodbc reads that setting once, at its first call into ODBC, and the app asked for the installed drivers before it set it; signed in by a connection string, it never set it. Azure SQL closes a connection that has had no statement for 30 minutes. SQLAlchemy's ping found the first closed one, and for each of the others the driver manager gave the same closed connection back as a new one, which is not pinged: a read of the source or of the store then failed with `08S01`. The more requests had run at once before the quiet time, the more failed after it. `odbc()` now turns that pool off before anything of ODBC is used. Measured on Azure SQL with three connections left alone for 32 minutes: it closed all three, and two of the next three reads failed; now none does. Left: a statement whose connection is lost while it runs still fails and is not sent again; and a process that needs more than five connections at one moment signs in again for each one beyond them, as it does on PostgreSQL (2 to 5 ms more to a SQL Server on this machine, 0.2 to 0.6 s to Azure SQL over the internet) | `test_storage.py` on SQL Server, `test_azure_unattended.py` | enforced |
