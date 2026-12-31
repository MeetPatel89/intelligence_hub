# Semantic Catalog — UI, Authoring Flows, and Memory Design

**Companion to:** [agentic_app_design_handoff.md](agentic_app_design_handoff.md). Read that first; this document assumes its three layers, seven core concepts plus measures, grain/identity rules, relationship uses (qualification, anti-qualification, enrichment, expansion), and the licensing examples.

**Covers:** How developers and business owners maintain the logical layer together: screens and flows, model-as-code (YAML/JSON), queries as authoring input, the modeling assistant, and how mistakes are corrected and remembered.

**Status:** This document describes the target authoring experience. Section 6.1.1 records the implemented model-provider contract. The developer guide describes current package boundaries and workflows, and the root README maps the prototype to the design. Names of proposed screens, objects, and tools are working names. [Developer guide](workspace.md) · [Implementation map](../README.md#conformance-to-the-design-doc)

**Object format update (catalog/v2):** objects now follow Apache Ossie where Ossie defines the concept. Sections 4 and 5 describe the current format. Elsewhere, read *relationship uses* (Qualify, Exclude, Enrich, Expand) as behaviour that follows from relationship cardinality and the typed query (`related` keeps or drops rows with a match, `include` adds columns). Read *reference query* as **verified query** (a promoted query is a database view with a dataset over it; the base query kind was removed in format 4), *vocabulary* or *value set* as **value mapping**, and *rule* as **metric**, **relationship** or a field's value mapping. [Object model](../packages/ihub-semantic/README.md#object-model)

## 0. The one idea everything else hangs on

There are four ways to change the logical layer, and they all produce the same thing: **proposals inside a draft change set**.

| Channel | Who typically uses it | What it produces |
|---|---|---|
| Visual modeler (dataset editor, model diagram) | Business owners and developers | Proposals from form/grid/diagram edits |
| YAML / JSON (Code tab, file upload, later Git sync) | Developers | Proposals from a diff of files vs. the base revision |
| Reference query extraction | Developers, analysts | Proposals derived from SQL, each linked to the SQL span it came from |
| Modeling assistant | Both | Proposals from conversation, each citing its evidence |

A change set is the only thing that gets validated, reviewed, and published. Runtime context, retrieval indexes, and YAML exports are derived from the published model.

```mermaid
flowchart LR
    visualUI[Visual modeler] --> proposals
    yamlUpload[YAML or JSON] --> proposals
    refQuery[Reference query extraction] --> proposals
    assistant[Modeling assistant] --> proposals
    proposals[Proposal cards] --> changeSet[Draft change set]
    changeSet --> validate["Validate: schema, references, profiling, tests"]
    validate --> review["Review: business diff plus YAML diff"]
    review --> publish[Publish versioned model]
    publish --> derived["Derived: retrieval index, runtime context, YAML export"]
```

Why this matters for the "sophisticated but hassle-free" balance:

- A business owner never needs to know whether a change came from YAML or from the assistant; they review it in the same business-language diff.
- A developer can work entirely in files and SQL, and their changes still get the same validation and business review as UI edits.
- The assistant and SQL extraction cannot bypass review, so they can be aggressive about suggesting things without being dangerous.
- There is one validation implementation, one diff renderer, one audit trail, and one publish path to maintain — appropriate for a small platform team.

A **proposal** is a typed, atomic change to one model element (for example, "add match pair `LIC_JURIS_ID_C = State` to relationship `covers_product_line`" or "set relationship use to Qualify"), plus its provenance (channel, author, evidence links) and its review state (pending, accepted, edited, rejected with reason).

## 1. Design principles for serving two audiences

1. **One app, same screens, progressive disclosure.** Business owners and developers look at the same dataset page. Technical depth is one click away (an "Implementation" expander on a field, the Code tab, the Technical catalog), never forced. Separate apps for the two audiences would fork the mental model and double the maintenance.
2. **Business language first.** Labels, descriptions, value names, and plain-language rule summaries are what the screen leads with. Generated IDs, revisions, implementation kinds, and expression internals are hidden by default and inspectable on demand. Every editable input must pass the handoff's test: *what behavior or decision changes when this value changes?* If nothing, it is derived or removed.
3. **Ask in the vocabulary of consequences, not of mechanisms.** Instead of "Join type: LEFT / INNER", ask "Should licenses with no LOA still appear?" The mechanism is shown next to the answer for developers (`LEFT JOIN` / `EXISTS`).
4. **Smart defaults, explicit contracts.** Discovery, profiling, and SQL extraction pre-fill as much as possible. Anything that affects correctness — grain, identity, relationship use, expected cardinality, business definitions — requires an explicit human confirmation by the role that owns it, and is visibly marked until confirmed.
5. **Machines propose, people accept.** Assistant output, SQL extraction, profiling suggestions, and file uploads are proposals. Only a person with the right role accepts or certifies. There is one stated exception, **quick publish**: a team that starts from a data dictionary, or from tables it ticks in the Technical catalog, may publish the import at once, and have a model write the text the file leaves out, without a person accepting each proposal (Section 2.4). The exception does not make such a definition accepted. It is published as **Unreviewed**, says so wherever it appears and in every answer that uses it, and a person still reviews and certifies it. A developer or reviewer chooses it for each import, and a deployment can turn it off.
6. **Native code for sophisticated logic.** Complex rules are reviewed SQL (or the source's native language), attached to a field, relationship, or dataset. The UI describes the rule in plain language and links to the SQL; it never asks anyone to learn an expression language.
7. **Everything is traceable.** Each element shows who changed it, when, why (decision log), which channel it came from, which reference queries or profiling results support it, and its certification state.
8. **Errors point to one place.** A validation failure, failed check, or reported wrong answer always lands on a specific element (field, mapping, relationship, query span, test) with a suggested fix.

## 2. Personas, roles, and certification

### 2.1 Roles

Roles are assigned per domain (and optionally per dataset). One person can hold several roles.

| Role | Typical person | Can edit | Can certify |
|---|---|---|---|
| **Business owner** | Product/business SME for a domain | Labels, descriptions, aliases, value names and mappings to canonical values, example questions, default columns, domain settings | **Meaning:** business definitions, populations ("what counts as an active license"), canonical values, expected answers of verified examples |
| **Developer** | Data/app engineer for the source | Sources, SQL implementations, match conditions, calculated fields, technical predicates, YAML | **Implementation:** that the SQL/binding implements the stated meaning; source mappings |
| **Reviewer / steward** | Senior owner or platform team member | Anything in a change set under review | **Contract:** grain, identity, relationship use and cardinality (jointly with the other two), and the publish decision |
| **Viewer / consumer** | Everyone else with access | Nothing; can report issues and ask questions | Nothing |

Editing rights are deliberately broader than certification rights. A developer may draft a business description; it shows as *uncertified meaning* until a business owner certifies it. A business owner may paste a SQL snippet the assistant suggested; it shows as *uncertified implementation* until a developer certifies it.

### 2.2 Certification is per aspect, not per object

A single field or relationship has up to three independently certified aspects:

| Aspect | Example for relationship "License covers product line" | Certified by |
|---|---|---|
| Meaning | "A license qualifies when an LOA on that same license maps to the requested product line for its state and producer type." | Business owner |
| Contract | Use = Qualify; base rows preserved once; no fan-out | Reviewer (with owner and developer) |
| Implementation | The reviewed SQL / match conditions | Developer |

Badge states shown everywhere the element appears (dataset page, diagram, search, assistant context):

- **Draft** — exists only in a change set.
- **Unreviewed** — published without a person accepting it: a data dictionary import published at once, a definition named from the source alone, or text a model wrote (Section 2.4). Runtime uses it, and every answer that does says so and names it. It is the step below Uncertified, and marking it reviewed, certifying an aspect or accepting an edit of it takes it there.
- **Uncertified** — published but one or more aspects are not certified. Runtime may use it but answers carry an "uncertified definition" note (policy configurable per domain).
- **Certified** — all applicable aspects certified.
- **Stale** — a dependency changed after certification (for example, the source column type changed, or a mapping it relies on was edited). Shown until re-certified.
- **Failing** — a check or verified example depending on it currently fails.

Certification is recorded against the element's revision. Editing the meaning invalidates the meaning certification only; editing the SQL invalidates the implementation certification only. This avoids forcing business owners to re-approve a pure performance rewrite.

### 2.3 "Needs input from" routing

When someone — a developer, a reviewer, or the assistant — cannot settle a question that belongs to another role, they create a **question** instead of guessing:

```yaml
question:
  about: field:licenses.status            # stable element reference
  asked_by: assistant (on behalf of j.doe)
  ask_role: business_owner                 # resolved to the domain's owner(s)
  text: "Which license status codes count as Active?"
  options: [ "A", "A, P (pending renewal)", "Other..." ]   # optional, from profiling
  evidence: [ profile:licenses.status.distinct_values ]
  blocking: true                           # blocks certification of dependent elements
```

Questions appear in the assignee's Home inbox and inline on the element. Answering a question can directly create proposals ("Map canonical Active → A, P"). Blocking questions keep the dependent element in Draft or Uncertified; non-blocking ones are informational. This is the main mechanism that lets developers and business owners collaborate asynchronously without meetings.

### 2.4 Starting from a data dictionary: quick publish and the unreviewed state

Most teams that could use the catalog have no modeller and no time for an interview, and they do have a data dictionary: a spreadsheet that says what tables and columns mean. Asking them to model first means most never start. So the app accepts the file as it is and makes a usable catalog from it in one step, and is plain about what that catalog is worth until someone has looked at it.

**The flow.** One page, three steps: choose a file, read the check, done. The check writes nothing. It says what was read and what could not be, what of it the source has, and what an import would create, in numbers. The person makes two choices there, each shown with what it brings and what that means for answers:

- *How much comes in*: only what the dictionary describes (preselected), or everything the source connection can see. The second names every undescribed table and column from its technical name, and makes all of it askable by everyone who can use the app, whatever their own access to the database.
- *Fill gaps with AI*: have a model write the labels and descriptions the file leaves out, with the model calls, tokens and cost it would take, and that it is sent names, types and the file's text and never rows of data.

**Publish now** is the exception to principle 5 and is a choice of a developer or reviewer for each import. **Review first** is the ordinary path: proposals in a change set. Either way an import is one change set, so its diff, the history and revert work as for any change, and importing again never overwrites what a person reviewed. Tables ticked in the Technical catalog and published together are the same import without a file, with the same two choices and the same mark; "Create draft dataset" on one table stays the ordinary path.

**The warning.** An unreviewed definition can be wrong, and a wrong definition gives a confident wrong answer. The warning therefore sits where the risk is taken, at three levels, in one wording, always as an icon with text and never by colour alone:

| Level | Where | What it says | What it offers |
|---|---|---|---|
| Definition | A badge wherever the definition's certification badge shows: on its page, in lists and in the side panel | Unreviewed, and where it came from: the dictionary, the source's names, or a model | Mark reviewed |
| Page | A tile on Home, and a banner on a domain, the dataset list and a dataset | How many definitions here nobody has reviewed, by origin, and how many are reviewed so far | A filter that lists only the unreviewed ones; mark a dataset or selected fields reviewed |
| Answer | A notice above the result, before the rows | That the answer uses definitions nobody has reviewed and can be wrong, naming each | A link from each name to the definition |

The notice is above the result because a reader who sees the rows first has already believed them. It names the definitions, since "some of this may be wrong" cannot be acted on and "License state was named from the source" can. The banner counts progress, so reviewing is a job that visibly ends, and the mark is cleared in the place where the person is already reading the definition. Nothing blocks: an unreviewed catalog answers questions, which is the point of starting this way.

**What it is not.** Marking reviewed is not certifying. It records that a person read the definition and accepts it as published, which makes it Uncertified. Certification per aspect (Section 2.2) is the step after and is unchanged. A model's text is marked as a model's until a person reviews it, even where the definition itself came from the file.

## 3. Information architecture

### 3.1 Global layout

```text
+--------------------------------------------------------------------------------+
| Catalog  [Domain: Producer Licensing v]  [Search...]   Change set: CS-142 (3) v |
+--------------+----------------------------------------------+-----------------+
| NAVIGATOR    | MAIN AREA                                    | RIGHT PANEL     |
|              |                                              | [Assistant]     |
| Home         |  (screen content: model view, dataset        | [Inspector]     |
| Domains      |   editor, query workbench, review ...)       |                 |
|  Licensing   |                                              | Context-aware:  |
|   Licenses   |                                              | follows current |
|   License PL |                                              | selection       |
|   Producers  |                                              |                 |
|  Contracting |                                              |                 |
| Queries      |                                              |                 |
| Verify       |                                              |                 |
| Issues  (2)  |                                              |                 |
| Technical    |                                              |                 |
+--------------+----------------------------------------------+-----------------+
```

- The **change set selector** in the header is always visible. Every edit anywhere goes into the active change set; if none is active, the first edit creates one ("Untitled change — Licenses"). The count shows pending proposals.
- The **right panel** toggles between the Assistant (chat + proposal cards) and the Inspector (properties, provenance, decision log, certification, dependents of the current selection).

### 3.2 Screens

| Screen | Purpose | Primary audience |
|---|---|---|
| **Home / My work** | Open change sets, questions assigned to me, reviews requested, failing checks, issues reported on my domains | Everyone |
| **Domain page** | Purpose, owners, datasets, shared terms, example questions, identifier defaults (e.g., bare identifier → holder profile key) | Business owners |
| **Model view** | Diagram of datasets and relationships in a domain; create/edit relationships visually | Both |
| **Dataset editor** | Tabs: Overview, Fields, Relationships, Values, Checks, Code | Both |
| **Query workbench** | Paste/run reference SQL, extract proposals, reconcile variants, promote to query-backed dataset | Developers |
| **Verify playground** | Ask questions against the draft or published model; see plan, SQL, result, evidence; save as verified example | Both |
| **Change set review** | Business diff, YAML diff, validation results, impacted verified examples, approvals | Reviewers, both |
| **Issues / corrections** | Reported wrong answers and their triage (Section 7) | Reviewers, owners |
| **Technical catalog** | Discovered sources, schemas, profiling, drift; "Create draft dataset" for the table that is open, and "Create N datasets" for the tables ticked | Developers |
| **Data dictionary** | Start a catalog from a file that describes tables and columns: see what importing it would do, publish at once or leave for review, follow a model filling its gaps (Section 2.4) | Developers, reviewers; any editor imports for review |

### 3.3 Model view

Modeled on the Power BI / Tabular model view, with two important differences: edges carry **use** and **row-preservation** semantics, not just cardinality; and composite relationships (A/B/C) are first-class.

```text
+----------------------------------------------------------------------------+
| Model view - Producer Licensing          [+ Dataset] [Auto-layout] [Filter]|
|                                                                            |
|  +-------------------+        Qualify, 1:N         +----------------------+|
|  | Licenses       ✓  |-----------------------------| License product lines||
|  | one license record|  "covers product line"      | one license x line  ✓||
|  |-------------------|                             |----------------------||
|  | license_id    (ID)|                             | license_id           ||
|  | holder_key        |       Enrich, N:1           | product_line         ||
|  | state             |---------------+             +----------------------+|
|  | status   [values] |               |                                     |
|  | holder_type  (calc)               v                                     |
|  +-------------------+     +-------------------+                           |
|                            | Producers      !  |  ! = uncertified contract |
|                            | one producer      |                           |
|                            +-------------------+                           |
+----------------------------------------------------------------------------+
```

- Each dataset card shows its **row meaning** under the name — the single most important correctness fact — and badges for identity fields, calculated fields, and fields with value mappings.
- Edge labels show relationship name, use (Qualify / Exclude / Enrich / Expand), and expected cardinality. Clicking an edge opens the relationship panel.
- **As built, the view stays readable at a hundred datasets or more.** It shows the overview first, lets you narrow it, and gives detail on demand. Cards show their keys (ID, unique-key and related fields) by default, with **Compact** and **All** as alternatives and per-card expansion. Edges are thin right-angled lines whose labels appear on hover or selection. A selection dims what it does not touch. **Focus on selection** (the planned **[Filter]**) shows one dataset and its neighbours. Large domains open focused on their most connected dataset. **Find in diagram** reaches any dataset or field. A minimap gives the overview. The default layout is computed from the data with dagre; saved positions never move. Edge *use* labels are not built: questions choose how to use a relationship (see the relationship dialog).
- **Creating a relationship:** drag a field from one card onto a field of another. The relationship dialog opens with that match pair pre-filled and asks the remaining questions in plain language:

```text
+-------------------------------------------------------------------------+
| New relationship: Licenses -> LOAs                                       |
|                                                                         |
| Rows match when (all must hold):                                        |
|   Licenses.license_id      =  LOAs.license_id            [x]            |
|   [+ Add condition]   [+ Condition involving another dataset]           |
|                                                                         |
| How will questions use this?                                            |
|   (o) Keep licenses that HAVE a matching LOA        -> Qualify (EXISTS)  |
|   ( ) Keep licenses that have NO matching LOA       -> Exclude (NOT EXISTS)|
|   ( ) Add LOA details to each license, keep all licenses -> Enrich (LEFT)|
|   ( ) Show one row per LOA                          -> Expand (detail)   |
|   (more than one can be allowed)                                         |
|                                                                         |
| How many LOAs per license?  ( ) exactly one  ( ) at most one             |
|                             (o) any number   [Check with data]  -> 0..37 |
|                                                                         |
| Name: covers_loa   Description: ...                                     |
|                              [Cancel]  [Add to change set CS-142]       |
+-------------------------------------------------------------------------+
```

- **"Check with data"** runs a bounded profiling query and shows the observed distribution (for example, min 0, median 2, max 37 LOAs per license; 4% of licenses have none). Observed data is evidence; the expected cardinality is still a human assertion that becomes a check.
- **"Condition involving another dataset"** creates a composite relationship (the A/B/C case from handoff Section 7). If the logic grows beyond equality pairs and simple technical predicates, the dialog offers "Implement as reviewed SQL" which opens the Query workbench with the relationship as the target.

### 3.4 Dataset editor

```text
+--------------------------------------------------------------------------------+
| Licenses                               Draft   [New dataset of distinct rows]  |
| One published license record · dbo.PRODUCER_LICENSES · Producer Licensing       |
| Overview   Fields 8   Relationships 2   Values 2   Checks 1   Code             |
+--------------------------------------------------------------------------------+
| Find a field…        [Business|Technical] | Status                 lic_status  |
| License ID                        key     | Label / Description / Synonyms     |
|   Identifier of the license               | VALUE MAPPING                      |
| Status                         values     |   7011  Terminated   ended    312  |
|   Current license status                  |   + map "7020" 18 rows             |
| Holder type                          ƒ    | IN THE DATA  7010 · 7011 · 7013    |
|   No description yet                      | TECHNICAL  type, time, expression  |
+--------------------------------------------------------------------------------+
```

The page keeps one draft and one save bar for the object; tabs only change the view.

- **Overview:** a readiness line (row meaning, key, fields described, unmapped codes, failing checks, each a link to the fix), name, description, **Grain** (**one row is…** and **Identified by**, key fields as chips checked against the draft, with a verdict: one row per key, or the most repeated values and the fix that fits — **Count identical rows once** when the repeats are identical copies, otherwise add the field that tells them apart, named from the data, or create a dataset with one row per combination; creating it also renames and re-keys the original as the records behind that grain, points it to the new dataset for counting and links the two many-to-one), **Rows included** (the row filter), **Answer columns** (ordered chips), and the source.
- **Fields:** a searchable list (label, description or "No description yet", markers for key, values, time, calculated) beside the selected field: label, description, synonyms, its value mapping (choose one, or create it from the field's values), its values in the data (a ranked list with each value's share of rows, or a few examples when every value differs), and the technical definition. A field without a data type shows its source column's type and is saved with it. "Technical" in the list shows names, types and source columns.
- **Relationships:** list of relationships where this dataset participates, each with a one-line plain-language summary and certification.
- **Values:** all value mappings on this dataset's fields, in one place, with rows per code from the data and the codes the mapping misses. Another field can be mapped from here.
- **Checks:** validation issues for the dataset and its fields, and the tests that use it.
- **Code:** the dataset's YAML (Section 4), editable.

### 3.5 Verify playground

```text
+-------------------------------------------------------------------------------+
| Verify  against: (o) Draft CS-142  ( ) Published v37                          |
| Q: Get licenses for producer A9906586 in Ohio for accident and health          |
+-------------------------------------------------------------------------------+
| Interpretation                                                                |
|  1. Licenses                                    row = one license record       |
|  2. where Holder key = A9906586     (identifier default: holder profile key)   |
|  3. where License state = Ohio      (OH)                                       |
|  4. keep licenses that cover product line Accident & Health (AH)  [Qualify]    |
|  Columns: License ID, License state, Status   (dataset defaults)               |
| [Show SQL]  [Show evidence]                                                   |
+-------------------------------------------------------------------------------+
| Result: 2 rows                                                                |
| ...grid...                                                                    |
+-------------------------------------------------------------------------------+
| [Looks right - save as verified example]   [Something is wrong - report]      |
+-------------------------------------------------------------------------------+
```

- The interpretation is rendered from the typed plan in business language, one line per operation, each line clickable to the element it used. This same rendering is used in the runtime app's answer trace, so "report issue on step 4" works identically in authoring and in production (Section 7).
- Running against the **draft** change set is how authors test before publishing.
- "Save as verified example" stores the question, the plan's semantic properties, and the expected result signature (Section 7.3).

### 3.6 Change set review

```text
+--------------------------------------------------------------------------------+
| CS-142  "Fix product line qualification"   by j.doe   Status: In review        |
| Validation: ✓ schema  ✓ references  ✓ profiling  ✗ 1 verified example changed  |
+--------------------------------------------------------------------------------+
| [Business view] [YAML diff] [Impact]                                           |
|                                                                                |
| Relationship "covers product line" (Licenses -> License product lines)         |
|   Uses: Expand (all licenses x lines) -> Expand + Qualify (licenses that match)|
|   Why:  Reported issue #31 - answer included licenses with no AH coverage      |
|   Source: issue #31, assistant proposal, accepted by j.doe                     |
|   Needs: [Contract: reviewer ✓] [Meaning: business owner - pending]            |
|                                                                                |
| Impact: 12 verified examples use this relationship                             |
|   11 unchanged   1 changed: "Licenses in OH with AH" 5 rows -> 2 rows  [diff]  |
|                                                                                |
|                       [Request changes]  [Approve]  [Publish]                  |
+--------------------------------------------------------------------------------+
```

- The **business view** groups proposals by element and renders each as a before/after sentence. The **YAML diff** is a normal text diff for developers. **Impact** lists verified examples and dependent elements affected, with re-run results.
- **Accept all** decides every pending proposal the page shows that the person's role may accept, after saying what they cover. It is there for a change set of many alike, such as one dataset for each of 200 tables. A proposal that asks for another role's confirmation stays pending, and nothing is published by it.
- Publishing requires: validation passing (or explicitly waived with reason), required certifications for changed aspects, and approvals per domain policy. Publishing produces a new model version; rollback is "publish previous version" through the same path.
- Deleting an object or a whole domain is a set of proposals in the change set, reviewed and published like any edit. Nothing is purged: the history keeps every version, and the Change sets page lists published deletions with **Restore**, which proposes them again.
- An open change set can be abandoned with a reason. It is kept, hidden from the lists unless asked for, and can be reopened. Published change sets are versions and stay.

## 4. Model-as-code: YAML and JSON round-trip

Goal: the app is fully usable without ever opening a file, but a developer who prefers files can read, edit, upload, and (later) Git-sync the entire logical layer, with no new language to learn. YAML and JSON are two serializations of the same schema.

### 4.1 Canonical store and projection

- The **relational catalog remains canonical**. YAML is a deterministic projection of the published model (or of a change set's draft state), and an input channel that produces proposals. It is not a second source of truth.
- **Deterministic output:** fixed key order, stable sort of collections (fields in default/declared order, others by ID), no timestamps, so exporting twice yields identical files and diffs are meaningful.
- **Stable names:** every object has a human-readable `name` (Ossie's identifier, e.g., `licenses`, field `licenses.status`, `covers_product_line`) that is immutable once published. Labels are freely editable. Renaming an ID is an explicit "rename" operation in the UI that updates references; in files, changing an ID looks like delete + add and is flagged by validation.
- **What is excluded:** generated and derived data — internal surrogate keys, revision numbers, timestamps, derived capabilities, embeddings, profiling results, certification records. An export may include a read-only `_meta` block for information; it is ignored on import.
- **SQL lives in `.sql` files**, referenced by relative path, so developers get syntax highlighting, linting, and normal diffs. Short single-expression SQL may be inlined.

### 4.2 File layout

One file per object, grouped by domain (`catalog export` writes it; see the developer guide's *Catalog as code*):

```text
catalog/
  producer_licensing/
    domain.yaml                     # purpose, owners, identifier default, ai_context
    datasets/licenses.yaml
    base_queries/license_product_lines.yaml   # long SQL in license_product_lines.sql beside it
    relationships/covers_product_line.yaml
    metrics/active_licenses.yaml
    value_mappings/license_status.yaml
    verified_queries/lic_ah_variant_1.yaml    # Section 5
    tests/ohio_ah_licenses.yaml               # Section 7.3
```

### 4.3 Example dataset file

Apache Ossie keys where Ossie has the concept, plus plain extra keys for what it lacks. Physical names follow the licensing fixture.

```yaml
apiVersion: catalog/v2
kind: Dataset
name: licenses
domain: producer_licensing
label: Licenses
description: Licenses held by producers, one per published license record.
source: dbo.PRODUCER_LICENSES
row_meaning: One published license record
primary_key: [license_id]              # checked: see Checks tab
fields:
  - name: license_id
    label: License ID
    expression: {sql: AGENT_AGENCY_LIC_ID_C}
    datatype: String
  - name: state
    label: License state
    description: Jurisdiction of the license
    expression: {sql: LIC_JURIS_ID_C}
    value_mapping: us_states
  - name: status
    label: Status
    expression: {sql: LIC_STATUS_C}
    value_mapping: license_status
  - name: holder_key
    label: Holder profile key
    expression: {sql: PRODUCER_USERID_C}
    ai_context: {synonyms: [producer id]}
settings:
  default_columns: [license_id, state, status]
---
apiVersion: catalog/v2
kind: Relationship
name: covers_product_line
domain: producer_licensing
label: License covers product line
from: license_product_lines            # Ossie: `from` is the many side
to: licenses
from_columns: [license_id]
to_columns: [license_id]
cardinality: many_to_one
join_type: left_outer
---
apiVersion: catalog/v2
kind: Metric
name: active_licenses
domain: producer_licensing
label: Active licenses
dataset: licenses
expression: {sql: "COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A')"}
datatype: Integer
```

The JSON form is the same document in JSON. The app shows whichever the user prefers.

### 4.4 Code tab

- Shows the YAML for the selected element's file (a dataset, a domain, a vocabulary), reflecting the active change set's draft state.
- Editing and saving does **not** write directly to the catalog. The app parses the file, validates it, diffs it against the draft state, and turns each difference into proposals in the active change set. The business view of the change set then shows those proposals in plain language, so a business owner can review a developer's YAML edit without reading YAML.
- Parse and validation errors are shown inline with line numbers and, where possible, a "fix" link to the equivalent UI control.
- UI edits immediately update the Code tab, so curious developers can learn the format by watching what a UI change produces.

### 4.5 Upload, download, and Git sync

| Operation | Behavior |
|---|---|
| **Download** | Zip (or single file) of the published model or of a change set, in the layout above. |
| **Upload** | One or more files or a zip. The app validates and diffs against the **base revision** recorded in the files (`_meta.base_version`, or the current published version if absent), and creates a new change set of proposals. Nothing is applied until reviewed and published. |
| **Git sync (later)** | A domain can be linked to a repository folder. Pushes to a configured branch create or update a change set; publishing can optionally write back the canonical export. PR review in Git and change set review in the app reference each other; publishing stays in the app (it runs validation, certification, and impact analysis). |

Conflict rules:

| Situation | Rule |
|---|---|
| File based on an older published version, and the same element changed since | Proposal marked **conflict**; reviewer sees base, theirs, and current side by side and chooses. Non-conflicting proposals apply normally. |
| Same element edited in the UI and in a file within one change set | Last write creates the proposal; earlier proposal for the same attribute is superseded but kept in history. |
| Element missing from an uploaded file set | **Not** a deletion by default. Deletion requires either an explicit `deleted: true` tombstone or a folder configured as `sync: authoritative`. Avoids accidental mass deletes from partial uploads. |
| Deleting an element that others depend on | Blocked; validation lists dependents (fields, relationships, verified examples, other domains). |
| ID changed in a file | Flagged as a probable rename; reviewer confirms rename (references updated) or delete + add. |
| Unknown keys | Rejected with a clear error — no silent ignore, so typos do not disappear. |

### 4.6 JSON Schema instead of a DSL

- Publish a versioned JSON Schema (`catalog/v2`) for every `kind` (Domain, Concept, Dataset, Relationship, Metric, ValueMapping, VerifiedQuery, Test). Developers get autocompletion, hover docs, and validation in VS Code/Cursor via the standard YAML language server, with no plugin to maintain.
- Schema validation checks shape. A second, server-side **semantic validation** checks what JSON Schema cannot: references resolve, source columns exist in the technical catalog, SQL parses for its dialect, identity fields exist, expressions use the portable Ossie subset, and metric and verified-query definitions compile.
- The schema is intentionally small and mirrors the UI one to one. If a concept needs a new YAML key, it also needs a UI control, and vice versa. Anything that would require nested expression trees is expressed as a reference to SQL instead.

### 4.7 Apache Ossie

The native format is an Ossie superset, and `catalog ossie export|import` (or **Download as Apache Ossie**) converts a domain to and from one strict Ossie semantic model.

- **Import** produces a change set of proposals like any upload, so Ossie models from other tools are reviewed, not trusted. The import report lists the defaults it applied (labels from names; `many_to_one`, `left_outer` relationships, since Ossie leaves join type to the tool) and other vendors' extensions it could not keep.
- **Export** writes strict Ossie (`0.3.0.dev0`). Catalog-only keys (labels, row meaning, cardinality, join type, value-mapping links) move into `nonportable_extensions`. Value mappings, verified queries, concepts and tests have no Ossie counterpart and travel in the model's extension, so exporting and importing again changes nothing. The report counts what moved.
- Ossie's field `label` is a categorization tag, not display text. Import keeps it as `ai_context.category`. Per-aspect certification and decision history stay in the catalog.

## 5. Verified queries: queries as a logical-layer object

### 5.1 Recommendation

Add one object type, **Verified Query** (originally called Reference Query): a SQL statement (in the source's dialect) plus the natural-language question it answers, owned by a domain. It follows the shape of Snowflake semantic views' `verified_queries`, with declared parameters in the manner of LookML. Teams already have working SQL; letting them paste it is the lowest-friction way to populate the logical layer.

A reference query has two possible roles, and the design keeps them distinct:

1. **Evidence and authoring input (default).** The query is parsed into proposals (relationships, mappings, calculated fields, filters, default columns, measures). After the proposals are decided, the query stays attached as provenance ("this relationship was derived from these 3 queries") and, if it has a question and expected result, becomes a **verified example** (regression test).
2. **Promoted implementation (when decomposition is the wrong answer).** Some logic is clearer and safer as one reviewed SQL unit than as many small model elements — the three-way A/B/C match, the license-product-line mapping, a survivor rule. The query is then promoted to a database view with a **dataset** over it, declaring the output contract (columns, row meaning, identity), so it can be filtered, related and measured like any dataset. (Format 3 held such SQL in a base query kind; format 4 removed it.) A **verified** query also answers its own question directly: its SQL runs as written with declared `:name` parameters, and its optional `semantic_query` is the typed equivalent that validation compares with it.

What it deliberately is **not**: a free-floating runtime artifact the agent can pick and execute, or a second place where the same rule lives. Once a rule has been extracted into the model, the model is authoritative; the query is evidence. If a promoted query and a decomposed definition would both exist for the same rule, validation flags it.

Why not just store "approved queries" and let the agent pick one? Because the agent then has to match a new question to a near-identical query and patch literals and filters itself — which reintroduces untrusted SQL editing and makes "Ohio vs. Pennsylvania" or "AH vs. Life" a new query each time. Extracting the reusable parts into the model lets any combination be composed safely.

### 5.2 Object shape

```yaml
apiVersion: catalog/v2
kind: VerifiedQuery
name: lic_ah_variant_1
domain: producer_licensing
question: Get licenses for producer A9906586 in Ohio for accident and health
questions: [Ohio accident and health licenses for a producer]
dialect: tsql
connection: azure_sql_main
sql: lic_ah_variant_1.sql       # runs as written; :holder_key, :state and :product_line are bound
parameters:
  - {name: holder_key, datatype: String, default: A9906586, field: licenses.holder_key}
  - {name: state, datatype: String, default: OH, field: licenses.state}
  - {name: product_line, datatype: String, default: AH, field: license_product_lines.product_line}
semantic_query:                  # typed equivalent, compiled and compared during validation
  type: rows
  dataset: licenses
  filters: [{field: holder_key, op: eq, values: [A9906586]}, {field: state, op: eq, values: [OH]}]
  related: [{relationship: covers_product_line, exists: true, where: [{field: product_line, op: eq, values: [AH]}]}]
status: verified                 # draft | evidence | verified | retired
verified_by: r.kim
```

Lifecycle:

```mermaid
flowchart LR
    draftQ["draft: SQL pasted, findings reviewed"] --> verified["verified: validated against its reference result"]
    draftQ --> evidence["evidence: kept as provenance, never executed"]
    draftQ --> promoted["promoted: a view with a dataset over it"]
    verified --> retired[retired]
    evidence --> retired
```

### 5.3 What gets extracted

Parsing uses a dialect-aware SQL parser (sqlglot is a good fit for a Python backend: it parses T-SQL, Spark SQL, Snowflake, Postgres and others into an AST with qualified column lineage). Parsing gives structure; **profiling against the data gives evidence**; **people give intent**. The extraction never claims more than the SQL shows.

| SQL construct | Proposal | Determined from SQL | Must be confirmed by a person (and how it is asked) |
|---|---|---|---|
| `FROM` / `JOIN` table or view | Link to existing dataset, or "publish as new dataset" | Physical object, alias | Row meaning and identity of any new dataset |
| `JOIN ... ON a.x = b.x AND a.y = b.y` | **One** relationship with all match pairs (never two separate relationships) | Match pairs, which tables | Name and meaning; expected cardinality (with profiling evidence) |
| Join type (`INNER`, `LEFT`, ...) | Candidate relationship **use** | The syntax | Intent: "This query uses INNER JOIN. Is that because you only want licenses that have an LOA (Qualify), or because every license always has one?" `LEFT` suggests Enrich; the question becomes "Should licenses with no match still appear?" |
| `ON` predicate involving a third table | Composite relationship, or promote query to a query-backed relationship | All tables and predicates involved | Which option; extraction recommends promotion when more than one extra table or non-equality logic is involved |
| Literal predicate in `ON` (`AND d.is_current = 1`) | **Technical match condition** on the relationship | Placement | Confirm it is always required |
| Literal predicate in `WHERE` | Candidate **parameter** (if marked as a question input), **population filter** (always applied to the dataset), or **named filter** (reusable business filter such as "Active") | Column, operator, literal | Which of the three: "Is `STATUS = 'A'` part of what this dataset means, a reusable filter like 'Active', or just this question's input?" |
| `WHERE` that null-rejects an outer join | Warning on the relationship proposal | Detected structurally | Whether the outer join was intended (handoff Section 11, variant 2) |
| `CASE WHEN col = 'x' THEN 'Label' ...` over literals of one column | **Value mapping** (canonical label → source literal) | Literal pairs | Canonical names; whether the mapping is shared vocabulary |
| `CASE` involving `EXISTS`, several columns, or other tables | **Calculated field** whose implementation is the reviewed SQL expression | Expression and dependencies | Meaning and output values (e.g., Holder producer type: Individual / Agency / empty) |
| `IN (...)` / `=` against code columns | Candidate canonical values and literals for the field's Values panel | Literals | Business names for codes |
| `SELECT` list | Candidate default columns (ordered), and output contract if promoted | Columns and order | Which are defaults vs. incidental |
| `COUNT(*)` or `COUNT(column)` on a table-backed dataset | Count dataset rows with the appropriate filters and grouping | Dataset row count and, for a counted column, the number of SQL NULLs | Verify population, grouping and join multiplicity |
| Distinct counts, sums and other aggregates | Retain the expression with the saved query | Aggregate function and grouped columns | For DISTINCT, verify the intended identity and check for join fan-out |
| CTE / derived table | Candidate derived dataset, or kept inside a promoted query | Structure | Whether it has independent meaning |
| Window function, `ROW_NUMBER() ... = 1` | Candidate **survivor / normalization rule** on a dataset | Partition and order columns | Whether it defines the dataset's grain; tie-breaking completeness |
| `UNION [ALL]` | Candidate dataset with a union implementation | Branches | Row meaning and whether duplicates across branches are expected |

Every proposal carries **evidence**: the highlighted SQL span(s), and where relevant, profiling results run with bounded, read-only queries:

- match-pair uniqueness on each side (is `(col1, col6)` unique in `table2`?) → cardinality evidence;
- match rate (what share of `table1` rows have a match?) → informs whether INNER drops rows;
- distinct values of literal-compared columns → candidates for value mappings;
- null rates of join and identity columns.

Limits are explicit: dynamic SQL, stored procedures, temp tables, UDFs, and vendor-specific constructs the parser cannot handle are marked **not extracted** with the span highlighted, and the author can either promote the query as a whole (with a declared contract) or ignore that part.

### 5.4 The user's example

```sql
SELECT a.col1, a.col2, a.col4, b.col2, b.col3, b.col4
FROM table1 a
JOIN table2 b ON a.col1 = b.col1 AND a.col6 = b.col6
WHERE <filter expression>   -- optional
```

Proposals generated:

1. **Datasets:** `table1` and `table2` linked to existing datasets if published; otherwise "publish as dataset" proposals with row meaning and identity left for confirmation.
2. **Relationship** `table1 → table2` with two match pairs `col1 = col1` **and** `col6 = col6`, as one relationship. Profiling shows, for instance, "(col1, col6) is unique in table2 for 100% of rows; 92% of table1 rows match". Proposed cardinality: many-to-one, pending confirmation.
3. **Use question** because of `INNER JOIN`: "8% of table1 rows have no match and would be dropped. Should those rows be excluded (Qualify) or kept with empty table2 columns (Enrich)?"
4. **Default columns / output:** `col1, col2, col4` from table1 plus `b.col2, b.col3, b.col4` as enrichment columns; or, if the author says this combination is itself a meaningful thing, a proposal to publish a **query-backed dataset** with this output.
5. **Filter:** if a `WHERE` exists, the three-way question from the table above (parameter, population filter, or named filter).
6. **CASE expressions,** if any: value mapping or calculated field proposals.

### 5.5 Extraction review screen

```text
+--------------------------------------------------------------------------------------+
| Reference query: lic_ah_variant_1          Status: Extracted   [Run] [Promote...]    |
+--------------------------------------+-----------------------------------------------+
| SQL                                  | Proposals (9)            [Accept all safe (4)]|
|                                      |                                               |
| SELECT l.AGENT_AGENCY_LIC_ID_C, ...  | RELATIONSHIPS                                 |
| FROM dbo.PRODUCER_LICENSES l         | [ ] Licenses -> LOAs on license_id            |
| JOIN dbo.PRODUCER_LOA loa            |     INNER JOIN: Qualify or always-present?    |
|  >ON loa.AGENT_AGENCY_LIC_ID_C =     |     Evidence: 4% licenses have no LOA         |
|  >   l.AGENT_AGENCY_LIC_ID_C<        |     [Accept as Qualify] [Edit] [Reject]       |
| LEFT JOIN dbo.RegEd_LOA_Codes_... m  | [!] LOAs -> RegEd mapping (code, state, type) |
|   ON m.RegEd_LOA_Codes = ...         |     Conflicts with published: covers_product_ |
|  AND m.[State] = l.LIC_JURIS_ID_C    |     line already implements this match        |
| WHERE l.PRODUCER_USERID_C = 'A99..'  |     [Use existing] [Propose change] [Reject]  |
|   AND m.Producer_Type = CASE WHEN ...|                                               |
|   AND m.ProductLine IN ('AH')        | CALCULATED FIELDS                             |
|                                      | [ ] Holder type (CASE WHEN EXISTS 1001 ...)   |
|                                      |     Differs from published Holder type:       |
|                                      |     missing key -> Agency here, empty there   |
|                                      | PARAMETERS                                    |
|                                      | [x] 'A9906586' -> Holder profile key          |
|                                      | WARNINGS                                      |
|                                      | WHERE on m.ProductLine null-rejects LEFT JOIN |
+--------------------------------------+-----------------------------------------------+
```

- Clicking a proposal highlights its SQL span; clicking SQL scrolls to the proposals derived from it.
- **Conflict detection against the published model** is the most valuable feature here: the extraction compares each proposal with existing definitions and shows *meaningful* differences (different join use, different classification rule, missing match pair), using the handoff's licensing analysis as the canonical example.
- "Accept all safe" accepts only proposals with no conflicts and no confirmation requirement (e.g., linking a table to an existing dataset). It sends them in one request with the revision of the draft the findings were read from, and they are staged together or not at all.
- Accepted proposals go into the active change set; the query's status moves to Reconciled when nothing is pending.

### 5.6 Reconciling several queries for the same question

When several reference queries answer the same question (the four licensing variants), the workbench offers a **compare** view:

| Element | Variant 1 | Variant 2 | Variant 3 | Variant 4 | Published model |
|---|---|---|---|---|---|
| License → LOA match | license_id | license_id | license_id | license_id | license_id |
| RegEd match | code, state, type | code, state, type | code, state, type | code, state, type | code, state, type |
| Holder type rule | EXISTS 1001 else Agency | same as 1 | per-key-row CASE | same as 3 | 1001 → Individual, else 1002 → Agency, else empty |
| Missing key behavior | Agency | Agency | license dropped | license dropped | empty, flagged |
| Result multiplicity | per LOA × mapping row | same | per key row × LOA × mapping row | same | one per license (Qualify) |

The reviewer picks the intended semantics once. The differences become **counterexample tests** (producer with no key, with both keys, with duplicate keys), so the rejected semantics can never silently come back. This turns the "which of these four is right?" discussion into a concrete, recorded decision.

### 5.7 Batch mode (later)

- Upload many `.sql` files, or ingest query history from sources that expose it (Azure SQL Query Store, Snowflake `QUERY_HISTORY`, Databricks query history).
- Proposals are clustered by signature (tables + match pairs, literal column, CASE pattern) and ranked by frequency and agreement. "Seen in 41 queries, 38 agree on these two match pairs, 3 omit `col6`" is a strong signal for a reviewer, and the 3 outliers are candidates for bug reports to their owners.
- Batch extraction never auto-accepts; it fills the review queue.

### 5.8 Safety

Reference query SQL is executed only for profiling and preview, through the same read-only, least-privilege, time- and row-bounded execution gateway as everything else. A reference query is never executed at runtime unless it has been promoted, reviewed, and given a typed parameter contract (handoff Section 5).

## 6. Modeling assistant

A scoped agent that helps build and fix the logical layer. It is a different agent from the runtime question-answering agent: different system prompt, different tools, different success criteria. Its job is to turn what people know (and what the data and existing SQL show) into good proposals and good questions — not to answer business questions.

### 6.1 Where it lives and what it sees

- Right-hand panel, available on every screen. It follows the **current selection** (domain, dataset, field, relationship, reference query, change set, reported issue) and says so at the top: "Working on: Licenses → Relationships, change set CS-142".
- Technical discovery is already done, so the assistant works from the technical catalog (tables, columns, types, keys, profiling) rather than exploring sources blindly.

#### 6.1.1 Implemented model API and continuation

OpenAI generation uses Responses at `POST /responses`. Select
`IHUB_CHAT_MODEL=openai:<model>` with `OPENAI_BASE_URL` and `OPENAI_API_KEY`,
using `https://api.openai.com/v1` as the default API root. Historical
`LLM_MODEL` plus `LLM_BASE_URL` settings select the same Responses provider.
The provider-neutral `ChatModel` contract supports generation through the
selected provider's codec. [Configuration and migration](../apps/catalog/README.md#model-selection-and-startup)

The assistant's tool loop keeps returned messages intact. The Responses codec
retains complete ordered output items in `Message.provider_data`, including encrypted
reasoning, message phases and function-call IDs, and replays them with tool
results identified by `call_id`. Requests use `store: false`. The context
budget includes continuation data, and explicit telemetry content capture
includes it in the recorded response. Across HTTP requests, the UI sends text
history and the server assembles fresh catalog context.
[Provider state ownership](../packages/ihub-providers/README.md#openai-conversation-state)

A turn shows its work while it runs. The panel streams the turn as Server-Sent
Events: a pulsing indicator names the current step ("Searching the catalog ·
license status") with the elapsed time, and expands to the steps so far, the
notes the model wrote beside its tool calls and, when
`OPENAI_REASONING_SUMMARY` is set, the provider's reasoning summaries. Only
summaries are shown; raw reasoning stays encrypted. The finished turn keeps a
collapsed "Thought for 12s · 3 steps" summary above its reply. **Stop** closes
the stream and the loop stops before its next model or tool call, keeping
proposals already saved. [Progress events](../packages/ihub-semantic/README.md#answering-a-question)

The query planner requests JSON-object output through Responses `text.format`.
Function definitions use `strict: false` to preserve the existing optional and
arbitrary-object schemas. Refusals and incomplete responses enter the current
assistant error handling or planner fallback. Local HTTP fixtures verify the
provider and catalog integration. A live OpenAI Responses workbench turn
also exercised a function call and the reply grounded in the tool result.
[Verification record](workspace.md#check-a-change)

### 6.2 Context assembly

Context is assembled per turn, deterministically where possible, within a token budget. Higher rows win when the budget is tight.

| Priority | Context | How it is selected |
|---|---|---|
| 1 | System prompt: modeling role, hard rules, proposal format | Fixed, versioned with the app |
| 2 | Current selection: the element's full definition and certification state | By stable ID |
| 2 | Query workbench SQL, dialect, question and active domain | Required in full when supplied. An empty catalog gets a first-step note. |
| 3 | Active change set: pending proposals and open questions | By change set ID |
| 4 | Required dependencies of the selection (related datasets, mappings, SQL it references) | Dependency graph, by ID — not subject to top-k cutoff |
| 5 | Element memory: decision log and rejected proposals for the selected elements (Section 7) | By element ID |
| 6 | Domain conventions | By domain |
| 7 | Candidate technical objects and related model elements for the user's request | Hybrid lexical + vector search over the technical catalog and model |
| 8 | Conversation history | Recent turns verbatim, older turns summarized |

System prompt skeleton (illustrative):

```text
You help business owners and developers maintain a semantic catalog.
You produce proposals and questions, never final decisions.

Rules:
- Use only datasets, fields, and values that exist in the catalog or in tool results.
  Never invent table names, columns, codes, or business definitions.
- Grain, identity, relationship use, expected cardinality, and business definitions
  require confirmation by the owning role. Propose them with evidence; mark them
  "needs confirmation".
- When a decision belongs to a business owner and the current user is not one,
  use ask_owner instead of guessing.
- Prefer existing definitions. Before proposing a new element, search for one
  that already means the same thing.
- Every proposal cites evidence: a tool result, a SQL span, a decision, or the
  user's statement.
- Complex logic goes in reviewed SQL attached to an element, not in new syntax.
- Respect recorded decisions and rejections; if you think one should be revisited,
  say so explicitly and explain why.
```

### 6.3 Tools

| Tool | Effect | Notes |
|---|---|---|
| `search_catalog(query, kinds, domain)` | Read | Technical objects and model elements |
| `get_element(id)` | Read | Full definition, certification, dependents |
| `sample_values(column, n)` | Read (bounded source query) | Reads the named column through the configured source connection |
| `profile_column(column)` | Read (bounded) | Null rate, distinct count, top values |
| `check_cardinality(left, right, match_pairs)` | Read (bounded) | Uniqueness per side, match rate, distribution |
| `list_source_tables`, `describe_table(table)` | Read | Discover table names, dataset mappings, row counts (estimated from database statistics on Azure SQL), columns and keys |
| `parse_reference_query` | Read | Defaults to the workbench query and dialect, then the source dialect. Returns numbered findings with evidence and indexed options scoped to the active domain. |
| `apply_extraction_option(finding_id, option_index)` | Stages proposals | Stages the option as the turn read it once the draft's revision shows nothing was written since; otherwise reads the query again and stages only a finding that is still the same. Records a confirming role. Explain mode refuses this action. |
| `run_question(question)` | Read (bounded) | Runs a business question against the selected draft or published model |
| `propose_change(element, change, evidence, needs_confirmation_by)` | Writes a **proposal** into the active change set | Never accepts or publishes |
| `ask_owner(element, question, options, blocking)` | Creates a **question** in an inbox | Section 2.3 |
| `get_memory(element_ids, domain)` | Read | Decisions, rejections, conventions |

The assistant stages proposals for human review. Source discovery, profiling
and sampling use the backend's configured database identity. The persona in
the UI determines authoring and review permissions in the local catalog.

### 6.4 Modes

- **Free chat.** "Help me model the appointments table", "Why does Licenses have two relationships to Producers?", "Draft descriptions for all fields in this dataset."
- **Guided interview.** Started from a new or incomplete dataset ("Model this with me"). The assistant walks a fixed checklist in business language, skipping what is already known, and turns each answer into proposals:
  1. What does one row represent? (shows a sample of rows; flags duplicates on the candidate identity)
  2. What identifies a row? (proposes candidates from keys and uniqueness profiling)
  3. Which rows belong in this dataset at all? (population filter)
  4. For each code-like column: what do these values mean? (from distinct values)
  5. How does this relate to datasets already in the domain? (proposes relationships from keys, name similarity, and value overlap; asks use questions)
  6. Which columns should a normal answer show?
  7. Give two or three questions people actually ask, and what the right answer looks like. (becomes verified examples)
- Questions in the checklist that belong to the other role are routed with `ask_owner`, so a developer can finish the technical half and leave the business half queued for the owner.
- **Explain.** Given an element, answer, or verification result: "Why did this answer use EXISTS instead of a join?", "What depends on this mapping?" Read-only; useful for onboarding new team members.
- **Fix.** Started from a reported issue (Section 7). The assistant reads the trace, identifies the most likely faulty element, and drafts a correction proposal plus a regression example.

### 6.5 Proposal cards

Assistant output that changes the model is rendered as cards identical to proposals from other channels, with an evidence section:

```text
+---------------------------------------------------------------+
| Proposal: add use Qualify to "covers product line"             |
| Licenses -> License product lines                              |
|                                                                |
| Before: Expand only (one row per license x line, LEFT JOIN)    |
| After:  Expand + Qualify (keep licenses that cover the line,   |
|         once each, via EXISTS)                                 |
|                                                                |
| Evidence                                                       |
|  - You said: "only licenses that actually have AH"             |
|  - Reference queries lic_ah_variant_1..4 all filter on line    |
|  - Profiling: 1.8 lines per license on average (joining would  |
|    duplicate license rows)                                     |
| Needs confirmation by: reviewer (contract)                     |
|                                    [Accept] [Edit] [Reject...] |
+---------------------------------------------------------------+
```

Rejecting asks for an optional one-line reason ("we do want unmatched licenses for the coverage report"). Rejections with reasons are stored as element memory, so the assistant does not propose the same thing again (Section 7.2).

### 6.6 How the assistant is evaluated

- **Online:** proposal acceptance rate, edit-before-accept rate, rejection reasons, and questions answered vs. abandoned — per mode and per proposal kind.
- **Offline:** a small benchmark of modeling tasks built from real onboarding sessions (e.g., "given these tables and these 4 queries, produce the license-product-line relationship"), scored against the reviewed model. Run it when the prompt, model, or tools change.

## 7. Memory and correction architecture

### 7.1 Principle: fix the model, then lock the fix with a test

When an agent gets something wrong — for example, it uses a LEFT join where the business meant INNER — the durable fix is almost never "remember this in a prompt". It is:

1. find the model element that caused the wrong behavior (or the missing element that should exist);
2. correct it through a change set; and
3. add a verified example that would have caught the mistake, so it cannot regress.

Free-text "memories" injected into prompts are the last resort, used only for guidance that genuinely cannot be expressed as model structure or tests. They are scoped, reviewed, and retrievable by element, and they never override the published model.

This makes memory auditable (every correction is a change set with a reason), testable (every correction has a test), and shared (the fix helps every user and agent, not one conversation).

### 7.2 Memory tiers

In order of precedence. A lower tier never overrides a higher one; when they disagree, the conflict is surfaced for review.

| # | Tier | What it holds | Written by | Retrieved by | Affects runtime directly? |
|---|---|---|---|---|---|
| 1 | **Published model** | Datasets, fields, relationships, mappings, rules, defaults | Change sets | ID (dependency graph) and search | Yes — it *is* the runtime semantics |
| 2 | **Verified examples** | Question → expected plan properties and result signature | Saved from Verify playground; created by every correction | Element ID (impact analysis); similarity to new questions | As few-shot examples and as regression gates on publish |
| 3 | **Element decision log** | Why an element is the way it is, including **rejected proposals and their reasons** | Change set descriptions, review comments, rejection reasons, answered questions, summarized assistant sessions | Element ID | No — context for authoring agent and reviewers; runtime agent sees short rationale only when relevant |
| 4 | **Conventions** | Domain or team guidance ("qualification uses EXISTS", "status always means current status unless 'history' is asked") | Reviewers, through change sets | Domain | Only as reviewed guidance text; cannot override tiers 1–2 |
| 5 | **Session memory** | Current conversation, working assumptions | The assistant | Current session | No; summarized into tier 3 when the change set publishes, otherwise discarded |

Two properties keep this from rotting:

- **Keyed to elements and revisions.** Decisions, rejections, and verified examples reference element IDs and the revision they were made against. When an element changes, linked memory items are flagged "review: element changed since this was recorded" in the Inspector, instead of silently becoming wrong.
- **Uncertified memory never changes runtime behavior on its own.** A reported issue or an assistant suggestion is a proposal until reviewed. A user saying "use INNER here" in a chat does not change the next answer for everyone; it starts a correction.

Session-level overrides are still allowed for the user's own session ("for this conversation, include unmatched licenses"). They are shown in the answer's interpretation and are not persisted beyond the session unless turned into a correction.

### 7.3 Verified example shape

```yaml
apiVersion: catalog/v1
kind: VerifiedExamples
domain: producer_licensing
examples:
  - id: ex_lic_oh_ah_producer
    question: Get licenses for producer A9906586 in Ohio for accident and health
    expects:
      grain: licenses                 # one row per license record
      operations:
        - filter: { field: licenses.holder_key, value: A9906586 }
        - filter: { field: licenses.state, value: OH }
        - qualify: { relationship: covers_product_line, product_line: AH }
      result:                          # optional; needs a stable fixture or snapshot
        row_count: 2
        key_set: [L-100231, L-100877]  # illustrative
    origin: issue_31                   # or: verify_playground, reference_query:lic_ah_variant_1
    certified_by: a.patel (business owner)
```

Plan-level expectations (grain, operations, relationship use) are stable even when data changes; result-level expectations need fixtures or snapshot dates and are optional. Synthetic fixtures from handoff Section 18 (A/B/C, multi-license producers, 1001/1002 key cases) are expressed in the same format.

### 7.4 Answer trace and reporting an issue

The prototype also records every answer and every assistant turn as a run that developers and reviewers can open: each step, each model call with its prompt and tools, each tool result, the rows an answer returned and the usage. Knowledge Studio's interpretation of each query and each validation are runs too. A question that nothing in the domain answers is declined with the domain's example questions, and recorded as unanswered. See [Agent runs](../apps/catalog/README.md#agent-runs).

Every answer — in the runtime app and in the Verify playground — shows its interpretation as a numbered list of business-language steps, each linked to the element that produced it (Section 3.5). "Report issue" is available on the whole answer and on each step:

```text
Step 4: keep licenses that cover product line Accident & Health   [Qualify]
        via relationship "covers product line"                     [Report ▾]
                                                                   - Wrong rows included
                                                                   - Wrong rows missing
                                                                   - Wrong value / code
                                                                   - Wrong columns
                                                                   - Should have asked me
```

The reporter only needs to say what was wrong in their own words; the trace already identifies where.

### 7.5 Correction record

```yaml
correction:
  id: issue_31
  reported_by: m.chen (viewer)
  trace: run_8f2c...                      # plan, SQL, model version, result signature
  element: relationship:covers_product_line   # pre-filled from the step; editable
  observed: "Licenses without AH coverage appear in the list, with empty product line."
  expected: "Only licenses that have AH."
  evidence: [ "row L-100554 has no AH LOA" ]
  triage: model_defect                     # see 7.6
  resolution:
    change_set: CS-142
    tests_added: [ ex_lic_oh_ah_producer ]
  status: resolved                         # new | triaged | in_change_set | resolved | wont_fix
```

### 7.6 Triage

```mermaid
flowchart LR
    answer[Answer with trace] --> report["Report issue on a step"]
    report --> triage{Triage}
    triage -->|"Model defect: element is wrong"| fixModel[Change set proposal]
    triage -->|"Agent misuse: model correct, agent chose wrongly"| addExample[Verified example plus guidance]
    triage -->|"Ambiguity: question had two valid readings"| addDefault[Default, clarification rule, or alias]
    triage -->|"Data defect: source data wrong"| dataIssue[Data quality check and owner notified]
    triage -->|"Not a defect"| explain[Explain and close]
    fixModel --> addTest[Regression example added]
    addExample --> addTest
    addDefault --> addTest
    addTest --> impact["Re-run impacted examples via dependency graph"]
    impact --> publishFix[Review and publish]
```

| Triage class | Typical cause | Fix lands in |
|---|---|---|
| **Model defect** | Wrong relationship use, missing match pair, wrong mapping literal, wrong identity | Tier 1 via change set, plus tier 2 test |
| **Agent misuse** | Model is right but the runtime agent picked the wrong field/relationship or misread the question | Tier 2 example (few-shot + regression); if systemic, a better field description or alias (tier 1) before any convention (tier 4) |
| **Ambiguity** | "Active" or a bare identifier had two reasonable readings | Identifier default, alias, or a clarification rule (tier 1), plus test |
| **Data defect** | Source rows are wrong or violate an assertion | Data-quality check on the dataset; source owner notified; answer may carry a coverage warning |
| **Not a defect** | Answer was correct; expectation differed | Explanation recorded in decision log; optionally a better description |

The assistant's **Fix** mode (Section 6.4) can pre-triage: read the trace, compare with the decision log and verified examples, and draft the most likely classification and correction. A reviewer confirms.

Mistakes the assistant makes **during authoring** follow the same pattern at a smaller scale: a rejected proposal with a reason is stored in the element's decision log, and a rejected proposal that would have caused a wrong answer can be turned into a counterexample test with one click.

### 7.7 Worked example: LEFT join used where INNER was meant

1. **Symptom.** A licensing user asks "Licenses for A9906586 in Ohio with accident and health". The answer lists 5 licenses; 3 have an empty product line.
2. **Report.** The user clicks *Report → Wrong rows included* on step 4 ("show each license with its product lines, keeping licenses with none — via covers product line [Expand]"). The correction record is created with the trace and element pre-filled.
3. **Triage.** The assistant (Fix mode) sees that the relationship's only published use is **Expand with unmatched licenses kept** (rendered as `LEFT JOIN`), while the question asks for licenses *with* AH. It checks the decision log: no recorded reason for Expand-only; the relationship was created from a reference query that used `LEFT JOIN` with a null-rejecting `WHERE`, and the extraction warning was accepted without changing the use. Proposed triage: **model defect**.
4. **Proposal.** "Add use **Qualify** (EXISTS) to covers product line; keep Expand for 'licenses with their lines' reports." Plus a new verified example from this question with expected operation `qualify: covers_product_line` and grain `licenses`.
5. **Impact.** Change set review re-runs the 12 verified examples that depend on the relationship: 11 unchanged; 1 changes from 5 rows to 2 — this example. No other domain is affected.
6. **Review.** The reviewer certifies the contract change; the business owner confirms the meaning ("a license covers a line only if an LOA on that license maps to it"). The decision log records: *"Qualify added after issue #31; Expand retained for 'show all licenses with their lines' reports."*
7. **Publish.** New model version. The runtime agent now sees both uses with descriptions and picks Qualify for "with AH"; the verified example blocks any future change that reintroduces the old behavior.
8. **Close.** The reporter is notified with a link to the change.

Nothing in this flow required anyone to write a prompt memory, and nothing in it changed runtime behavior before review.

### 7.8 Storage

All memory tiers live in the existing catalog database as ordinary tables keyed by element ID and revision (change sets, proposals, questions, corrections, decisions, verified examples, conventions). Embeddings for similarity retrieval of examples and conventions are a derived, rebuildable index, like the rest of retrieval (handoff Section 9). No separate memory service is needed for V1.

## 8. End-to-end walkthroughs

### 8.1 Onboarding the Licenses dataset (developer + business owner)

1. **Connect / pick.** The developer opens Technical catalog → `azure_sql_main.dbo.PRODUCER_LICENSES` → *Create draft dataset*. A change set "Onboard Licenses" is created.
2. **Preview.** The dataset editor opens with a bounded sample and discovered columns. The assistant offers the guided interview.
3. **Describe (developer half).** The developer answers row meaning ("one published license record") and accepts the identity proposal `license_id`; the uniqueness check runs and passes on the current data. They pick direct fields in the Fields grid; the assistant drafts labels and descriptions from column names and samples. For `LIC_STATUS`, the assistant shows distinct values and creates a blocking question for the business owner: "What do A, I, T, P mean, and which count as Active?"
4. **Describe (business half).** The owner sees the question on Home, answers it in the Values panel (canonical Active → A, P; Terminated → T), edits two descriptions, and certifies meaning for the dataset and its fields.
5. **Relate.** In Model view, the developer drags `license_id` onto License product lines; the dialog asks the use questions; they choose Qualify and Expand, and "any number" for cardinality after *Check with data*.
6. **Verify.** In the Verify playground (against the draft), the owner asks three real questions; two look right and are saved as verified examples. The third reveals a missing default column, fixed inline.
7. **Publish.** The reviewer opens the change set: business view, YAML diff, checks green, examples saved. Approve → publish → version 1 of Licenses.

### 8.2 Pasting the four licensing SQL variants

1. The developer opens Query workbench and pastes variant 1 with the question "licenses for A9906586 in Ohio with AH". Literals are marked as parameters.
2. Extraction proposes: Licenses → LOAs relationship, LOAs → RegEd composite match (code, state, type), a Holder type calculated field, product-line value `AH`, and warns that the `WHERE` null-rejects the `LEFT JOIN`.
3. They paste variants 2–4. The compare view (Section 5.6) shows agreement on match pairs and disagreement on the holder-type rule and missing-key behavior.
4. The developer decides the license-product-line logic should be **one reviewed SQL unit** and promotes a cleaned-up query to implement the dataset *License product lines* (license_id, product_line), with the steward-confirmed ordered holder-type rule from handoff Section 11.
5. The four originals stay attached as evidence. The compare differences become counterexample tests (no key, both keys, duplicate keys).
6. The business owner certifies the meaning of "License covers product line"; the reviewer certifies the contract; publish.

### 8.3 A business owner fixes a status mapping without touching SQL

1. A new status code `S` (suspended) starts appearing. A data-quality check on Licenses flags "unmapped value S (0.4% of rows)" on the owner's Home page.
2. The owner opens Values for Status, adds canonical *Suspended* → `S`, and decides it does not count as Active.
3. The change set's impact view shows two verified examples whose counts would change once S rows exist in their population. The owner confirms that is expected; the reviewer approves; publish. No developer involvement needed.

### 8.4 A developer bulk-edits YAML

1. The developer downloads the Producer Licensing domain, opens it in their editor (JSON Schema gives autocompletion), and adds descriptions and aliases to 30 fields and a new shared vocabulary file.
2. They upload the zip. The app creates change set CS-150 with 31 proposals; one conflicts because the owner edited a description in the UI yesterday — shown side by side.
3. The business owner reviews CS-150 in the business view (plain-language before/after, no YAML), resolves the conflict, certifies meanings; publish.

### 8.5 A reported LEFT/INNER error

See Section 7.7.

## 9. Relation to NVIDIA Auto Ontology

[NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) is an open-source library (Apache 2.0) that builds a governed ontology from enterprise metadata: tables, columns, keys, views, and query history. It profiles data, uses LLMs to find foreign-key candidates, describe columns, name business terms, and suggest SQL metrics from query history. People then test the draft with questions and certify it, and the ontology is exposed through MCP, CLI, and REST, with import/export as Apache Ossie YAML. It stores the ontology in Postgres with pgvector embeddings. (Summary based on the project's README and architecture docs as of November 2026; verify current capabilities before relying on specifics.)

**It is closely related to what this design builds** — essentially an automated version of the technical-to-logical drafting step, plus certification and correction learning.

| Aspect | Auto Ontology | This design |
|---|---|---|
| Drafting from metadata and query history | Core strength: automatic, LLM + profiling | Reference query extraction (Section 5) and assistant; batch query-history mining later |
| Certification | Experts certify names, descriptions, attributes; certification marks elements as reviewed | Per-aspect certification (meaning / contract / implementation) tied to roles; affects publish and runtime notes |
| Relationships | Joins (declared and inferred, confirmed against data), bridge tables | Relationships with **uses** (Qualify / Exclude / Enrich / Expand), row preservation, composite multi-table matches |
| Grain and identity | Not a central concept | Central correctness contract (handoff Section 6) |
| Value mappings | Not a central concept | Scoped canonical-to-literal mappings, identifier defaults |
| Change control | Edits saved and re-embedded; certification as a marker | Change sets with validation, impact analysis on verified examples, publish/rollback |
| Correction learning | "Fold certified corrections and usage back into the ontology" | Triage → model change + regression example (Section 7) |
| Sources | SQL engines (PostgreSQL, MySQL, Databricks, Snowflake, ClickHouse, Trino, DuckDB, SQLite, and others) | SQL first (Azure SQL), then ADLS/files, NoSQL, documents, APIs via resource adapters |
| Exposure | MCP, CLI, REST | Runtime agent API; MCP optional (handoff Section 14) |

**Recommendation:** do not adopt it as the source of truth, because its model lacks the grain, relationship-use, and value-mapping contracts this design depends on, and it is SQL-only. It is worth a time-boxed evaluation as an **optional bootstrap**: run it against a non-production copy of a source, import its output through the Ossie adapter (Section 4.7) as a change set of proposals, and measure how many proposals reviewers accept. If the acceptance rate is high, it can become one more proposal channel feeding the same pipeline. Check Azure SQL support first; Azure SQL is not in its documented connector list.

## 10. V1 scope for the UI

**V1** — enough to onboard the licensing slice end to end with both roles:

- Change sets and proposals as the single edit pipeline; business-view and YAML-diff review; publish and rollback.
- Dataset editor (Overview, Fields, Relationships, Values, Checks, Code) and Model view with the relationship dialog.
- Code tab round-trip and single-file/zip upload and download, with JSON Schema.
- Reference query: single-query extraction, extraction review with conflict detection, promotion to query-backed dataset/relationship, compare view for a handful of variants.
- Modeling assistant: free chat, explain, and propose; `ask_owner` questions and the Home inbox.
- Verify playground; verified examples as regression gates on publish.
- Answer trace with per-step "Report issue"; correction records; manual triage (assistant pre-triage optional).
- Roles and per-aspect certification for one or two domains.
- Starting from a data dictionary: a one-step import, the unreviewed state with its three levels of warning, and a model filling gaps within a budget (Section 2.4).

**Later**, when pilot usage asks for it:

- Batch query-history mining and clustering.
- Git sync (folder-linked domains, PR ↔ change set linking).
- Guided interview polish and the assistant's Fix mode pre-triage.
- Ossie import/export adapter; Auto Ontology bootstrap evaluation.
- Conventions memory beyond a few hand-written entries per domain.
- Model view for non-relational resources (documents, APIs).

**Open UI questions:**

- Certification granularity: is per-aspect certification (meaning / contract / implementation) right for the pilot teams, or is one certification per element enough at first?
- Should uncertified published elements be usable at runtime with a warning, or blocked? Per-domain policy, but what default?
- Who may publish: reviewer only, or any certified owner for low-risk changes (descriptions, aliases)?
- YAML conflict policy details for Git sync (authoritative folders, tombstones) once a team actually wants it.
- Where the change set lives during review when a business owner and developer disagree: comment threads on proposals, or questions only?
- How much of the answer trace to show non-technical runtime users by default.
