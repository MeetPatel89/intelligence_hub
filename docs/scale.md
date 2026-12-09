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

## Register of known violations

Status is **open** until a change enforces the rule with a check, then
**enforced**. **Backlog** items degrade cost or answer quality at the reference
scale without failing; each is tracked by an expected-failure check where one can
be written deterministically.

| ID | Where | What happens at the reference scale | Status |
| --- | --- | --- | --- |
| B-0 | `SqlSource._discover` | Binds every table name into each reflection statement; times out at 1,198 tables and exceeds the 2,100-parameter limit above about 2,100 | open |
| B-1 | `GET /api/health` | Runs every source-data check and every test on each UI change | open |
| B-2 | `GET /api/validate`, Home, dataset editor | Runs whole-model source-data checks on page load and on every edit | open |
| B-3 | `validation.validate_data`, `technical.match_stats` | Serial full scans per dataset, field and relationship; a correlated subquery per relationship | open |
| B-4 | Change set review and publish | Re-validates and re-runs every test on each view | open |
| B-5 | `GET /api/technical/tables`, Technical page | Returns and renders every table with every column in one response | open |
| B-6 | Table publish and extraction | Reflects every foreign key, unique key and index of the schema | open |
| B-7 | Assistant `list_source_tables`, `describe_table` | Enumerates the whole schema by paging, beyond the run's tool budget | open |
| B-8 | Assistant required context | Stops the run before any model call when a wide or highly related dataset is selected | open |
| B-9 | Knowledge Studio inference, validation and verification | Unbounded metadata in prompts; whole-model checks; one 5 s deadline for a whole verification | open |
| B-10 | Search index, `catalog index` | The first search waits on whole-schema discovery | open |
| B-11 | Verified query answers | Each answer lists the whole schema twice | open |
| D-1 | `routing.py` | Searches with no limit and keeps every candidate in the trace | backlog |
| D-2 | `retrieval.documents` | Serializes and hashes the model and every table on each search | backlog |
| D-3 | `ihub_retrieval` | Lexical and dense search score every document | backlog |
| D-4 | `numpy_store` | Rewrites the whole vector file at each checkpoint | backlog |
| D-5 | `cards.table_card` | Cards of wide tables are cut at 8,000 characters, so their last columns are never embedded | backlog |
| D-6 | `cards.planner_context` | Cut at a character count, mid-line, without saying what was dropped | backlog |
| D-7 | `store.py` schema | No indexes on history, proposals, questions, corrections or decisions | backlog |
| D-8 | `store.py` | The published and draft models are reloaded per call; bulk proposal merges are quadratic | backlog |
| D-9 | `/api/model`, `/api/changesets`, `/api/decisions`, `/api/history`, `/api/questions`, `/api/corrections` | Unpaged | backlog |
| D-10 | Sidebar, Search, Datasets, Objects, relationship and definition forms | Render every dataset, field or relationship | backlog |
| D-11 | `/api/validate` | The issue list for a whole model is unbounded | backlog |
| D-12 | Schema snapshot | Held whole in memory for search | backlog |
