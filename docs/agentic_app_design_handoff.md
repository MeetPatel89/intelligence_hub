# Agentic_App — Semantic Platform Design Handoff

**Purpose:** Carry the design conversation into a fresh ChatGPT session or an AI coding editor without loading the original conversation, screenshots, and long architecture prompts.

**Baseline:** Our latest agreed direction is a small, intuitive, BI-style semantic catalog over heterogeneous data systems. Earlier architecture ideas are retained only where they protect correctness or provide useful extension boundaries.

**Scope:** This is a consolidated design understanding, not a claim that all of it is implemented or production-certified.

The workspace's implemented OpenAI generation contract uses Responses
for `openai:<model>` and historical `LLM_*` configuration. Section 14.1 records the implementation details
needed for agent handoff. [Current developer guide](workspace.md)

## 1. Start the next conversation here

I am building an internal enterprise agentic application, **Agentic_App**, initially over Azure SQL and Azure Data Lake Storage Gen2 (ADLS Gen2), ultimately over structured, semi-structured, and unstructured resources: SQL/NoSQL systems, lakehouse tables, CSV/Parquet/JSON/XML, documents, VM file systems, APIs, and similar sources.

The goal is not merely natural-language-to-SQL. It is a governed semantic access layer through which agents can answer business questions accurately, discover and combine relevant resources, and return useful results with traceable evidence. The app is under development and must be maintainable by one or a small number of developers. Other teams in the company should be able to onboard without learning a proprietary semantic programming language.

**The key product requirement:** Publishing and maintaining structured data should feel roughly like conventional BI modeling: select a working dataset, describe the fields, define meaningful relationships, map business values, specify what a record means, and verify representative questions. Complex calculations and transformations should use tools engineers already know, especially SQL. The platform should automate routine metadata, retrieval, validation, and query composition.

Please continue from the following design. Treat the latest simplified authoring approach as superseding earlier suggestions to make every predicate, expression, operation, binding, or governance detail a separately configured object. Challenge remaining assumptions where necessary, but preserve the correctness requirements and avoid speculative infrastructure. Distinguish the proposed design from the observed source information and steward-confirmed assertions. Do not claim to have inspected our repository or production data unless actually provided access.

## 2. How our design evolved, and why

| Stage | Original idea or discovery | What we retained or changed |
|---|---|---|
| Agent Skills for NL→SQL | Could SKILL.md and references provide all table, column, join, and business context? | Agent Skills can package procedural guidance using progressive disclosure. Canonical business facts, reviewed executable definitions, and security enforcement should remain outside skills. MCP is optional for tool exposure. |
| Structured semantic model | Store fields, join rules, cardinality, value lookups, and verified questions in a catalog. | Keep structured metadata for what the runtime needs; retrieve relevant definitions rather than prompt-stuffing. Do not make every expression a separate object. |
| Safe joins | A graph of table-to-table edges cannot guarantee join type, predicate conjunction, preservation, or correct aggregates. | Define relationship semantics, expected multiplicity, complete match conditions, and permitted uses; compile or invoke reviewed implementations. |
| Three semantic layers | Technical, Logical, Business. | Keep these responsibility zones. They do not require three services or three separate editors. |
| Generalized semantic platform | Business concepts should survive physical schema changes and should work across heterogeneous sources. | Use stable identifiers, explicit implementation bindings, source adapters, typed runtime operations, and evidence. No need for a universal expression language. |
| Three-table relationships | A→B→C graph traversal may omit a required predicate involving A and C. | Complete multi-input relationship definitions or reviewed composed SQL datasets, with dependencies loaded deterministically. |
| Column selection and result grids | Default fields, user-selected columns, spreadsheet-like operations. | Curate defaults by dataset/use case and grain; separate displayed projection from execution dependencies and explicit grain-changing operations. |
| Multiple SQL formulations | Four real license/LOA queries appeared equivalent for a particular producer. | Verify business semantics, grain, multiplicity and classification first; optimize only eligible equivalent implementations. |
| Actual app screenshots | Catalog authoring exposed many internal binding attributes and a complex `first_existing`/`per_row` expression language. | This was overengineered for onboarding and a small team. Simplify both authored model and UI, not just hide fields. |
| Latest design | Minimal BI-style objects with native SQL for sophisticated logic. | Dataset-centered editing, seven core concepts plus optional measures, derived metadata, narrow runtime interface, and tested contracts. |

The guiding distinction is **semantic sophistication does not require authoring-language sophistication**. A complex rule can have a simple, understandable interface and a reviewed SQL implementation.

## 3. Architecture: keep three layers, not three competing models

```text
Business layer                 What the business means
  datasets/entities, fields, concepts, domains, examples
                │ explicit semantic references / bindings
                ▼
Logical layer                  How information is safely interpreted and used
  published datasets, grain, identity, fields, relationships,
  mappings, measures, native implementations and capabilities
                │ source references / bindings
                ▼
Technical layer                What exists in the source systems
  discovered tables, views, files, columns, types, constraints,
  locations, schema observations and provenance
                │
                ▼
Azure SQL | ADLS / Delta | Other SQL / NoSQL | Files | APIs
```

- **Technical Catalog:** Discover source objects, schemas, column types, nullability, declared PK/FK/unique constraints, indexes, formats, locations, partitions, etc., where available. Distinguish discovered facts, manual source configuration, profiling results, and human assertions. A declared source key is not automatically a global business identity. Keep discovery provenance and track schema drift.
- **Logical Semantic Model:** A queryable dataset or other resource with a source implementation, meaning of its outputs, identity/grain, approved relationships, mappings, computations, and supported operations. It protects computational correctness. A logical dataset can be backed by a table, a reviewed view/query, or a collection of files; it need not be a 1:1 physical table wrapper.
- **Business Ontology / vocabulary:** Business names, meanings, aliases, expected outcomes, reusable concepts, domains, and relevant defaults. It describes the business independently of physical tables. A term such as License may refer to current-license, license-history, and license-product-line datasets. Do not treat every UI section or business domain as a business entity.

Responsibilities: business stewards own meanings and approve population/metric definitions; engineers own source implementations and mappings; logical rules, grain, identity, and bindings are jointly reviewed. Ordinary authoring should be one coherent dataset workflow, with appropriate permissions for each part.

Keep **governance, retrieval, and runtime** as cross-cutting concerns, rather than adding more semantic layers. Retain stable identifiers and explicit bindings between meanings and implementations. Multiple implementations can be supported when needed; do not demand precedence/authority/jurisdiction/use-case settings for every ordinary single-source binding.

## 4. The latest minimal authoring model

