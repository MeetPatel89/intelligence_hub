# Producer licensing test data

The [baseline](baseline/) contains seven UTF-8 CSVs and a ready-to-run SQL Server / Azure SQL insert script for the sample's seven `dbo` tables. Seed 42 and an as-of date of **2026-01-01** produce the following counts across AL, CA, FL, GA, NC, NY, TX and VA. The 1,100 producer keys represent 1,000 fictional agents and 100 fictional agencies.

| Table | Rows | Grain |
| --- | ---: | --- |
| PRODUCER_IND | 2 | Producer type (1001 Agent, 1002 Agency) |
| PRODUCER_KEY | 1,100 | Producer user ID |
| RegEd_LOA_Codes_Licenses | 25 | Jurisdiction and line-of-authority (LOA) code in the baseline |
| PRODUCER_LICENSES | 2,026 | License line |
| PRODUCER_LOA | 2,722 | License-to-LOA association, including removals |
| AGENCY_CONTRACTS | 159 | Agency contract header |
| AGENT_CONTRACTS | 1,545 | Individual contract |

## Load into the existing schema

Select an isolated test database with the seven empty tables. The script checks all seven under transaction locks before inserting, inserts the fixed Agent and Agency indicator IDs and commits the whole fixture together. A populated target or repeat load stops with an error. Run the verification script independently as often as needed. The loader needs SELECT and INSERT on the seven tables and ALTER on dbo.PRODUCER_IND for IDENTITY_INSERT. The verifier needs SELECT.

From the repository root, substitute your test server and database. These commands use ODBC `sqlcmd` and Microsoft Entra authentication. Use your usual client authentication for a local SQL Server.

```bash
sqlcmd -S "$SQL_SERVER" -d "$SQL_DATABASE" -G -b -i samples/producer_licensing/baseline/load.sql
sqlcmd -S "$SQL_SERVER" -d "$SQL_DATABASE" -G -b -i samples/producer_licensing/baseline/verify.sql
```

The loader creates no table, and the repository holds no SQL Server DDL for them. For a fresh test database, create the seven tables in `dbo` first: [dictionary_demo.py](dictionary_demo.py) lists every column with its type and keys, as it builds them in SQLite. On SQL Server, give each table's own ID column the `IDENTITY` property: the loader leaves those columns to the database and sets only the two `PRODUCER_IND_ID` values itself.

The CSVs preserve leading zeros and use the literal `\N` for SQL NULL. Dates use ISO 8601. Agents and agencies draw system-generated, digit-only `PRODUCER_USERID_C` values from a common sequence stored as `VARCHAR(50)`. Identify the role through `PRODUCER_KEY.PRODUCER_IND_ID`. The loader preserves IDs 1001 and 1002 even if the database identity sequence has advanced.

The separately maintained [walkthrough reload script](reload_walkthrough.sql) clears the seven tables in a dedicated demo database and loads additional Agency mappings. Its counts differ from the generated baseline and its verification manifest.

## Add agency licenses to the walkthrough

Run [load_agency_licenses.sql](load_agency_licenses.sql) against the populated walkthrough database. It inserts 13 synthetic active licenses for 12 existing `1002` producers across AL, CA, FL, GA, NC, NY, TX and VA. Each license has one open LOA mapped to health, life, or property and casualty through the walkthrough's `Agency` RegEd mappings. The script needs SELECT on `PRODUCER_KEY`, `RegEd_LOA_Codes_Licenses`, `PRODUCER_LICENSES` and `PRODUCER_LOA`, and INSERT on the last two.

```bash
sqlcmd -S "$SQL_SERVER" -d "$SQL_DATABASE" -G -b -i samples/producer_licensing/load_agency_licenses.sql
```

On a fresh walkthrough fixture, the script reports 13 license inserts and 13 LOA inserts. If you already ran the three-license version, the expanded script reports 10 inserts per table. Running it again reports zero inserts. After a walkthrough reload, rerun this script to restore the agency license examples.

## Test the agent

To start with an empty catalog and model your own SQL through the UI, select the blank Azure SQL workspace and follow the authoring walkthrough. [Entra sign-in and building a catalog from scratch](../../docs/azure_sql_workspace.md)

