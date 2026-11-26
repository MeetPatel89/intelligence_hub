# 02 — Canonical-to-literal value mappings

The supplied appendix tables are two distinct domains. The same business label can map to different stored values depending on the field. Use `02_value_mappings.json` as the machine-readable mapping source; this document is its readable companion. All appendix rows are transcribed; no codes are filled in for missing sequence numbers.

## Appointment / License Status (Appendix C)

Source: `1000015129.jpg`. SQL binding: `dbo.PRODUCER_LICENSES.LIC_STATUS_C` (INT). XML says NUMBER/10 and references this appendix. The appendix is shared between appointments and licenses; which codes apply to each entity independently is not documented. Do not infer that every code is a valid license-only state in production.

| Canonical label | Literal INT code |
|---|---:|
| Approved | 7010 |
| Terminated | 7011 |
| Pending | 7012 |
| Active | 7013 |
| Inactive | 7014 |
| Rejected | 7015 |
| Suspended | 7016 |
| Withdrawn | 7017 |
| Active Hold Commissions | 7019 |
| Pending Cannot Sell | 7020 |
| Pending Hold Commissions | 7021 |
| Pending Can Sell | 7022 |
| Sent to State for Appointment | 7024 |
| Forms Printed | 7028 |
| Pending Approval | 7029 |
| Return to Submitter | 7030 |
| Sent to Carrier | 7038 |
| Active - Renewing | 7046 |
| Inactive - Renewing | 7047 |
| Pending Termination | 7048 |
| Pending Termination - State Failure | 7049 |
| Active-Perpetual | 7111 |
| Sent to State | 7102 |

Note: for 7022 the source appears to show “Pending Can Sell .”; the canonical label omits the trailing punctuation, which is retained in `source_description` in JSON. The code is unchanged. “Active” (7013) is not an umbrella mapping for all active-like codes. Do not equate “Pending Termination” with “Terminated” or infer sales eligibility from any single label.

## Contract Status (Appendix S)

Source: `1000015131.jpg`. The individual contract XML status explicitly references this appendix. Both SQL status columns are VARCHAR(100), not INT. The actual stored form (ID string vs description vs other convention) is not established by the screenshots. Use decimal ID strings as a **fixture-only default** for `AGENT_CONTRACTS.INDIVIDUAL_CONTRACT_STATUS`; apply the same domain to `AGENCY_CONTRACTS.FIRM_CONTRACT_STATUS` as an **inferred** fixture policy. Keep encoding separately configurable for each column.

| Canonical label | Appendix ID | Default fixture SQL string literal |
|---|---:|---|
| New | 9992135 | `'9992135'` |
| Interview Complete | 9992136 | `'9992136'` |
| Pending Signature | 9992137 | `'9992137'` |
| Signed Document Downloaded | 9992139 | `'9992139'` |
| BI Review | 9992140 | `'9992140'` |
| BI Completed | 9992141 | `'9992141'` |
| Rejected | 9992142 | `'9992142'` |
| Completed | 9992143 | `'9992143'` |
| Terminated | 93874864 | `'93874864'` |

“Completed” is not renamed “Active.” The document supplies no contract active-state predicate or status transition graph. The missing ID 9992138 is not invented. BI is transcribed as shown; its expansion is not provided.

## Same label, different domain

| Business label | License literal | Contract default fixture literal |
|---|---|---|
| Terminated | `7011` | `'93874864'` |
| Rejected | `7015` | `'9992142'` |
| Active | `7013` | Not present in contract appendix |
| Completed | Not present in license appendix | `'9992143'` |

Examples for code-mode fixture queries (not universal production predicates):

```sql
-- Terminated license lines
SELECT * FROM dbo.PRODUCER_LICENSES WHERE LIC_STATUS_C = 7011;
-- Terminated individual contracts (ID-string fixture mode)
SELECT * FROM dbo.AGENT_CONTRACTS WHERE INDIVIDUAL_CONTRACT_STATUS = '93874864';
```

## Boolean flags (documented Y/N)

| SQL binding | Yes | No | Notes |
|---|---|---|---|
| `PRODUCER_LICENSES.RESI_JURIS_I` | Y | N | Resident vs non-resident license |
| `PRODUCER_LICENSES.HOME_STATE_C` | Y | N | Home state flag, not a state code |
| `PRODUCER_LICENSES.DO_NOT_RENEW_I` | Y | N | Do not renew flag |
| `AGENT_CONTRACTS.PRINCIPAL_YN` | Y | N | Principal flag (CHAR(3), may be padded) |

NULL represents unknown/absent; it does not map to N. XML `DATA_RECEIVED_I` also has Y/N values but is not a target SQL column.

## Jurisdiction-dependent codes (examples only)

| Field / domain | Documented literal | Jurisdiction | Documented meaning |
|---|---|---|---|
| `LICENSE_TYPE_C` / LTP | `LTP_AL_B` | AL | Agent |
| `PROMPT_BUS_CODE` / LOA | `LOA_AL_A` | AL | Accident & Health |

The source refers to a complete LOA/LTP list that has not been supplied. The prefixes use the two-letter jurisdiction. Do not extrapolate the suffix B or A as an authoritative code for another state. For mock data only, define additional explicit fabricated codes, for example `LTP_NC_SYN_AGENT` and `LOA_NC_SYN_LIFE`, and mark their origin as SYNTHETIC in a generated lookup manifest. Include the exact AL examples as documented literals, but any product-line or producer-type classification assigned to those examples remains synthetic. Ensure the LOA code fits the physical 30-character SQL limit. No LTP mapping table appears in the seven-table DDL; keep LTP metadata in generator-side config.

## Producer type

The domain owner confirmed that `PRODUCER_KEY.PRODUCER_IND_ID` identifies Agent (1001) and Agency (1002). Both types use system-generated digit-only user IDs stored as VARCHAR.

## Vocabularies not supplied

Product lines, writing companies, contract types, titles, communication methods and the LOA lookup’s Producer_Type values have no authoritative literal list in these screenshots. Generate fictional, consistent labels only. Do not treat sample fixture strings, delimiters or grouping rules as source-system mappings.