All seven concepts from the user's latest proposal are useful. They need not all be top-level navigation items, independent tables, or independently published objects.

| Concept | Human-maintained minimum | Ordinary authoring location |
|---|---|---|
| **Entity / logical dataset** | Name, meaning, source implementation, population, definition of one row, normal output. | Main dataset page. |
| **Attributes / fields** | Business label and description; direct source column or calculated output; optional aliases and value mapping. | Fields grid inside dataset. |
| **Relationships** | Business role, source/target, complete matching logic, intended use, expected cardinality and row preservation where relevant. | Relationships tab inside dataset. |
| **Mappings** | Canonical value, source value(s), aliases, actual applicable scope. | Field's Values panel; shared vocabulary when needed. |
| **Grain and identity** | Meaning of one record, identity fields and scope, reviewed normalization if source is not at that grain. | Dataset Record definition panel. |
| **Business concept** | Reusable meaning and aliases linked to the dataset, field, rule, relationship, or measure implementing it. | Local definition or shared business term. |
| **Business domain** | Subject area, purpose, related datasets/terms, ownership and relevant retrieval defaults. | Domain page, e.g. Producer Licensing or Contracting. |
| **Measures (optional addition)** | Meaning, calculation, counted identity or aggregation, compatible grouping/grain. | Optional dataset field category; independent shared metric only when reuse requires it. |
| **Reference query (addition)** | Existing SQL plus optional question; marked parameters. Evidence and authoring input that is parsed into proposals and kept as provenance/verified example; can be promoted to the reviewed implementation of a query-backed dataset or relationship. Not a separate runtime rule. | Query workbench; see [semantic_catalog_ui_and_authoring_design.md](semantic_catalog_ui_and_authoring_design.md) Section 5. |

Default visible fields, preferred identifier interpretation, owner inheritance, and example questions are dataset/domain settings, not new obligatory global object types. A relationship with a single local consumer can be maintained locally. Promote an object to independent management when it has meaningful independent reuse, ownership, permissions, or lifecycle.

**Conceptual shape only** — not a requirement to teach developers YAML, build another DSL, or replace the existing persistence schema:

```yaml
# Readable illustrative model; actual implementation names must be verified.
dataset: licenses
label: Licenses
domain: producer_licensing
source: approved_license_view_or_query
row_meaning: One published license record
identity: [license_id]  # Example only: confirm uniqueness and scope first.
fields:
  - name: state
    label: License state
    source: LIC_JURIS_ID_C
    description: Jurisdiction of the license
  - name: holder_type
    label: Holder producer type
    source: holder_producer_type
    description: Type used for interpreting license LOA mappings
  - name: status
    label: License status
    source: approved_status_column
    value_mapping: license_status
relationships:
  - name: covers_product_line
    target: license_product_lines
    use: qualification
    implementation: approved_license_product_line_match
settings:
  default_columns: [license_id, state, status]
  unqualified_identifier: holder_profile_key  # Bind to verified field/lookup.
```

IDs, effective types, generated dependencies, revision metadata, and executable references can exist internally without becoming required fields in the authoring UI.

## 5. Use native implementations, not a custom semantic programming language

The actual catalog screenshots made the adoption problem clear. A `logical_binding` displayed repeated labels, domains, owner, membership role, revision, technical/logical IDs, implementation kind, population/jurisdiction/use-case/effective-time context, precedence (100), authority (`system_of_record`), capabilities, a long property-map dump, preconditions, approval/evidence state, etc. The field `Holder producer type` contained a nested expression with `first_existing`, an alternate `per_row` draft, relationship IDs, `exists` operation IDs, predicate IDs, canonical value IDs, fallback, input IDs and output type. This essentially exposed an application-specific programming language. The developer would have to learn the language and the platform team would have to maintain its parser/evaluator, validation, versioning, authoring, and debugging.

**Correction:** Let a team publish a table/view, version-controlled read-only SQL query, existing service, or document collection. They describe the interface, semantics, outputs, and tests. Keep complicated calculations in readable SQL or the existing native implementation. Do not translate all native expressions to your own expression tree for authors. A modest typed internal query plan still makes sense for controlled projection, filter, existence, aggregate, etc.; it is an internal interface, not a new authoring language.

For routine fields, a source field picker plus label, description, mapping, and default display is sufficient. For computed fields, reference a column in the approved view/query or one reviewed calculation. Dependencies can be generated when reliably extractable, with reviewed declarations for complex cases. Make one location authoritative for a rule. Do not keep competing draft strategies as separate published business fields just to compare implementation options.

A registered query must have a reviewed, typed input/output contract. The runtime may wrap/combine it only where the implementation supports that composition. Use database-native syntax and server-controlled parameter binding, authorized connections, read-only/least-privilege policies, timeouts, row/resource budgets, and safe validation. Do not treat arbitrary SQL text supplied by an end user or LLM as approved. Source-native SQL can require rewriting during source migration; stable contracts and tests are the tradeoff, not a promise of zero migration work.

### Simplify existing metadata

| Current kind of metadata | Treatment |
|---|---|
| Labels, business definitions, aliases, examples, mappings, grain | Prominently editable where they help users or affect answers. |
| IDs, revision, timestamps, source object kind | Generated or discovered; inspectable. |
| Owner and domain repeated on children | Inherit when appropriate; override only for real differences. |
| Membership/role | Govern through actual authorization, not redundant field metadata. |
| Optional context, precedence, authority | Apply meaningful defaults; configure exceptions and competing implementations when real needs arise. Show only relevant scope. |
| Capabilities | Derive from source adapter, implementation contract, semantic grain/operation, and policy; adapter ability alone does not establish a safe aggregation. |
| Preconditions/observations | Concrete actionable validation results, e.g. identity uniqueness check. |
| Approval/publication and evidence | Preserve required distinctions and audit trail; show concise status in ordinary editor. |
| Nested property maps and expression ASTs | Internal details/diagnostics if needed, not the required human authoring format. |

For every editable attribute ask: **Which current behavior, authoring decision, or applicable governance requirement changes when this value changes?** If it can be derived reliably, derive it. If a hypothetical future feature is its only consumer, defer the authoring requirement.

## 6. Grain, identity, DISTINCT, and measures

This is a major correctness requirement, not optional metadata fluff.

- **Grain:** What one published result row represents (license record, current business license, historical version, event, association, aggregate, etc.).
- **Identity:** The field or tuple that identifies a record at that grain, including source/tenant/jurisdiction/version scope where relevant. Confirm it with evidence and validate when dependent operations rely on it.
- **Normalization:** The reviewed source transformation needed when physical rows do not satisfy the declared grain. Identity is a contract; it is not itself a deduplication algorithm.
- **Measure:** What is counted or aggregated at an approved grain. A count of rows, count of business license identities, and count of producers are different measures.

