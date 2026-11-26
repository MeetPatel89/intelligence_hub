# Producer licensing and contracting — synthetic data reference pack

Purpose: give an AI coding editor a self-contained, source-grounded specification for generating coherent, reproducible test data for the seven existing SQL Server / Azure SQL Database tables. This is a specification, not a populated database or a production interpretation of RegEd rules.

## Start here

| File | Purpose |
|---|---|
| `00_schema.sql` | Existing T-SQL DDL transcribed from the seven original screenshots; physical schema is authoritative for inserts. |
| `01_data_dictionary.md` | Column meanings, SQL types, XML crosswalk, constraints, relationship evidence and gaps. |
| `02_value_mappings.md` | Human-readable exact status mappings, Y/N flags and code examples. |
| `02_value_mappings.json` | Machine-readable mapping domains; use these rather than hard-coding status values independently. |
| `03_generation_spec.md` | Proposed generation strategy, data volumes, cross-table consistency, edge cases, load strategy and validation acceptance criteria. |
| `04_coding_editor_prompt.md` | Ready-to-use task prompt for an AI coding editor. |

Open this folder in the coding editor, attach or reference all six companion files, and use the prompt. The generator should produce code, data and a validation report; it must not change the DDL to make the data fit. No live database connection or credentials are required to generate the files.

## Evidence and precedence

- **DDL:** physical schema and declared database constraints. Includes a prior transcription of a clipped foreign-key target in `AGENT_CONTRACTS`, completed as `PRODUCER_KEY.PRODUCER_USERID_C`.
- **DOC:** supplied RegEd XML specification and appendix screenshots. Describes the business meaning, XML element requirements and status domains; it is not itself a SQL schema.
- **INFERRED:** plausible XML-to-SQL crosswalk or logical relationship based on names and context, not an explicitly documented database rule. Validate against actual source data before production use.
- **SYNTHETIC:** proposed fixture values, frequencies, constraints stronger than DDL and test scenarios chosen for a useful mock dataset. They are not factual RegEd or insurance rules.

If the documents disagree, use the DDL for storage, preserve the XML description as evidence, and expose unresolved semantics as configuration or an assumption in the generated manifest. Do not alter the schema, invent official codes or silently resolve uncertainty. The exact status IDs and documented code examples are the only authoritative literal examples supplied. No full LOA/LTP catalog, actual source rows, firm-specific contract XML section, appointment table, producer-type dictionary, or confirmed production data distributions were supplied.

## Source inventory

Original DDL images (prior turn):

| Image | Table |
|---|---|
| `1000015101.jpg` | AGENCY_CONTRACTS |
| `1000015103.jpg` | AGENT_CONTRACTS |
| `1000015105.jpg` | PRODUCER_IND |
| `1000015107.jpg` | PRODUCER_KEY |
| `1000015109.jpg` | PRODUCER_LICENSES |
| `1000015111.jpg` | PRODUCER_LOA |
| `1000015113.jpg` | RegEd_LOA_Codes_Licenses |

Latest documentation images:

| Image | Content |
|---|---|
| `1000015115.jpg` | Section 10: License Information, nesting, license ID, jurisdiction, license type, residency/home flags |
| `1000015117.jpg` | Section 10 continued: effective/status/renewal/CE/request/termination dates, notes |
| `1000015119.jpg` | Section 10 continued: do-not-renew, deleted license date, LOA code and removal date, data-received flag |
| `1000015121.jpg` / `1000015123.jpg` | Section 23: Contracting (Agent), including continuation and custom fields |
| `1000015125.jpg` / `1000015127.jpg` | Section 16: Contracting (Firm associated individuals), XSD name `FirmContractList`, including continuation |
| `1000015129.jpg` | Appendix C: Appointment/License Status (23 rows) |
| `1000015131.jpg` | Appendix S: Contract Status (9 rows) |

The two contract sections show individual contract fields. They do not establish the complete agency/firm contract header layout. The reference pack does not include the source images themselves. All contents are based on the supplied material; no external lookup was used and no SQL execution or real-data profiling was performed.