For the catalog's optional model integration, `IHUB_CHAT_MODEL=openai:<model>`
uses OpenAI Responses with `OPENAI_BASE_URL` and `OPENAI_API_KEY`.
Historical `LLM_*` settings also select Responses. The fixture's reference SQL
and expected counts provide the checks for either integration.
[Model configuration](../../README.md#optional-llm-configuration)

To try verified queries, upload [studio_queries.csv](studio_queries.csv) on **Knowledge Studio → Add queries**. It uses the documented columns `query`, `label`, `description` (the business question) and `ai_context`. [studio_queries.json](studio_queries.json) holds the two queries the Studio walkthrough and browser tests use. After publication, ask a question on **Ask** in other words to see the "Did you mean…" suggestions; turn on **Trace** as a developer to see what retrieval found and what the planner saw.

Give the agent the natural-language `input` from an evaluation item and compare its numeric answer with `expectedOutput`. Each item includes the intended grain and a read-only reference query. Python calculates the expected counts from the generated records. Running `verify.sql` compares SQL results with those counts. [17 evaluation questions and answers](baseline/evaluations.json)

| Question or distinction | Baseline answer |
| --- | ---: |
| How many license lines have status Terminated (`7011`)? | 231 |
| How many distinct producers hold those lines? | 208 |
| How many individual contracts have status Terminated (`'93874864'`)? | 128 |
| How many Alabama Accident & Health association rows exist, including removals? | 81 |
| How many distinct Alabama license lines have an unremoved Accident & Health association? | 72 |
| How many license lines have zero LOA rows? | 353 |
| How many have LOA rows, all removed? | 178 |
| How many lines have license renewal dates from January 1 through January 31, 2026, inclusive? | 182 |
| How many individual contracts and distinct individuals link to agency 10000643? | 33 contracts, 32 individuals |
| How many agents have an undeleted Alabama license with exact status Active and an unremoved Accident & Health LOA on that line, plus a Completed individual contract linked to a header? | 23 |

The manifest gives counts and sample business keys for every scenario the fixture was made to cover. Examples include a duplicated license number on separate lines, a leap-day effective date, renewals at 0/30/31 days, a terminated license with an open LOA, a header without contracts and a contract without a header. The report includes per-column NULL rates and status frequencies. [Scenario witnesses and checksums](baseline/manifest.json) · [Generator validation](baseline/validation.json)

## Generate another fixture

Run from the repository root. The generator uses the Python standard library and writes files offline. It reads the tables' column definitions and value domains from a reference pack in `data_reference_artefacts/`, which the repository does not hold: without it, use the baseline as it is.

```bash
uv run python -m samples.producer_licensing.generate --output /tmp/producer-baseline

uv run python -m samples.producer_licensing.generate \
  --scale smoke --seed 73 --as-of 2024-02-29 --jurisdictions AL,NC,TX \
  --profile fanout --firm-encoding description --agent-encoding id_string \
  --output /tmp/producer-fanout
```

Smoke uses 24 individuals and 10 agencies. Set `--individuals` and `--agencies` for a custom size. The minimum population of seven individuals and four agencies preserves the curated cases. Selecting one state omits the nonresident case. Excluding Alabama omits its documented examples. The optional fanout profile adds a second product-line mapping for one state/code pair. Each generated bundle has its own verification script and expected answers.

The reference pack gives the license and contract domains and the Alabama examples `LTP_AL_B` and `LOA_AL_A`. The generator uses 12 license statuses and all nine contract statuses in the baseline. Contract ID strings are a fixture storage choice. The firm status binding, header join, global uniqueness of license-line IDs, other state codes and distributions are fixture assumptions. LOA appointment IDs are NULL because the schema has no appointment parent. The manifest records each code's origin and the assumptions. [Codes and assumptions](baseline/manifest.json)

## Ask with a team's agent

[investigation_demo.py](investigation_demo.py) starts the licensing sample with an agent, two skills and instructions as a team keeps them in Git. A folder stands in for the repository on GitHub, and a file changed there is a new commit:

```bash
uv run python samples/producer_licensing/investigation_demo.py
```

[Five steps, from a sync to a cited answer](../../apps/catalog/README.md#try-it-in-five-minutes-without-a-github-server). With `--repositories FILE` the files come from [a repository on GitHub](../../apps/catalog/README.md#try-it-on-a-repository-on-github) and no folder stands in for it.

## Start a catalog from the data dictionary

[data_dictionary.csv](data_dictionary.csv) describes the seven tables in business words, one row for each object: the domain, the seven tables, 51 of their 92 columns, three joins the database does not declare and two questions with their SQL. It leaves out each table's surrogate ID and audit columns and a few contract columns, and gives `LIC_NOTES` and `Producer_Type` a label and no description, so an import shows what a file covers and what it does not. Import it on **Data dictionary** in a workspace whose source has the seven tables, or check it from a terminal with `uv run catalog dictionary check samples/producer_licensing/data_dictionary.csv`.

To try it without a database, start a disposable workspace on a SQLite copy of the baseline. It has the same tables, column types, primary keys and three declared foreign keys, an empty catalog and no model:

```bash
uv run python samples/producer_licensing/dictionary_demo.py
```

The check finds all seven tables and 51 columns. "Only what the dictionary describes" makes 1 domain, 7 datasets, 51 fields and 6 relationships, and "everything this connection can see" 92 fields, the other 41 named from their columns. The file states the three inferred joins as many to one: a producer's type, a line of authority's license line, and an individual contract's agency contract. It draws no relationship to `RegEd_LOA_Codes_Licenses`, since a line-of-authority code is matched on state and code and can match several rows. Nothing checks those statements against the data at import: **Run checks** does. Add `--directory` to keep the workspace and `--port` to move it. [What an import does](../../apps/catalog/README.md#start-from-a-data-dictionary)