Synthetic example:

| License ID | Producer | State | License number |
|---|---|---|---|
| L1 | P1 | OH | 001 |
| L2 | P1 | OH | 002 |
| L3 | P1 | PA | 003 |

A license list has **3 records**. Displaying only Producer and State still has 3 records, including two identical-looking P1/OH rows. A user requesting **unique Producer/State combinations** gets 2. A user requesting **distinct producers** gets 1. Hiding a column must not silently change these counts.

If a business license is defined by a composite key (illustrative: `(source_system, producer_profile_key, state, license_number)`), record that precise tuple and scope. Do not assume this is the real licensing key.

| Source data condition | Correct treatment |
|---|---|
| Exactly one row per key | Directly expose the resource and validate uniqueness. |
| Identical duplicate rows at the retained projection | Reviewed distinct projection with appropriate lineage. |
| Same key, conflicting status or dates | Define current snapshot vs history. Use an approved temporal/survivor rule with deterministic tie-breaking or expose version-aware identity; do not pick an arbitrary row. |
| Several LOAs/products per license | Separate association/detail grain; qualify base licenses with EXISTS. |
| Incomplete/nullable key | Define allowed missing-key behavior, and constrain identity-dependent operations until resolved. |

For Azure SQL, count a composite identity using a grouped/distinct-key subquery, e.g. (illustrative columns):

```sql
SELECT COUNT_BIG(*) AS business_license_count
FROM (
    SELECT source_system, producer_profile_key, state, license_number
    FROM published_license_rows
    WHERE producer_profile_key = @profile_key
    GROUP BY source_system, producer_profile_key, state, license_number
) AS unique_licenses;
```

This assumes valid key components and the intended filter population. Selecting status or dates requires an additional rule if several rows share the key. Avoid naïve concatenation of key values (collisions, nulls, collations, leading zeros). `COUNT(DISTINCT License_Id)` is not a universal fanout repair; it can hide bad joins or use the wrong identity. Use `COUNT(*)`/`COUNT_BIG(*)` over the correctly normalized grain where appropriate. Decide explicitly whether a filter acts on current versions or existentially on history; filtering before and after survivor selection may differ.

## 7. Relationships and matching: graph-shaped, but not just a graph path

For typical BI joins, choose source/target, field equality pairs, business relationship name/role, expected multiplicity, and row-preservation requirements. More complex matching can be a reviewed query or composed dataset. One relationship may require multiple input datasets and multiple conditions together.

Different relationship uses:

| Use | Meaning |
|---|---|
| Qualification | Keep base rows for which at least one related match exists (semi-join/EXISTS). |
| Anti-qualification | Keep base rows for which no qualifying related match exists (NOT EXISTS). |
| Enrichment | Add a related scalar at the base grain, with an approved preservation rule. Requires safe uniqueness or defined scalar selection. |
| Expansion | Deliberately return related detail rows and expose the resulting grain/multiplicity. |

A join contract must preserve the required predicate and behavior, not merely table connectivity or FK equality. Example: a left enrichment that preserves orders requires `LEFT JOIN`, not `INNER JOIN`; a mandatory technical predicate like `dimension.is_current = 1` often belongs in `ON`. Moving it to `WHERE` removes unmatched rows. A user filter explicitly requesting active customers can legitimately restrict the result. Separate technical match conditions from user-requested population filters. A declared cardinality does not prove uniqueness: validate assumptions and protect dependent operations.

### Three-way example that motivated this requirement

```sql
FROM TABLE_A a
JOIN TABLE_B b ON a.col1 = b.col1
JOIN TABLE_C c ON a.col2 = c.col2 AND b.col3 = c.col3
```

A path A→B→C can miss the A-to-C predicate, and a direct A→C path can miss B. Both C conditions must match the **same C row**. Treat the A–B result as the left input to the next join, or publish a named composed dataset encapsulating the entire query. B remains required even if no B column is selected. A relationship graph can record dependencies; it is not the whole executable plan.

Example: A provides state NY; B provides product Pet; C has `(NY,Pet)`, `(NY,Auto)`, `(CA,Pet)`. Only the first pair qualifies. Dropping either predicate returns an incorrect additional row. A second identical matching C row expands the matched detail unless the approved relationship uses existence semantics. Never infer uniqueness just from a composite match.

### Do we need a graph database?

The semantics are graph-shaped: datasets have fields, related datasets, shared concepts, dependencies and bindings; lineage and domain membership are different edge types. Store stable references in the existing relational catalog/normalized tables or simple structured definitions. Build in-memory graph traversal or an index when useful. Do not assume every edge is an executable join, or choose shortest path without considering semantic role, required dependencies, grain and safety. A dedicated graph database is optional later if measured traversal needs justify it. Do not build a generic graph engine merely to store a small model.

## 8. Value resolution, mappings, business concepts, and identifier defaults

### Canonical-to-literal mappings

For a question such as “licenses with terminated status,” the business value **Terminated** must map to actual source code(s) for that field and source. `T` is an illustration, not a known production code. One canonical value can map to multiple literals if business-approved; use a typed set filter. Source/jurisdiction/effective-date scope is necessary only when the real mapping depends on it. A rule also involving dates or other fields is better implemented as a named predicate or calculation in native code, not as a simple value table.

`resolve_value(field_or_concept, text)` is an API abstraction, **not necessarily vector search**. Use exact code, normalized label, and curated aliases first, then lexical/fuzzy and semantic candidate retrieval/reranking as useful. Retrieve authoritative records and return their actual codes, not invented literals. Exact/lexical matching is important for identifiers and codes. A small static vocabulary can be catalog metadata; large/changeable customer, product or account values can be looked up in authorized source/search indexes. No need to put all values into LLM context.

Ambiguity should return candidates or require a reviewed scoped rule/clarification. An embedding similarity score is not proof of equivalence. Preserve significant format, leading zeros, and field-specific equality. The RegEd codebook below is a relational mapping requiring several columns together, not merely a canonical-value dictionary.

### Business concepts

A business concept captures a reusable meaning, not arbitrary executable logic or a catch-all instruction file. Examples: Producer, Profile key, Active license, Accident and Health, License covers product line. Link the concept to a real field/resource/rule/measure. A locally understood field can simply have a description; create a shared concept when it benefits other datasets/teams. A concept without a reviewed implementation should be shown as unbound rather than guessed at runtime.

