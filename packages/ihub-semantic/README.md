# ihub-semantic

The semantic catalog owns the catalog schema, authoring workflow, SQL compilation,
source adapters and modeling workflow evaluation. Install the `azure-sql` extra
to connect to SQL Server using ODBC and Entra authentication. The catalog app
selects that extra as a required dependency because its default source is
Azure SQL. Other library consumers can use SQLite with the base installation.

A `Model` represents one published version or draft. Editors submit proposals to
`store.py`. Validation and review precede publication. The planner produces a
typed plan and the compiler resolves its dataset, field and relationship references.
`runtime.py` executes that SQL through the selected source and records a trace.

The public ClinVar snapshot and the modeling evaluation cases ship inside the wheel.
The source databases, catalog history and credentials belong to the deployment.
See the repository README for profile setup and the end-to-end walkthrough.

## Embedding the catalog in another application

The domain imports model and vector contracts from `ihub_core` and ranking
from `ihub_retrieval`. It reads deployment paths and the historical
`CATALOG_*` settings in `config.py`. Select those settings before importing
catalog persistence modules. Importing `ihub_core` or a provider codec has
no catalog configuration side effects.

Use `with ai.use(ai.Services(chat=model, embedder=encoder, store=vectors)):`
around a request or test to supply implementations. Nested contexts restore
the previous services on exit. The assistant enters its native tool loop when
the model supports tools. The planner requests a JSON object, validates it
against the typed plan, then checks it with the catalog compiler. Provider
errors retain the existing assistant error response and rule-based planner
fallback. Human review and the proposal pipeline apply to every model.

The catalog application selects OpenAI Responses with `IHUB_CHAT_MODEL=openai:<model>`.
Historical `LLM_MODEL` plus `LLM_BASE_URL` settings also select Responses.
The provider implements the neutral `ChatModel` contract. The assistant keeps each
returned message intact during its tool loop, including opaque `provider_data`
needed for reasoning continuation. The context budget includes that data.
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
