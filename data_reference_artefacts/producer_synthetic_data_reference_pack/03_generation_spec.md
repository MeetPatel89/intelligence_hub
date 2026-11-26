# 03 — Synthetic data generation specification

This document proposes a coherent test dataset for the existing Azure SQL / SQL Server schema and for testing a semantic catalog / natural-language-to-SQL agent. **Except where explicitly tagged DDL or DOC, all generation rules, frequencies, date relationships, classifications and scenario choices are synthetic defaults, not verified production business rules.** The reference images supply meanings and a few literal domains, not real data distributions or full eligibility logic.

## 1. Generator contract

- Generate data for all seven tables in `00_schema.sql`; do not modify their structure, add lookup tables, remove constraints, disable foreign keys, or add synthetic role columns to the DB. Read `01_data_dictionary.md` before constructing relationships.
- A reproducible seeded generator is preferred (Python is a sensible default, but the coding editor may use the repository's existing stack). Accept `seed`, `as_of_date`, scale, scenario/profile, and contract status encodings as parameters. Use a local deterministic RNG; sort inputs/outputs predictably. No network calls, real producer identifiers, real company names, production extracts, or credentials.
- Reference `02_value_mappings.json` for the exact documented status IDs, canonical labels and examples. Generate integer license status and independently configurable contract string encodings. Do not mix code and description representations within one field in the clean baseline.
- Keep a generator-side registry of producer roles, indicator IDs, agency internal codes, contract header IDs, license IDs, LTP fixtures and LOA mappings. Include a fixture manifest with source vs synthetic provenance, join assumptions, config, row counts and scenario counts. Registry metadata is not an eighth target table.
- Produce SQL insert batches with explicit column lists and proper escaping, a documented NULL policy, and preferably CSV files for inspection (one per target table, UTF-8). Provide instructions for an empty disposable database; optional loaders may support existing isolated test databases only after checking for conflicts. No writes without explicit user execution. Avoid hidden use of `GETDATE()` or other nondeterministic functions when reproducibility matters.

## 2. Example default profile (adjustable)

| Setting | Suggested default |
|---|---|
| Seed | 42 |
| As-of date | 2026-01-01 (fixed example; configurable) |
| Individual producer keys | 1,000 |
| Agency producer keys | 100 |
| Producer indicators | 2 domain-owner-confirmed types, 1001 Agent and 1002 Agency |
| Jurisdictions | AL, CA, FL, GA, NC, NY, TX, VA (sample only) |
| License count | 0–5 per individual, usually 1–3; deliberately include some with none |
| Agency licenses | 0 by default (individual license documentation only); optional clearly synthetic scenario |
| LOAs per license | 0–3 open associations; optional removed associations |
| LTP fixture catalog | At least one documented AL example plus fabricated type codes per state |
| LOA mapping | At least one documented AL example plus 2–4 fabricated codes per state; one mapping row per state/code in baseline |
| Agency contracts | 1–3 per agency, with some agencies having none |
| Individual contracts | 0–3 per individual, with some individuals having none |
| Contract link coverage | Most link to seeded agency headers; some optional NULL agency ID standalone fixtures |
| Ordinary optional field NULL rate | About 5–15%, selectively, not independently on all fields |
| Output | Deterministic insert script(s), per-table CSVs if practical, manifest, validation report |

Scale settings are fixture targets rather than exact counts for dependent tables. The generator must report actual counts. Expose an optional small smoke-test profile that still includes representative edges; for small populations construct curated scenario rows first or state which coverage goals are intentionally omitted. Do not attempt to enforce these numbers as production facts.

### Suggested baseline status weights (synthetic, not empirical)

Use the following license-only sample subset of the shared appointment/license domain; these labels are chosen for test practicality, not confirmed as license-only allowed values. Weights add to 100. Keep a configurable allowlist. For full-domain coverage, optionally create a separate stress fixture with all 23 codes, explicitly noting that some statuses might be appointment-specific.

| License code | Label | Weight % |
|---:|---|---:|
| 7013 | Active | 48 |
| 7011 | Terminated | 12 |
| 7012 | Pending | 9 |
| 7014 | Inactive | 7 |
| 7010 | Approved | 5 |
| 7015 | Rejected | 3 |
| 7016 | Suspended | 3 |
| 7017 | Withdrawn | 2 |
| 7046 | Active - Renewing | 5 |
| 7047 | Inactive - Renewing | 2 |
| 7048 | Pending Termination | 2 |
| 7111 | Active-Perpetual | 2 |

| Contract ID | Label | Weight % |
|---:|---|---:|
| 9992135 | New | 8 |
| 9992136 | Interview Complete | 5 |
| 9992137 | Pending Signature | 8 |
| 9992139 | Signed Document Downloaded | 4 |
| 9992140 | BI Review | 4 |
| 9992141 | BI Completed | 4 |
| 9992142 | Rejected | 5 |
| 9992143 | Completed | 52 |
| 93874864 | Terminated | 10 |

Weights apply among non-null statuses. Add a small configurable null-status subset if desired. Guarantee at least one row for each targeted status when the scale permits, rather than depending solely on randomness. “Completed” is its own label, not an asserted active contract predicate. Do not use contract or license numeric order to infer lifecycle order.

## 3. Parent-first construction and load order

Recommended logical load order (includes inferred relationships in addition to the three enforced FKs):

1. `PRODUCER_IND`: seed the two domain-owner-confirmed types, 1001 Agent and 1002 Agency.
2. `PRODUCER_KEY`: generate unique digit-only user IDs for both roles and assign the corresponding producer indicator. Use that indicator to identify a producer’s role.
3. `RegEd_LOA_Codes_Licenses`: seed the LOA lookup and preserve code/jurisdiction pairs in the registry before generating license LOAs.
4. `PRODUCER_LICENSES`: create license rows for individual keys, assigning globally unique positive numeric license-line IDs within the documented 10-digit source size (e.g. start at 8000000001). Keep state, license type and status consistent with lookup and scenario selections. Record parent ID and jurisdiction for later LOA construction.
5. `PRODUCER_LOA`: create child associations by looking up a license ID and choosing an LOA from the same jurisdiction, subject to the unique tuple. Default all `AGENT_AGENCY_APPOINTMENT_ID_C` to NULL; no appointment parent exists in the supplied schema.
6. `AGENCY_CONTRACTS`: create distinct fictional agency header IDs, e.g. `SYN-FIRM-000001-001`, and associate each with an agency producer user ID. Record header metadata, agency internal code (generator registry only), status and dates.
7. `AGENT_CONTRACTS`: create distinct fictional individual contract IDs, e.g. `SYN-CTR-000001-001`, and associate each with an individual producer user ID; optionally link to an existing agency header through `AGENCY_CONTRACT_ID`. Ensure `AGENCY_INTERNAL_CODE_C` is consistent with the linked header's agency registry entry, not a new DB column.

The DDL may be executed independently of this insert order; it is already arranged for declared FK dependencies. For an empty fixture database, use `SET IDENTITY_INSERT dbo.PRODUCER_IND ON/OFF` to insert the fixed IDs 1001 and 1002 regardless of the current identity sequence. Other identity columns should be omitted from INSERT lists by default; none of them are needed as child foreign keys in the supplied schema. If CSV files omit identity columns, document that they are load input, not complete snapshots. Do not use destructive DROP/TRUNCATE/DELETE by default. Use a transaction with failure rollback for a manageable fixture load, or a documented safe batch strategy for larger datasets.

## 4. Field-level generation policies

### License records

- `AGENT_AGENCY_LIC_ID_C`: keep globally unique in clean fixtures even though DDL enforces only the composite PK. Never reuse a line ID for different producers in the baseline, because LOA has no producer ID to resolve ambiguity. Do not substitute the SQL identity or `LICENSE_NO_C` for this ID.
- `LIC_JURIS_ID_C`: uppercase two-letter state code from configured jurisdictions. Use non-null jurisdiction for ordinary license rows; optional unknown jurisdiction is a boundary scenario that should have no linked LOA unless explicitly handled.
- `LICENSE_TYPE_C`: choose from a per-state LTP registry. Include `LTP_AL_B` with label Agent as documented; other codes e.g. `LTP_TX_SYN_AGENT` and `LTP_TX_SYN_ALT` are invented test literals. Preserve origin and jurisdiction in registry. The source does not establish which LTP codes support particular LOAs.
- `LICENSE_NO_C`: synthetic string, e.g. `SYN-NC-00000001`; include a few purely numeric-looking strings with leading zeros. For query-grain testing, optionally share one license number across different line IDs for the same producer/state, representing separate license lines. Label this an edge fixture, not a verified production pattern. Never count by license number without an explicit business grain decision.
- `RESI_JURIS_I`: select a designated synthetic resident jurisdiction per individual; set Y when it matches, N otherwise. Allow zero resident license rows (producer may have no license in its designated resident state), and multiple license lines in a single resident state. Do not require one Y row per producer. `HOME_STATE_C` is independent in source; align with resident jurisdiction in baseline for simplicity, with separate nullable or differing-flag edge scenarios only if labeled synthetic. `DO_NOT_RENEW_I`: usually N; a small explicit Y cohort with no future automatic renewal assumption. All flags must be Y/N or SQL NULL if permitted.
- `LIC_STATUS_C`: numeric exact appendix code or NULL. Keep the fixture allowlist separate from the full documented domain. A terminated status is not the same as deletion or a do-not-renew flag.

### License dates and status scenarios

Use `as_of_date` for coherent relative dates (date-only, ISO 8601). The following are **generation policies**, not documented universal constraints. Where unknown, prefer NULL over arbitrary placeholder dates.

| Scenario | Suggested coherent values |
|---|---|
| Active (7013) | Effective date on/before as-of; termination NULL; renewal usually on/after as-of; deletion NULL. |
| Active - Renewing (7046) | Active pattern with renewal close to as-of, e.g. next 0–30 days. |
| Active-Perpetual (7111) | Effective date in past; ordinary renewal may be NULL; populate CE renewal for applicable CE-tracked fixtures; do not designate any specific state as perpetual based on the source. |
| Terminated (7011) | Effective date on/before termination; termination on/before as-of; deletion date usually NULL; include a small separate deleted subset. |
| Pending (7012) / Approved (7010) | Request date present; effective date NULL or scheduled when appropriate; termination NULL. |
| Rejected (7015) / Withdrawn (7017) | Request present; may have no effective or renewal date. No assumption that termination date is required. |
| Inactive (7014), Inactive - Renewing (7047), Suspended (7016) | Past effective date in baseline, optional renewal history; no blanket termination rule. |
| Pending Termination (7048) | Past effective date; termination NULL or scheduled after as-of; not treated as already terminated. |
| Deleted license line (`END_Z` not NULL) | Date license line was removed from profile. In baseline deleted cohort, make deletion on/before as-of and at/after effective date if present. Do not force `END_Z = LIC_TERM_DATE_D`. |
| CE-tracked license | Optional `ORG_LIC_EFF_DATE_D` on/before current effective date; `CE_RENEWAL_DATE_D` separate from license renewal. Populate for an explicit synthetic CE-tracking subset; leave NULL otherwise. |
| Missing optional fields | License type/number/notes/renewal/status etc. may be NULL. Required PK components always populated. |

When both request and current effective dates are available, ordinary fixtures may choose request <= effective. Actual backdated or correction cases may violate this assumption; exclude such a rule from asserted production semantics. Date relations are scenario-level, not new DB constraints. For boundary tests include renewal on as-of date, exactly 30 days after, just outside the window, and a leap-day date where available. Do not use a fixed date representing NULL such as 1900-01-01 unless building an explicitly labeled dirty-data fixture.

### LOA mappings and associations

- Source-supported literal example: `LOA_AL_A`, jurisdiction AL, description Accident & Health. A possible fixture row is State=`AL`, ProductLine=`SYN_HEALTH`, RegEd_LOA_Codes=`LOA_AL_A`, RegEd_Line_Of_Authority=`Accident & Health`, Producer_Type=`SYN_INDIVIDUAL`; only the code, state and authority description are documented. Other fields are fixture labels.
- Fabricated additional examples: `LOA_NC_SYN_LIFE`, `LOA_NC_SYN_HEALTH`, `LOA_NC_SYN_PC`, etc. Define an explicit fixture-only mapping from state, code, description, product line and producer type; do not present it as a regulatory code list. Ensure all code values are <=30 characters, despite the lookup's 50-character capacity.
- Choose codes based on the parent license's jurisdiction. For ordinary active license fixtures, use 0–3 LOAs; include at least one license with no LOAs, and one with multiple. Make ended associations a separate cohort with `END_DATE` set to a removal date on/before as-of and at/after the license effective date when populated. Keep `END_DATE` NULL for associations not recorded as removed. A terminated license may retain an LOA with no recorded removal (include at least one such fixture); avoid claiming that it is sell-authorized.
- Respect the four-column SQL unique constraint using a null-aware tuple set. Permit one ended and one open row for the same license/code with different end dates to test removal/reinstatement-style history. There is no LOA effective-date column; do not invent one or infer a full history interval.
- Baseline mapping has exactly one row per `(State, RegEd_LOA_Codes)` for predictable joins. Optional fan-out fixture may add a second mapping row for a different product-line or producer-type value for the same state/code (not an identical row). Require queries to handle such multiplicity intentionally; baseline join uniqueness is not a DDL guarantee.
- No appointment-linked rows by default. A future appointment dataset can extend the profile when the actual parent table and ID rules are available.

### Agency and individual contract records

- `AGENCY_CONTRACTS`: agency-role producer ID and globally unique synthetic agency contract ID. Distinguish `CONTRACT_TYPE` (100 chars, possible XML TYPE analogue) from `CONTRACT_TYPE_CUST2` (50 chars, possible XML CONTRACT_CUST_2 analogue). These mappings and firm status binding are inferred.
- `AGENT_CONTRACTS`: individual-role producer ID, globally unique synthetic individual contract ID, optional agency header link. Allow many individual contracts to reference one header, and many contracts per individual. For linked records populate `AGENCY_INTERNAL_CODE_C` from agency registry (<=30 chars); do not assume it equals the agency producer user ID. For standalone cases leave agency contract ID and internal code NULL. Avoid unmatched non-null links in baseline.
- Store contract status in the selected encoding from the supplied domain; default literal ID text. Use the corresponding canonical label only for description mode. Do not store license status code in a contract field. Null status may be tested separately.
- Suggested fixture lifecycle: Completed records usually have past start date and no termination date; Terminated records have both dates with start <= termination <= as-of; New/Interview/Pending Signature/BI workflow and Rejected may have no start date. These are mock patterns, not a verified contract transition graph. Do not equate Completed with authorization to sell. Firm and individual status may differ; no enforced cross-status dependency is documented.
- For ordinary linked contracts choose writing company from the same fictional carrier vocabulary as header; use compatible product/LOB subsets where possible. Prefer linked individual dates not earlier than the header start when both represent completed/terminated fixtures; terminate an individual contract before or on a header's termination date when both are terminated. Permit mixed workflow states; do not assume firm termination automatically cascades to individuals. Cross-record lifecycle policies are configurable.
- `PRINCIPAL_YN`: Y/N/NULL, usually N; include examples with Y. SQL CHAR(3) pads values; input one character only. No source rule about number of principals per agency is supplied.
- `TITLE_C`, `TYPE`, custom contract type, product lines, LOB, communication method and writing company: use explicit fictional dictionaries e.g. `SYN_AGENT`, `SYN_FIRM`, `SYN_STANDARD`, `SYN_LIFE`, `SYN_HEALTH`, `SYN_CARRIER_01`, `Email`, `Mail`. These are illustrative values, not official literals. Keep field-specific length bounds and metadata. Avoid conflating `TYPE` with custom contract type.
- Products and LOB may hold multiple labels (DOC describes products/category and line(s) of business but does not specify delimiter). Baseline use single value; optional multi-value fixture joins selected labels with `;` using a declared fixture-only delimiter. Do not claim actual source delimiter. Store mapping rows for product lines where needed, but do not assert contract Products equals RegEd mapping ProductLine in the absence of confirmed crosswalk.
- `CONTRACT_COMMENTS` (agent only) and `LIC_NOTES`: fictional short comments, NULLs, and one escaped apostrophe test. Keep comments <=4000 and license notes <=400. SQL has no agency comments column. The masked agent writing-company column should still receive actual fictional text on insert; do not generate masked display strings as stored values. Verification under a restricted account may return a mask instead of original text.
- `LAST_MODIFIED_DATE`/`LAST_MODIFIED_BY`: independent source metadata. In normal fixtures last modified date should be <= as-of and not precede a known relevant source event unless it reflects an earlier modification; audit insert/modify timestamps are separate and should be coherent. Avoid stamping every record identically unless intentionally testing ties.

## 5. Curated scenarios for agent/query evaluation

Generate and record stable row identifiers or business keys for each scenario in a manifest. For full-sized fixtures, construct scenario witnesses first, then generate random bulk rows around them. Some tests overlap; counts need not be exclusive.

| ID | Fixture condition | What it tests |
|---|---|---|
| S01 | License 7013 with one or more LOAs and no deletion | Exact active-status filters |
| S02 | License 7011 and individual contract '93874864' in default mode | Field-scoped canonical-to-literal mapping for Terminated |
| S03 | License 7015 and contract '9992142' | Rejected in different domains |
| S04 | Active - Renewing, Active-Perpetual and Pending Termination rows | Do not flatten status synonyms or imply broad active logic |
| S05 | At least one producer with >1 license; at least one license with >1 LOA | Distinct producers vs license-line grain vs LOA-row grain |
| S06 | Two license lines with same state/license number (optional boundary) | Avoid counting distinct LICENSE_NO_C as physical lines |
| S07 | License with zero LOAs and producer with zero licenses | LEFT JOIN vs INNER JOIN and absence questions |
| S08 | LOA with removal date; another open association for same license/code | Null-aware unique constraint and historical associations |
| S09 | Terminated license with END_Z NULL; deleted license with END_Z populated; DO_NOT_RENEW_I=Y on otherwise active license | Separate status, deletion and renewal flag |
| S10 | Resident and nonresident lines; HOME_STATE_C NULL or distinct flag in boundary profile | Y/N mapping and NULL handling |
| S11 | Renewal dates today (as-of), 30 days after, 31 days after; NULL and CE renewal | Date-window inclusivity and date-role semantics |
| S12 | One agency header referenced by multiple individuals; individual with multiple contracts | Contract joins and double-count avoidance |
| S13 | Agency header with no linked agents; standalone agent contract with NULL agency ID | Optional linkage and outer joins |
| S14 | Completed, pending-signature and terminated contract rows | Distinguish contract lifecycle from license lifecycle |
| S15 | NULL optional statuses/flags, leading-zero license number, apostrophe in note/comments | SQL literal escaping, type safety and null semantics |
| S16 | State-specific LOA/LTP codes, including both documented AL examples | Correct jurisdiction-scoped mapping and code provenance |
| S17 | Two mapping rows per state/code (optional fan-out profile) | Mapping multiplicity and safe aggregation |
| S18 | Contract status encoding changed to descriptions (separate alternate profile) | Mapping configuration rather than guessed casts |

For semantic-layer testing, produce a small set of natural-language questions plus expected row counts/results from generator-side objects, e.g. terminated license lines, distinct producers with terminated licenses, number of licenses with a given LOA, and individual contracts under an agency. Use explicit as-of dates and precise definitions (license-line count vs producer count). Do not make up a broad “eligible to sell” or “active contract” metric. In SQL, count composite license keys by selecting/grouping the distinct `(PRODUCER_USERID_C, AGENT_AGENCY_LIC_ID_C)` first, not by concatenating ambiguous strings; count distinct producer IDs for producer counts. Validate expected results against SQL when a database is available.

## 6. Acceptance criteria and validation

### Hard database requirements (DDL)

- All required columns populated; no unknown columns; no value exceeds physical type/length or range. No identity insert except deliberate controlled case. Respect SQL string vs integer types and Unicode/encoding constraints of VARCHAR; use ASCII fixture labels by default.
- Producer indicator PK, producer key PK, mapping ID PK, composite license PK and four-column LOA unique constraint hold, including NULL tuple semantics.
- All three declared foreign keys resolve to `PRODUCER_KEY`. No added constraints or disabled constraints. SQL data masking preserved. Escape strings and use SQL NULL (not 'NULL') and unambiguous ISO dates.

### Additional clean-fixture requirements (not DDL)

- Every producer indicator reference exists. All license-line IDs globally unique. All populated license LOAs point to one existing license; appointment IDs NULL. LOA code matches at least one mapping row for that license state; in baseline exactly one mapping row per state/code. LTP code matches fixture registry for state.
- Every non-null status maps to the correct domain and selected encoding. All Y/N columns contain Y, N or permitted NULL. All contract/header IDs required by the fixture are unique; non-null agent agency references resolve to one header. Registry roles, agency internal code consistency, and configured lifecycle constraints hold.
- All date rules applied according to chosen scenario policy, not globally inferred. Validate fixed as-of and scenario witnesses; ensure sample coverage meets profile or explicitly report omitted coverage.
- Include report of row counts, null rates, domain frequencies, scenario witnesses, duplicate/orphan counts, and validation errors; fail generation or load on unexpected violations. Optional dirty-data tests must be separately emitted and labeled, never silently mixed into clean fixtures or used to violate hard database constraints.

Example read-only SQL post-load checks (all should return zero rows on the default clean fixture; these queries assume an isolated fixture database, not arbitrary production data):

```sql
-- Inferred indicator reference
SELECT k.PRODUCER_USERID_C
FROM dbo.PRODUCER_KEY AS k
LEFT JOIN dbo.PRODUCER_IND AS i ON i.PRODUCER_IND_ID = k.PRODUCER_IND_ID
WHERE i.PRODUCER_IND_ID IS NULL;

-- Fixture-global uniqueness of license-line ID
SELECT AGENT_AGENCY_LIC_ID_C, COUNT(*) AS row_count
FROM dbo.PRODUCER_LICENSES
GROUP BY AGENT_AGENCY_LIC_ID_C
HAVING COUNT(*) > 1;

-- License LOA parent validity, no appointments in default profile
SELECT a.PRODUCER_LOA_ID
FROM dbo.PRODUCER_LOA AS a
LEFT JOIN dbo.PRODUCER_LICENSES AS l
  ON l.AGENT_AGENCY_LIC_ID_C = a.AGENT_AGENCY_LIC_ID_C
WHERE a.AGENT_AGENCY_APPOINTMENT_ID_C IS NOT NULL
   OR l.AGENT_AGENCY_LIC_ID_C IS NULL;

-- Same-jurisdiction code mapping (any matching mapping row)
SELECT a.PRODUCER_LOA_ID
FROM dbo.PRODUCER_LOA AS a
JOIN dbo.PRODUCER_LICENSES AS l
  ON l.AGENT_AGENCY_LIC_ID_C = a.AGENT_AGENCY_LIC_ID_C
WHERE NOT EXISTS (
    SELECT 1 FROM dbo.RegEd_LOA_Codes_Licenses AS m
    WHERE m.State = l.LIC_JURIS_ID_C
      AND m.RegEd_LOA_Codes = a.PROMPT_BUS_CODE
);

-- Duplicate LOA tuples, including NULL combinations
SELECT AGENT_AGENCY_LIC_ID_C, AGENT_AGENCY_APPOINTMENT_ID_C,
       PROMPT_BUS_CODE, END_DATE, COUNT(*) AS row_count
FROM dbo.PRODUCER_LOA
GROUP BY AGENT_AGENCY_LIC_ID_C, AGENT_AGENCY_APPOINTMENT_ID_C,
         PROMPT_BUS_CODE, END_DATE
HAVING COUNT(*) > 1;

-- Duplicate headers (fixture policy)
SELECT AGENCY_CONTRACT_ID, COUNT(*) AS row_count
FROM dbo.AGENCY_CONTRACTS
GROUP BY AGENCY_CONTRACT_ID
HAVING COUNT(*) > 1;

-- Agent contract links (standalone NULLs allowed)
SELECT a.INDIVIDUAL_CONTRACT_ID
FROM dbo.AGENT_CONTRACTS AS a
WHERE a.AGENCY_CONTRACT_ID IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM dbo.AGENCY_CONTRACTS AS f
      WHERE f.AGENCY_CONTRACT_ID = a.AGENCY_CONTRACT_ID
  );
```

Build status-domain checks from the JSON at generation time; check both contract columns using their own encoding. SQL-side results must be interpreted using the active profile. For example, duplicate state/code mapping pairs are expected only in the fan-out profile, and absence of appointments is a coverage limitation, not a real-world assertion. Provide actual test output if executed; otherwise label SQL checks unexecuted. Do not fabricate results.