### Bare-identifier example: “Fetch me licenses for A2345678”

The user proposed that an unspecified identifier in licensing should default to **holder profile key**. Store this as a small explicit dataset/domain setting pointing to an approved field or lookup route, with a representative example; it is not a global LLM instruction. A business term describes Profile key. The setting determines how to interpret the request.

Proposed precedence: explicit named identifier (e.g. license number) → unambiguous user-selected/conversational reference → applicable dataset/role default → unambiguous domain default → authorized candidate lookup and focused clarification if needed. Show the applied meaning in the result/filter summary. Do not silently switch to license number if the profile-key query returns zero rows. A prefix like `A` may suggest a candidate but does not establish identity or producer type. The existing SQL uses `PRODUCER_USERID_C`; verify that it is the intended profile-key identity, or use an approved crosswalk. Same-looking identifiers in different systems are not proof of equivalence.

## 9. Business domains and bounded retrieval

Domains organize business subject areas, dataset membership, ownership and initial search scope, e.g. Producer Licensing and Contracting. Domain routing prevents an agent from receiving thousands of irrelevant tables/fields. It is not an access-control boundary, and it must not prevent retrieving valid cross-domain dependencies.

Runtime pattern:

1. Determine authorized candidate domains using UI/conversation context and the question.
2. Retrieve a small set of candidate datasets, business concepts, fields, relationships and verified examples (hybrid lexical/vector if useful).
3. Select the meaning and load authoritative definitions plus mandatory dependencies by stable ID. Required dependencies are not subject to a top-k search cutoff.
4. Resolve actual values and scoped identifier defaults; clarify material ambiguity.
5. Validate the typed plan and execute using the published implementation.

For “licenses with Pet contracts,” the initial retrieval may need both Licensing and Contracting. Shared fields, value definitions, identity crosswalks, relationship prerequisites can be reached across domains if authorized. Broaden the allowed scope or ask a focused question if routing fails. Canonical catalog data is authoritative; vector/lexical indexes, graph projections, cached context and embedding representations are rebuildable derived artifacts keyed to published definitions. Changing the embedding provider should not require rewriting the business model.

## 10. Column selection, result shape, and spreadsheet-like UI

**Choose result grain first, then visible projection.** Do not mark a field as globally mandatory for every query regardless of grain. Use curated ordered defaults for a given dataset or named business result view. The user saying “all matching records” asks for rows, not necessarily all columns. “All fields” explicitly expands the authorized selectable field set.

| Request / grid action | Required behavior |
|---|---|
| List matching licenses (no projection specified) | Approved default fields, at license grain. |
| Show license number and state | Explicit projection in that order; no silent extra defaults. |
| Also include status | Add field to current query state without dropping its filters or grain. |
| Hide/reorder/resize | Presentation only, preserve records and multiplicity. |
| Filter/sort | Apply to full authorized result at the right semantic stage, before pagination; show hidden active filters. |
| Count licenses by state | State grouping + approved count; offer detail drill-down. |
| Add Contract ID or other one-to-many field | Offer related detail/collection or explicit expansion with the new grain. Do not silently multiply records. |
| Show unique combinations | Separate operation with explicitly selected tuple, clear label and resulting grain. |
| One current record per license | Use declared identity and approved current-version/survivor rule. |
| Export | Preserve selected fields/order, filters, grain, access and distinctness; distinguish current page and full result. |

Keep internal dependencies (join keys, fields for filtering/grouping, authorization, pagination) separate from visible fields. They do not automatically belong in returned API payloads, exports or model context. A column from a table may be unnecessary in SELECT while its join predicates remain essential. The distinction also protects data minimization.

For unique Producer/State pairs, store the pair independently of visible columns. Hiding State keeps two rows in the synthetic example; explicitly changing to unique Producer yields one. Hidden original license IDs must not become part of the DISTINCT tuple. Sort/paginate the derived result using its own grain or result handle. Generic “Drop duplicates” is too ambiguous. Both chat requests and grid actions should edit the same typed semantic query state; avoid a UI that filters only its currently loaded page or loses filters when a user asks a follow-up question.

## 11. Concrete licensing slice: actual SQL evidence

User-provided example: **“Get licenses for producer A9906586 and Ohio State and accident and health product line.”** Source values shown in SQL: `A9906586`, `OH`, `AH`. The query does **not** request active status or a null termination date; do not add them automatically.

Tables/fields visible in the supplied SQL screenshots:

| Source | Known field roles |
|---|---|
| `dbo.PRODUCER_LICENSES` | `PRODUCER_USERID_C` holder identifier; `LIC_JURIS_ID_C` jurisdiction; `AGENT_AGENCY_LIC_ID_C` link to license LOA. |
| `dbo.PRODUCER_LOA` | `AGENT_AGENCY_LIC_ID_C` license link; `PROMPT_BUS_CODE` LOA code. |
| `dbo.RegEd_LOA_Codes_Licenses` | `RegEd_LOA_Codes`, `[State]`, `Producer_Type`, `ProductLine`. |
| `dbo.PRODUCER_KEY` | `PRODUCER_USERID_C`, `PRODUCER_IND_ID` (classification code). |

Business relationship **License covers product line**: a license qualifies when at least one LOA recorded against that specific license maps to the requested product line for its own jurisdiction and applicable producer type. A license-list result should preserve each qualifying base license record once. Another license for the same producer cannot qualify merely because the producer has a qualifying LOA on a different license.

One RegEd mapping row must satisfy all of:

- `PRODUCER_LOA.PROMPT_BUS_CODE = RegEd_LOA_Codes_Licenses.RegEd_LOA_Codes`;
- license `LIC_JURIS_ID_C = mapping.[State]`;
- applicable producer type = `mapping.Producer_Type`;
- `mapping.ProductLine =` resolved line code (AH here).

The LOA must also match `AGENT_AGENCY_LIC_ID_C` from the **same license**. Verify the key's real uniqueness/scope before relying on it as a business identity.

### Four SQL variants and why equivalence matters

The supplied snapshots illustrated these ways to write the query. All may agree for the specified producer but are not universally equivalent:

