# Knowledge Studio

## Repository assessment and delivery plan

The React/Vite catalog uses hash routes, a shared CatalogProvider, plain CSS,
a contextual assistant, and React Flow for dataset neighborhoods. The query
workbench saves one editor in browser storage. Its extraction options, source
onboarding, YAML imports and manual edits already share catalog proposals.
Keep those entry points and add a batch workspace alongside them.

FastAPI selects the source and AI services for one profile. SQLite stores
published elements, element history, optimistic proposal diffs, owner questions
and change sets. SQLAlchemy provides bounded source reads under the configured
database principal. SQLGlot 30.34 is locked. The existing extractor describes
selected SQL patterns for interactive editing and can run source profiles. Its
flat display findings cannot serve as a lossless nested query representation.
The existing compiler supports dataset plans, related-record qualification and
expansion. Its aggregation contract does not express a distinct tuple with a
raw source status. The binary dataset relationship cannot encode a lookup that
needs fields from three preceding inputs.

1. Extend the existing catalog schema with versioned query implementations,
   reusable executable rules and business concepts. Preserve historical
   reference queries, their identifiers and the existing dataset-plan compiler.
2. Bind SQL scopes against discovered source metadata. Build reviewed contracts
   for tuple counts, existence predicates, mappings and contextual detail
   joins. Keep the original artifact and explicit coverage diagnostics.
3. Add a persisted, bounded workflow over the existing change-set store. Keep
   checkpoints, evidence, validation and approvals separate from published
   elements. Use injected, schema-checked inference with no source tools.
   Compare whole bounded results on one read snapshot.
4. Integrate scoped runtime retrieval, FastAPI actions and a five-stage Studio
   with links to the existing sources, model, verification and history pages.
5. Exercise both supplied SQL shapes and the publication lifecycle with
   synthetic sources, then run the workspace and browser checks.

The existing workbench and answering assistant use provider-neutral synchronous
calls. There is no installed workflow framework. A database-backed state
machine allows checkpoints and proposal writes to share the same SQLite
transaction and avoids another worker service. Per-query inference can run
outside catalog write transactions. Existing telemetry sinks accept neutral
call records. The vector index is derived on retrieval from the visible model.

The deployment profile is the workspace and source authorization boundary.
The application currently trusts persona headers and has one source per
profile. A trusted identity gateway and isolated deployment/database principal
per tenant are necessary for an enterprise installation. Domain selection
organizes a workspace and does not authorize access to a different tenant.
The design handoffs describe additional adapters and policy integrations.
This implementation keeps the existing adapter, provider and planner boundaries.