| Variant | Classification and join behavior |
|---|---|
| 1 | Join licenses to LOA, left join RegEd on code/state. In WHERE compare RegEd producer type to `CASE WHEN EXISTS(1001 key) THEN 'Agent' ELSE 'Agency' END`. Missing/unrecognized key defaults to Agency. |
| 2 | Same CASE EXISTS comparison moved into RegEd ON. `WHERE ProductLine IN ('AH')` null-rejects the outer join, so matches are equivalent to #1 for this filtered request. Not necessarily equivalent for a request to retain unmapped licenses. |
| 3 | Inner join `PRODUCER_KEY` to licenses; match RegEd type to `CASE WHEN d.PRODUCER_IND_ID='1001' THEN 'Agent' WHEN ...='1002' THEN 'Agency' END`. No matching key eliminates the license; unknown code cannot match; multiple keys can multiply rows. |
| 4 | Prefilter licenses by producer/state in a derived table, then use the #3 per-key-row classification. Omits key-table columns from output; does not remove duplicates. Writing the filters earlier does not prove a performance advantage. |

Earlier illustrative comparison, assuming one license, one LOA, one matching RegEd entry per producer type:

| Producer key rows | Variants 1–2 | Variants 3–4 |
|---|---|---|
| one 1001 | one Agent match | one Agent match |
| one 1002 | one Agency match | one Agency match |
| missing / unrecognized | one Agency match | no match |
| both 1001 and 1002 | Agent match | both types can match |
| duplicate 1001 | one Agent match | repeated matches |

**Latest evidence supersedes the earlier fallback proposal:** The November 18 catalog screenshot shows a published field `Holder producer type` whose definition records steward confirmation dated 2026-11-17 that every holder has exactly one qualifying `1001` or `1002` key row. The published rule is ordered: if `1001` exists → **Individual**; else if `1002` exists → **Agency**; else → **NULL** (no qualifying key). This is a steward-confirmed assertion in the UI, not independent production profiling. Retain the exactly-one assertion as a data-quality check with its scope verified. If both occur, the ordered classifier chooses Individual and the check reports a violation; do not silently redefine the contract. A missing/unknown classification is not implicitly Agency. The alternative row-wise draft need not be a separate published field.

The original RegEd SQL compares literal `Agent`, while the business classification uses `Individual`. Verify and encode this crosswalk explicitly, preserving canonical vs source values. The following is a reference SQL shape for the strict ordered rule and the requested license-grain list, **assuming the Individual→Agent crosswalk and source keys are approved**. Actual published output columns and physical implementation need to be adapted to the repository; this is not production-tested SQL.

```sql
WITH license_classified AS (
    SELECT l.AGENT_AGENCY_LIC_ID_C,
           l.PRODUCER_USERID_C,
           l.LIC_JURIS_ID_C,
           CASE
             WHEN EXISTS (
                 SELECT 1 FROM dbo.PRODUCER_KEY pk
                 WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C
                   AND pk.PRODUCER_IND_ID = '1001'
             ) THEN 'Agent' -- RegEd source literal; canonical label Individual
             WHEN EXISTS (
                 SELECT 1 FROM dbo.PRODUCER_KEY pk
                 WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C
                   AND pk.PRODUCER_IND_ID = '1002'
             ) THEN 'Agency'
             ELSE NULL
           END AS reged_producer_type
    FROM dbo.PRODUCER_LICENSES l
    WHERE l.PRODUCER_USERID_C = @producer_user_id
      AND l.LIC_JURIS_ID_C = @jurisdiction
)
SELECT l.AGENT_AGENCY_LIC_ID_C,
       l.PRODUCER_USERID_C,
       l.LIC_JURIS_ID_C
FROM license_classified l
WHERE EXISTS (
    SELECT 1
    FROM dbo.PRODUCER_LOA loa
    JOIN dbo.RegEd_LOA_Codes_Licenses m
      ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE
     AND m.[State] = l.LIC_JURIS_ID_C
     AND m.Producer_Type = l.reged_producer_type
    WHERE loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
      AND m.ProductLine = @product_line
);
```

This intentionally returns qualifying base rows, not every matching LOA/RegEd combination as in the screenshot queries. It does not deduplicate duplicate base rows; normalize the base dataset if the declared grain requires it. The reviewed classifier and exact-one-key assertion should live in one place, not be pasted into every query. If an invalid classification occurs, the data-quality/publication/execution policy must decide whether to flag partial coverage or reject the affected operation; do not claim complete answers when the assumption fails.

Recommended published resources: **Licenses** (base license record, holder type and approved fields) and, if useful, **License product lines** (license-key/product-line associations plus optional evidence detail). The second encapsulates the complex mapping in normal SQL. Qualification uses EXISTS over the relationship; a drill-down can show supporting LOA/RegEd rows. This supports other producer/state/line values without a separate query for each combination.

## 12. Earlier licensing, contracts and appointments scenarios

Earlier in the conversation the user supplied simplified schemas (distinct from the later physical SQL example):

```text
Producer_Licenses      Producer_Key, License_Id, License_Number, State,
                       Status, Termination_Date
Producer_Appointments  Producer_Key, Appointment_Id, State, Status,
                       Termination_Date
Agent_Contracts        Producer_Key, Contract_Id, Contract_Type, Status,
                       Product_Category
Agency_Contracts       Producer_Key, Contract_Id, Contract_Type, Status,
                       Product_Category
```

Questions:

- “Fetch all individual records with no term date for Pet product category. For those records I need all active licenses.”
- “What is the count of all license records that are active and have Pet contracts?”
- “What is the count of all appointment records that are active and have Pet contracts?”

For the counts, the proposed interpretation is **active license (or appointment) records whose producer has at least one in-scope Pet contract**, subject to approved identity and relationship scope. If a producer has 3 qualifying licenses and 4 qualifying contracts, an ordinary join yields 12 rows but the intended license count is 3. Use existence qualification and count the approved base grain, not blind join-and-count or DISTINCT as a bandage. Appointment counts have appointment grain independently.

The detail question needs the parent population and term-date owner resolved first. Then retrieve all active related licenses at the intended child grain; clarify whether parents with no licenses must appear. Do not invent a producer master or infer individual status from the existence of an agent contract. The simplified schemas alone do not establish what “individual” means, which term date is intended, exact active predicates, whether contracts must be active, whether agent and agency populations combine, shared Producer_Key namespace, source key uniqueness, product category literal/hierarchy, temporal/jurisdiction conditions, or required output shape. “All” requires honest coverage and pagination. These business decisions remain open except where later source evidence specifically resolves them; the later producer-type screenshot concerns the LOA mapping context, not every possible active/contract definition.

## 13. Multiple valid implementations: correctness first, convenience second, measured performance third

The agent should retrieve the named business relationship or dataset and its approved implementation, not reinvent SQL each time. Several SQL formulations can serve one contract **only when** their business meaning, eligible population, grain, multiplicity, null and temporal behavior, required inputs/outputs, access and freshness are compatible.

1. Certify semantics with examples and counterexamples. Compare identities and duplicate multiplicities at the intended result grain, not just a few sample counts. Determine how missing/mixed producer keys, missing mappings, and multiple matches behave.
2. Favor one readable implementation that meets current needs. Native SQL views/queries and named relationships make retrieval simpler. Store verified question→plan/SQL pairs as regression evidence rather than copying many similar SQL variants into context.
3. If multiple eligible implementations become useful (e.g. materialized license-product-line associations), use deterministic eligibility and selection based on source coverage, permissions, required freshness, capabilities, and measured workload. A different business meaning is a distinct contract, not a performance alternative.
4. Benchmark representative parameter values, sparse and high-match cases, same projection and authorization, actual execution plans, logical reads, CPU, elapsed time and Query Store data in Azure SQL. No syntax-only conclusion that derived-table prefiltering is faster or EXISTS always faster. Do not choose a faster but semantically wrong query.

A simple reviewed query or view is a strong V1 default. Keep the business ID stable if you later optimize the implementation. Use tests and explicit publication/version changes when the meaning itself changes.

## 14. Runtime: what the agent does versus what deterministic code does

```text
User question / grid state
       ↓
Agent: identify intent, domains, candidate concepts and result grain
       ↓
Resolver: retrieve candidates, load reviewed definitions/dependencies by ID
       ↓
Agent: propose field IDs, filters/values, relationship use, measures, output
       ↓
Server: validate scope, authorization, mapping, grain, supported operations
       ↓
Compiler / implementation router: invoke approved native implementation,
                                  bind values, compose safe operations
       ↓
Source adapter / execution gateway: authorized, read-only, bounded execution
       ↓
Result + evidence + coverage → UI / agent summary
```

The LLM interprets natural language, chooses plausible semantic resources, proposes typed operations, and asks a targeted question when business intent is ambiguous. It should not decide hidden join types, invent field IDs or codes, improvise classification policies, override authorization, or decide that a physically executable query is semantically correct. Prefer typed plans referencing approved IDs, not untrusted arbitrary SQL. For simple data requests, a small internal operator set is enough: select/project, filter, exists/not_exists, supported enrich/expand, count/group, sort/page/export, evidence drill-down. The internal interface can be an ordinary typed API/JSON model. Do not require teams to write it as a proprietary declarative language.

Deterministic services validate identifiers, fields, value mappings, operation capabilities, dependencies, source eligibility, grain, join/qualification semantics, permissions, and resource limits. They compile supported query parts or call registered implementations. For SQL, check reviewed read-only queries and generated statements as appropriate, use parameterized inputs, source-enforced security and least privilege; AST validation is defense in depth, not a proof of all semantics or a substitute for database permissions. Reject or clarify unsupported operations. Do not automatically fall back to unconstrained NL→SQL when a binding is missing.

**Orchestration:** LangGraph may be useful for complex stateful workflows, branching, human clarification/approval and observability. It is not a foundation or mandatory for V1. Use the simplest application workflow/state machine that handles actual needs. Keep plan, adapters, catalog and tests independent of orchestration and LLM frameworks. Agent Skills can package procedural guidance and examples; MCP can expose governed tools if useful; neither is the semantic source of truth or security boundary.

### 14.1 Implemented model-provider integration

The Intelligence Hub workspace targets Python 3.13 or newer. The catalog
application selects concrete providers through installed entry points, while
the semantic library uses `ihub_core.ChatModel` and `ChatRequest` for
provider-neutral generation. The `chat` protocol and telemetry operation name
apply across the supported model APIs.

| Model selector | Generation API | Configuration |
| --- | --- | --- |
| `openai:<model>` | OpenAI Responses, `POST /responses` | `OPENAI_BASE_URL`, `OPENAI_API_KEY` |
| `anthropic:<model>` | Anthropic Messages, `POST /messages` | `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` |
| `metiq:<model>` | MetIQ `chat` use case with tools, JSON output and system prompts emulated in the prompt | Company settings in the MetIQ guide |

For OpenAI generation, select `IHUB_CHAT_MODEL=openai:<model>`. OpenAI's
API root defaults to `https://api.openai.com/v1`. A custom root includes its
version prefix and must serve the selected API. Historical `LLM_MODEL` plus
`LLM_BASE_URL` settings select the same Responses provider. Embeddings have
a separate selector, `IHUB_EMBEDDING_MODEL`, and the OpenAI embedder uses
`POST /embeddings`. [Application settings and precedence](../apps/catalog/README.md#model-selection-and-startup)

Responses uses application-owned history with `store: false` and requests
encrypted reasoning. During an assistant request, keep returned `Message`
objects intact. Their namespaced `provider_data` carries complete output
items for replay in order, including reasoning, message phases and function
calls. Function results use the originating `call_id`. The context budget and
opt-in telemetry content capture include provider data. Later UI requests
supply text history and assemble fresh catalog context. The JSON planner uses
Responses `text.format`, and function definitions retain the existing optional
tool schemas through `strict: false`. [Provider wire and continuation contract](../packages/ihub-providers/README.md)

Provider verification uses local HTTP fixtures. The catalog integration tests
exercise the real assistant tool loop and JSON planner through Responses.
One live OpenAI Responses assistant turn also exercised workbench context,
function calling and continuation with the tool result.
[Verification record](workspace.md#check-a-change). MetIQ chat emulates tools,
JSON output and system prompts in the prompt text.
[MetIQ configuration and validation](../packages/ihub-metiq/README.md)

## 15. Generalize beyond SQL without pretending every resource is relational

The stable abstraction is a **published resource with business meaning, an implementation binding, typed input/output contract, available capabilities, and evidence behavior**. The dataset/field/relationship UX is for structured resources. A document collection has different native capabilities, such as lexical/semantic search, metadata filters, passage retrieval and citations. An API may have declared request parameters and response schema. NoSQL sources or file systems may not support arbitrary joins or aggregation.

Example future request: “Which producers with active Pet contracts had licensing problems mentioned in compliance documents in the last six months?” A plan may query structured contracts, retrieve authorized document passages, resolve producer references with an approved identity crosswalk, combine evidence, and summarize. It cannot claim exhaustive structured counts from approximate top-k document retrieval. Record source/version, relevant row/record or passage references, freshness, filters, completeness, limits, and uncertainties. Permission enforcement must apply to retrieval/indexes and execution, not merely presentation. Cross-source composition is a distinct capability; validate identity, compatible access, temporal consistency, and coverage before doing it. Do not build universal federation to support the first licensing slice.

## 16. Onboarding, publication, and migration

**Expected author workflow**: Connect → Preview → Describe → Verify → Publish.

Connect an approved source; choose table/view/query/file collection; preview bounded results and discovered schema; confirm population, row meaning and identity; describe fields in a grid, add relationships/value maps and default display; verify representative cases with business owner; publish a versioned resource. An agent may draft labels/descriptions, but it cannot certify uncertain grain/cardinality/business definitions. Errors should point to a concrete field, rule, source query, or failing test. Retain Technical Catalog and JSON/lineage inspection as debugging views, not the main authoring experience.

Ordinary dataset editor: Overview (meaning, population, record, owner), Fields (meaning, mapping/calculation, type, defaults), Relationships and values (readable rules, joins, mappings), Checks and publication (examples, validation, release history). Detailed screens, the shared change-set/proposal pipeline, YAML/JSON round-trip, reference query extraction, the modeling assistant, and the correction/memory loop are specified in [semantic_catalog_ui_and_authoring_design.md](semantic_catalog_ui_and_authoring_design.md). An engineer and business owner should be able to maintain a dataset without learning internal object names. Provide safe mechanisms for a team to use its own source access, with role-based authoring/publishing permissions, audit and rollback. Use the existing release/change-set mechanism where practical.

Migration of current app:

- Inspect the actual repository, existing catalog types/storage, change sets, index/retrieval consumers, planner/compiler, adapters, UI, tests, and normal entry points. We have screenshots but have not established the implementation dependencies here.
- Audit each object/attribute by its actual consumers and whether it is authoritative, derived, inherited, optional, or redundant. Consolidate editable definitions before removing internal machinery. Preserve stable IDs and existing references where useful; avoid unnecessary migrations just to change authoring UI.
- Make SQL view/query registration first-class and migrate the producer classifier plus license-product-line match into readable reviewed implementations. Keep equivalent old behavior under tests; document approved differences rather than blindly preserving mistakes. Remove or retire duplicate draft paths after consumer checks.
- Generate runtime metadata and indexes from one authoritative definition; keep clear published/draft boundaries, revisions and validation checks. Dependency graphs aid impact analysis; don't require a separately managed object for every local mapping.
- Measure adoption: can a developer unfamiliar with the platform publish a dataset, add a direct field, change a mapping, and diagnose a wrong result with familiar tools and a small amount of training? Track authoring time/steps, duplicated edits, failed publications, correctness and maintainability.

## 17. V1 vs future development

**V1 foundations worth establishing now:** Three responsibility zones; stable IDs; explicit source bindings; coherent dataset editor; native implementation registration; fields, mappings, grain/identity, named relationship uses and optional measures; small typed query/response contract; governed published definitions; bounded authorization and execution; tests; source adapter and derived-index boundaries. Start with a single structured licensing slice through the real app. Use existing infrastructure where possible.

**Implement only when justified:** Shared terms/mappings and cross-domain routing where actual questions need them; improved hybrid retrieval; additional adapters; temporal variants; source-selection among genuinely competing implementations; document evidence; limited cross-source joins; materialized performance optimizations. Design inexpensive extension seams now, not every future subsystem.

**Defer unless demonstrated demand:** Graph database, custom universal expression interpreter/DSL, general ontology reasoning, generalized federation, sophisticated rule builder, large workflow orchestration engine, elaborate binding-context configuration for every dataset, per-predicate management screens, write/action workflows. No requirement to add LangGraph, MCP, Agent Skills or a new infrastructure service solely to make the architecture look extensible.

Change scenarios to test the boundaries: move a physical source without changing the business concept; add another source implementation with different coverage; update Active License meaning with new revision and tests; replace retrieval/model/orchestration providers; add a document source with evidence capabilities; add NoSQL without falsely advertising relational joins; materialize a query without changing its semantics; tighten source permissions. For each identify what changes, what stays stable and unavoidable migration. “Future-proof” is not a promise that source-specific code will never need rewriting.

## 18. Acceptance tests for the first implementation slice

| Test | Expected result |
|---|---|
| Three-way A/B/C matching | Only a C row meeting both required predicates qualifies; omission of either fails a fixture test. Prerequisites remain when hidden in projection. |
| One producer, two Ohio licenses, only one AH; Pennsylvania AH license | Ohio AH list includes the correct Ohio license only. No cross-license LOA association. |
| Correct code/state/type/line appear in different mapping rows | No match until one mapping row satisfies them together. |
| Multiple qualifying LOAs or contracts | Base license/appointment list and counts do not fan out; detail can expand. Three licenses and four contracts count as three licenses. |
| Producer-key 1001, 1002, missing, both, duplicates | Strict ordered classification and exactly-one-key assertion behave independently and as reviewed; canonical Individual vs literal Agent handled. |
| Missing mapping / left join | The approved preserving operation retains base records; an explicitly qualifying filter restricts records. Required technical predicates remain in the appropriate stage. |
| Composite identity conflicts/history/nulls | No arbitrary survivor. Validate identity scope and select approved normalization or expose history. |
| Three license rows, two producer/state pairs, one producer | Display changes do not alter grain; explicit distinct tuple produces two; producer count one; hiding a column does not redefine DISTINCT. |
| A2345678 bare identifier | Approved profile-key default applied and displayed; explicit license number overrides; zero result does not trigger hidden fallback; unresolved ambiguity prompts clarification. |
| Terminated status | Resolve approved field/source codes; unrelated codebook entries have no effect. |
| Licensing + Contracting question | Authorized domain routing retrieves both as needed; exact dependency expansion retains required definitions without global prompt bloat. |
| Explicit/additive projection, filter, sort, paging/export | Consistent query state; no hidden predicate loss, no page-local filtering, no accidental disclosure, no surprise fanout. |
| Invalid/unauthorized resource, plan, or source input | Reject or request clarification; no invented data, uncontrolled execution or silent fallback. |
| Authoring change | One authoritative edit changes a field mapping/rule, required tests and published retrieval context update, and the previous version can be inspected. |

Tests should cover correctness of actual business answers, not just successful SQL execution. Compare results including multiplicity, enforce authorization and resource budgets, and report data coverage/limitations. Use synthetic fixtures when production access is not available, and clearly label observed versus untested outcomes. Earlier assistant responses discussed/exercised illustrative fixtures; do not treat them as production execution or validation.

## 19. Existing products that informed the approach

These are references from our earlier discussion, not a fresh market assessment or a requirement to copy an existing product wholesale. Verify current documentation before making version-specific implementation decisions.

| Product / pattern | What we wanted to borrow |
|---|---|
| [Agent Skills specification](https://agentskills.io/specification) | Progressive disclosure for procedural context, not canonical semantics or join enforcement. |
| [Looker joins](https://docs.cloud.google.com/looker/docs/working-with-joins), [sql_on](https://docs.cloud.google.com/looker/docs/reference/param-explore-join-sql-on), [required_joins](https://docs.cloud.google.com/looker/docs/reference/param-explore-join-required-joins) | Explicit predicates, join type/cardinality, dependency tracking for previously joined inputs, BI-style authoring. |
| [Looker field SQL](https://docs.cloud.google.com/looker/docs/reference/param-field-sql), [maintainable LookML](https://docs.cloud.google.com/looker/docs/best-practices/how-to-write-sustainable-maintainable-lookml), [drill fields](https://docs.cloud.google.com/looker/docs/reference/param-view-drill-fields) | Familiar SQL expressions near field definitions; reuse when helpful; curated drill-downs for aggregates. |
| [Cube model](https://docs.cube.dev/reference/data-modeling/cube), [views](https://docs.cube.dev/reference/data-modeling/view) | Cohesive dataset-like modeling unit and curated exposure of fields/joins. |
| [Snowflake Semantic Views](https://docs.snowflake.com/en/user-guide/views-semantic/overview), [inline views](https://docs.snowflake.com/en/user-guide/views-semantic/inline-view), [verified query repository](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/verified-query-repository) | Explicit logical facts/dimensions/relationships/metrics; complex SQL behind logical inputs; verified examples. |
| [Databricks metric-view joins](https://docs.databricks.com/gcp/en/uc-semantics/metric-views/joins), [dbt MetricFlow](https://docs.getdbt.com/docs/build/about-metricflow) | Semantic relationship and grain-aware analytics, measures/entities/dimensions. |
| [Microsoft Purview](https://learn.microsoft.com/en-us/purview/data-governance-glossary), [Fabric Data Agents and Ontology](https://learn.microsoft.com/en-us/fabric/data-science/data-agent-ontology-sources), [Palantir ontology](https://www.palantir.com/docs/foundry/ontology/overview) | Discoverable metadata graph, independent business concepts/properties/relationships and resource bindings, source-aware agent access. |
| [Power Apps views](https://learn.microsoft.com/en-us/power-apps/maker/model-driven-apps/create-edit-views), [Power Query duplicate handling](https://learn.microsoft.com/en-us/power-query/working-with-duplicates) | Curated display columns/filtering and explicit definition of duplicate combinations. |
| [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology), Apache Ossie YAML | Automated drafting of terms, mappings, joins and SQL metrics from metadata and query history; certification; correction learning; portable model exchange. Candidate bootstrap/proposal source via an Ossie import adapter, not the source of truth (see companion UI design doc, Section 9). |
| [Azure SQL execution plans](https://learn.microsoft.com/en-us/sql/relational-databases/performance/execution-plans/), [Query Store](https://learn.microsoft.com/en-us/sql/relational-databases/performance/query-store-usage-scenarios?view=azuresqldb-current), [COUNT](https://learn.microsoft.com/en-us/sql/t-sql/functions/count-transact-sql?view=sql-server-ver17) | Measure actual performance; use dialect-appropriate grain/identity counts. |

The common lesson is to borrow familiar authoring idioms and tested correctness patterns, not accumulate all the features of all these products. Our needs are cross-source agent access and reliable business answers; the initial team and scope are much smaller than those of mature enterprise platforms.

## 20. Decision status and remaining questions

**Current direction:** Three layers retained; simplified dataset-centered authoring; seven concepts plus optional measures; native SQL for complex transformations; stable semantic IDs and internal typed plans; approved grain/identity and relationship behavior; explicit controlled values and scoped identifier defaults; bounded domain retrieval; derived metadata; governance and extensibility via small contracts. The goal is adoption and correctness rather than a custom ontology language.

**Evidence already supplied:** Four query screenshots; app screenshots showing an overgrown binding/expression representation; the published Holder producer type definition reporting the November 17 steward assertion. Actual source mapping names for the LOA query are recorded above. No production execution plan or repository implementation has been verified in this handoff.

**Still to settle before production:**

- What are the true license and appointment record/business identities, including historical versions and source namespace? Does `AGENT_AGENCY_LIC_ID_C` uniquely identify the intended license in its real scope?
- What is the exact physical mapping of profile key versus `PRODUCER_USERID_C`? Is the default approved across all licensing contexts, or only a subset?
- Is the exactly-one 1001/1002 assertion valid over the actual authorized population and time scope? How should validation failures affect completeness/execution? Is Individual→Agent the precise RegEd crosswalk?
- What are the real canonical status codes, active definitions, Pet code/category, contract population/termination rules and valid producer associations? Which details require business-owner decisions?
- Which current metadata/DSL consumers exist in the repo, and which can be removed or retained as generated internal details? Which native registration and security mechanisms already exist?
- Which features are genuinely needed for the next pilot team? What query workload, performance targets and governance rules apply? (Source scale is settled: [Designing for production scale](scale.md) commits to 10,000 tables, 150,000 columns and a 500-dataset catalog.)
- UI and authoring decisions (see [semantic_catalog_ui_and_authoring_design.md](semantic_catalog_ui_and_authoring_design.md) Section 10): per-aspect vs. per-element certification; runtime treatment of uncertified elements; who may publish low-risk changes; YAML/Git conflict policy; how much answer trace to show non-technical users.

**Recommended next step:** Review the actual codebase against this design, simplify one end-to-end licensing slice rather than replatform the entire catalog, and use the acceptance tests above to protect behavior. Demonstrate onboarding a dataset, the A9906586/OH/AH request, the A2345678 default-identifier request, grain/distinctness and spreadsheet-style projection. Then let pilot usage determine the next features. Ask focused questions for genuine unresolved business meanings; do not invent answers to unblock implementation.

---

### Handoff provenance

Consolidated from the Agentic_App conversation, including the September NL→SQL / Agent Skills and licensing questions; the November three-layer architecture, multi-table relationship, projection, actual SQL and simplification discussions; and the latest November BI-style authoring proposal. The earlier `agentic_semantic_platform_architecture_prompt.md` and latest `intuitive_semantic_catalog_coding_prompt.md` were available for inspection during this consolidation. The earlier prompt is background, not the current required schema. The prior detailed licensing coding prompt and original workbook are not reproduced here; relevant facts visible in the conversation are incorporated. This summary is intentionally self-contained so a new session need not open those artifacts or the original screenshots. Real identifiers in the example were provided in the conversation; use this handoff only within the appropriate company-approved environment.
