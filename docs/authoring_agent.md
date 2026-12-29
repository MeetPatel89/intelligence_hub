# How the catalog authoring agent works

The **authoring agent** is the modeling assistant in the catalog’s side panel. Its entry point is
`POST /api/assistant`, which calls `ihub_semantic.assistant.chat`. An editor can ask what a field
means, investigate a source table, draft a catalog change or send a question to the person who owns
a definition. The **answering flow** starts at `POST /api/ask` and uses catalog definitions to
answer a business question. The two meet when the authoring assistant tries a question against a
draft, or when someone reports an answer that needs a catalog fix.
[API entry points](../apps/catalog/src/catalog_api/app.py) ·
[Assistant turn](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L394)

A **turn** is one HTTP request and may contain several model and tool calls. A **proposal** records
a change to a catalog object, its evidence and its review status. A **change set** groups proposals
into a draft that an editor can inspect and test. The assistant can save a proposal halfway through
a turn. Acceptance, certification and publication are separate human actions.
[Draft and review operations](../packages/ihub-semantic/src/ihub_semantic/store.py)

## How a turn starts

The panel sends `messages`, the current `selection` and the active `cs_id`. Client-supplied messages
must have a `user` or `assistant` role and text content. A selection can be as precise as
`{"kind":"dataset","id":"licenses","sub":"fields/status","domain":"producer_licensing"}`. In
Knowledge Studio, the panel can also attach the current SQL, dialect and business question as
`workbench`. The API resolves the user and role. Business owners, developers and reviewers can use
the assistant. The panel keeps its conversation when an editor navigates or closes it. Reloading or
switching personas starts a fresh conversation. The panel sends each new message alone, with the
conversation's `session` and the message's `turn`; the server keeps the turns and reads the message with
the ones before it ([Conversations](../apps/catalog/README.md#conversations)).
[Panel and request construction](../apps/catalog/ui/src/panels.tsx#L63) ·
[Identity and editor guard](../apps/catalog/src/catalog_api/auth.py)

`chat` loads the published catalog when `cs_id` is absent. With a change set it starts from the
current published model and applies that set’s proposals in sequence, including pending and accepted
changes. It skips rejected proposals and those marked as conflicts. This is how an editor can
discuss a field that exists only in their draft. The app injects its configured chat model, embedder
and vector store. The semantic library checks the chat model’s capabilities to choose an execution
path. [Draft model](../packages/ihub-semantic/src/ihub_semantic/store.py#L289) ·
[Application service wiring](../apps/catalog/src/catalog_api/wiring.py#L18)

```mermaid
flowchart TD
    accTitle: How the assistant selects an execution path
    accDescr: A correction uses deterministic triage. Other turns use the model loop when the chat model supports tools and the offline handler otherwise.
    turn["assistant.chat gathers context"] --> fix{"Fix a correction?"}
    fix -->|Yes| triage["draft_fix inspects the reported answer"]
    fix -->|No| cap{"Model supports tools?"}
    cap -->|Yes| model["Model chooses a tool or replies"]
    cap -->|No| offline["Python handles a recognized command"]
```

| Mode | What happens |
| --- | --- |
| `chat` | The default. On the model path, the model chooses which evidence to gather and whether to propose a change, ask someone or reply directly. |
| `explain` | A chat message starting with “explain” or “why” selects this mode. The model can inspect evidence. If it requests a write tool, Python returns a read-only error before dispatch. |
| `interview` | “Interview”, “model this” or “onboard” in a chat message selects this mode. A tool-capable model still uses the ordinary loop. The offline handler has an explicit dataset onboarding checklist. |
| `fix` | **Issues → Draft fix** calls `POST /api/corrections/{cid}/fix`. For a selected correction, deterministic code reads the reported trace step even when a tool-capable model is configured. |

For example, the offline interview asks a business owner about missing row meaning, profiles fields
for a candidate key, asks what short codes mean, checks relationships and suggests default columns.
It reports existing definitions where available. The commands `describe fields`,
`suggest relationships`, `profile <field>` and `explain` also work on a selected dataset. With
workbench SQL the offline handler explains extracted findings and points the editor to the staging
UI. For a reported answer, `draft_fix` can turn a mistaken relationship expansion into a proposed
domain instruction and a regression test, or route an ambiguity to an owner.
[Offline handlers and correction triage](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L503)
· [Correction and onboarding examples](../apps/catalog/tests/test_flows.py)

## A worked turn from SQL to two proposals

The workbench regression test starts with the published catalog, no active change set, and the
`contracting` domain. The workbench question is **“Which appointments are active?”** The editor asks
the assistant to **“Draft the dataset and its population filter”** from this SQL. A scripted model
chooses the tools in this example. The catalog, extractor and tool handlers run their normal code.
[Executable example](../apps/catalog/tests/test_workbench_assistant.py#L77)

```sql
SELECT TOP (4) a.APPOINTMENT_ID
FROM dbo.PRODUCER_APPOINTMENTS AS a
WHERE a.STATUS = 'A'
```

```mermaid
sequenceDiagram
    accTitle: Four tool calls to draft a dataset and its filter
    accDescr: The assistant parses the query, stages a dataset, parses the same SQL against the new draft, and stages the filter before returning a reply.
    participant M as Chat model
    participant A as Assistant and tools
    participant C as Catalog store
    A->>M: Send the request with workbench SQL and tool schemas
    M-->>A: parse_reference_query
    A->>M: Source table found, offer draft dataset
    M-->>A: apply_extraction_option for the dataset
    A->>C: Create change set and stage dataset
    C-->>A: Change set and proposal IDs
    A->>M: Return saved IDs
    M-->>A: parse_reference_query again
    A->>C: Load the draft containing the dataset
    A->>M: STATUS now resolves to a field, offer dataset filter
    M-->>A: apply_extraction_option for the filter
    A->>C: Stage filter in the same change set
    C-->>A: Second proposal ID
    A->>M: Return saved IDs
    M-->>A: Reply to the editor
```

On the first parse the extractor recognizes `PRODUCER_APPOINTMENTS` in source metadata. It sees
`STATUS = 'A'` but needs a catalog field to attach that filter to. The first apply creates a pending
`producer_appointments` dataset proposal for **developer** confirmation. On the second parse the
same SQL resolves against the new draft field. The second apply proposes making `STATUS = 'A'` the
dataset’s filter for **business owner** confirmation. That decision matters because every future use
of the dataset would inherit the restriction. After **five model calls and four tool calls**, both
proposals are pending and the new dataset is visible only in that change set.
[Extraction logic](../packages/ihub-semantic/src/ihub_semantic/extract.py)

Each apply takes a `finding_id` and a zero-based `option_index`. A finding’s ID is a small number
the server gives it when the query is read, and the server keeps what the number stands for: the
whole finding, with the proposal bodies of each option, and the revision of the draft it was read
from. The model copies no code and sends no title back. A number means one finding for the whole
turn. A finding that is unchanged on a later reading keeps its number, one whose contents changed
gets a number no finding had before, and a later turn starts with no numbers at all.

Before it writes, the apply compares the draft’s revision with the reading’s, under the catalog’s
write lock (`store.draft_revision`, a digest of what the draft holds). When they are equal the draft
is what was read, whatever was written to other change sets in between, so the option is staged as
it was read and the SQL is not read again. When they differ the query is read once more
against the current draft: a chosen finding that is still the same is staged, and one that is not
is refused. A refusal says which case it is (no finding has that number, the finding changed and
is now another number with what it would have written and what it writes now, or it is no longer
offered) and carries the current findings, so the model chooses again without another parse. The
server attaches the question and SQL evidence and stages all parts of the chosen options in one
transaction. If the appointments turn stops between its two apply calls, the dataset proposal is
already saved and the filter can be drafted in a later turn.

Each reading measures the query’s joins on the source, three statements a join. What the source
answered is kept for ten minutes (`CATALOG_MEASURE_MAX_AGE_S`), so the reading that lists what
remains after a staging, a follow-up message about the same query, and the SQL page reading it
again measure only the joins of datasets that changed. The evidence then says when a figure was
measured. `check_cardinality` always asks the source. The SQL page stages through the same
transaction: one request with the revision of the draft its findings were read from, and all of the
chosen options or none.
[Parse and apply handlers](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L360) ·
[Staging transaction](../packages/ihub-semantic/src/ihub_semantic/extract.py#L1330) ·
[Concurrent edit example](../apps/catalog/tests/test_workbench_assistant.py#L454)

**Analyze queries** in Knowledge Studio starts a separate, persisted modeling session. It saves
analysis progress per query, can request structured observations from a JSON-capable model, and has
explicit stages for selecting findings, validation, approval and publication. Sending a panel
message beside a Studio query uses that page’s context in the conversational flow above.
[Knowledge Studio workflow](knowledge_studio.md#workflow-and-storage) ·
[Studio inference](../packages/ihub-semantic/src/ihub_semantic/studio/inference.py#L41)

## What the model sees

The system prompt describes the assistant’s job and its modeling conventions. It asks the model to
search for existing definitions, cite evidence, respect recorded decisions and send uncertain
business meanings to an owner. For trusted SQL it suggests an order of work from identifying the
domain and tables through confirming row meaning, keys, code mappings and relationships, then saving
and verifying the reference query. This is guidance for choosing tools. Python enforces the write
restrictions, evidence and confirmation-role checks described below.
[System prompt](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L34)

| Input | How the context builder treats it |
| --- | --- |
| Current user, selection and workbench | Includes the user, selected definition and its certification state when available. Includes applicable dependencies, the reported trace for a correction, and the entire supplied workbench query. A changed definition is marked as draft alongside its published certification. |
| Recent conversation | Keeps the latest message, then fits earlier turns before optional evidence: the latest `ASSISTANT_HISTORY_TURNS` whole, each within `ASSISTANT_HISTORY_TURN_TOKENS`, and all of them within `ASSISTANT_HISTORY_TOKENS`. Up to six turns before those may contribute short excerpts, and the rest are counted as omitted. The full workbench SQL and required definitions count toward the minimum. If that minimum exceeds capacity, the model path stops before its first generation call. |
| Draft work and decision history | Fits active change-set proposals, open questions tied to the set or selection, decisions for the selected reference and its children, and domain instructions as space permits. A field selection can pick up a rejection about that field without bringing in a sibling field’s decisions. |
| Search results | Ranks catalog objects, fields and source-table metadata using the latest user text. Selecting a domain includes records in that domain and records with no domain. Word matching works by itself. With an embedder and vector store, retrieval combines lexical and vector rankings. An embedding failure can fall back to word matching. If source discovery fails, local catalog definitions are still searchable. |

For example, selecting `dataset:licenses/fields/status` brings in the field, the parent dataset’s
row and key information, its domain and the `license_status` value mapping. Even if optional search
hits drop out, the value mapping stays because the field refers to it directly.
`POST /api/assistant/context` lets you inspect the assembled sections, retained messages, candidate
references and budget for a request.
[Context builder](../packages/ihub-semantic/src/ihub_semantic/assistant_context.py#L65) ·
[Field-context test](../apps/catalog/tests/test_assistant_authoring.py#L22) ·
[Retrieval scope](../packages/ihub-semantic/src/ihub_semantic/retrieval.py)

## Inside the model and tool loop

1. `_llm_loop` creates an `AssistantWindow`. It assembles a provider-neutral `ChatRequest` from the
   system prompt and context, retained conversation, completed exchanges and `TOOL_SPECS`. The
   accountant checks the request before the injected `ChatModel.complete` generates the next
   assistant message.
2. A response with no tool calls ends the loop and its text becomes `reply`. A response with calls
   can include a note for the editor. The loop appends the returned assistant `Message` intact and
   processes the calls **in the order returned**.
3. For each call the loop checks cancellation and execution limits, parses the arguments as a JSON
   object, and applies the explain-mode write guard. The handler loads `store.get_model(ctx.cs_id)`
   afresh. A later call can therefore see a proposal created by an earlier call, even within the
   same turn.
4. Each call gets a bounded JSON result or a tool error, associated with its original
   `tool_call_id`. The assistant records it in `tool_log` and appends a tool message. The next model
   request carries these results so the model can read more, ask someone, make a proposal or finish.
   [Loop and dispatcher](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L457) ·
   [Message window](../packages/ihub-semantic/src/ihub_semantic/assistant_window.py) ·
   [Core message contract](../packages/ihub-core/src/ihub_core/models.py)

With `IHUB_CHAT_MODEL=openai:<model>`, the codec sends `POST /responses` with `store: false`. Within
a turn it replays the ordered output items in `Message.provider_data`, including encrypted reasoning
when returned. Each `function_call_output` carries the original function `call_id`. This lets the
provider continue reasoning with the matching tool result. On the next HTTP turn the backend reads
the earlier turns' user and assistant text from the conversation store and rebuilds catalog context
from storage. Tool calls, tool results and provider reasoning are not carried between turns.
[Responses codec](../packages/ihub-providers/src/ihub_providers/responses.py) ·
[Provider conversation state](../packages/ihub-providers/README.md#openai-conversation-state)

### Tools available to the model

| Tool | What its result or action means |
| --- | --- |
| `search_catalog`, `get_element`, `get_memory` | Find candidates, read an exact draft definition with certification and dependents, or read decisions for an element. Decision records can flag a definition that has changed since a rejection or answer. |
| `list_source_tables`, `describe_table` | Find physical tables by part of a table or column name, with counts and mapped datasets, then read one table's columns and keys. Both read the saved schema snapshot and return one page at a time with `next_offset`; a large schema is searched, not paged through. |
| `sample_values`, `profile_column`, `check_cardinality` | Gather evidence from source data. Examples include up to 50 distinct values, null and distinct counts, and observed match rates between datasets. A measured relationship can support a proposal that a reviewer then confirms. |
| `parse_reference_query` | Turn trusted SQL into findings with source spans, evidence and indexed options. Explicit SQL can also be supplied to this tool. |
| `run_question`, `run_query` | Try a natural-language question through the answering runtime, or execute a typed semantic query against the draft. Both return up to five example rows. `run_query` also returns the compiled SQL, parameters and interpretation steps. |
| `propose_change` | Apply edits to the current draft object. Requires nonempty evidence and a confirmation role. Opens a change set if needed, normalizes the result and records the difference with `channel="assistant"` and the requesting user’s name in the author attribution. If the draft already matches, the result contains `"proposal": null`. |
| `apply_extraction_option` | Stage the server-checked SQL option from the worked example. The extractor supplies the confirmation role, defaulting to developer for an assistant option with no specified role. |
| `ask_owner` | Create an open, role-addressed inbox question. It can carry choices, a blocking flag and an action describing how to use the answer. It can exist before a change set is opened. |

The last three tools are the write tools blocked in explain mode. Source inspection uses the
backend’s configured database connection. Proposals, inbox questions and review history live in the
profile’s local SQLite `catalog.db`.
[Tool definitions and implementations](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L77)
· [Write-tool set](../packages/ihub-semantic/src/ihub_semantic/assistant_window.py#L8) ·
[Storage configuration](workspace.md#configuration-and-data-ownership)

## How a draft becomes published knowledge

For a direct edit, the Responses replay test uses the editor’s statement “Define one row as one
producer license line.” After reading the dataset, the model calls `propose_change` with these
arguments. The tool returns a proposal ID and summary. A human can inspect the exact difference and
judge whether the cited statement establishes the meaning of a row.
[Direct edit in the replay fixture](../apps/catalog/tests/test_wiring.py#L89)

```json
{
  "kind": "dataset",
  "element_id": "licenses",
  "edits": [{"op": "set", "path": "row_meaning", "value": "One producer license line"}],
  "evidence": ["The user supplied the row meaning."],
  "needs_confirmation_by": "business_owner"
}
```

```mermaid
flowchart TD
    accTitle: From an assistant action to a published version
    accDescr: A direct edit or an actionable inbox answer can create a pending proposal. Accepted changes go into a version when a reviewer publishes the change set. Rejections are recorded in memory.
    edit["Assistant stages an edit"] --> pending["Pending proposal"]
    ask["Assistant asks an owner"] --> answer["Answer saved in decision log"]
    answer -->|Answer can become an edit| pending
    pending -->|Accept| accepted["Accepted in the draft"]
    pending -->|Reject| rejected["Removed from draft and rejection logged"]
    accepted --> review["Reviewer publishes the eligible change set"]
    review --> version["New version and element history"]
```

An inbox answer can supply evidence for an edit. For instance, a developer onboarding a table can
ask what one row means with `action={"path":"row_meaning"}`. The answer is recorded against the
dataset. That action can turn the answer into a pending proposal, using the question’s change set if
it is still open or creating one if needed. Answering a code-mapping question with `CODE = Label`
pairs can produce two linked proposals, one for a value mapping and one to attach it to the field.
[Question creation and answer handling](../packages/ihub-semantic/src/ihub_semantic/store.py#L781)

For an ordinary change set, the named confirmation role or a reviewer can **accept** a role-tagged
proposal. An editor can also reject or reopen it. The publish endpoint requires a reviewer.
Validation errors, failing verified examples or requested changes require a fix or a waiver reason.
The store separately requires an open set, at least one accepted proposal and a decision on every
pending or conflicting proposal. It reapplies accepted changes to the current published model and
checks for conflicts before committing a version, element revisions and decision history. This
history can become evidence in a later assistant turn. Studio sessions with staged findings have
their own review and publication checks.
[Proposal decisions](../packages/ihub-semantic/src/ihub_semantic/store.py#L487) ·
[Publish route](../apps/catalog/src/catalog_api/app.py#L516) ·
[Publication transaction](../packages/ihub-semantic/src/ihub_semantic/store.py#L568)

## Following a long or interrupted run

The panel requests Server-Sent Events. The server runs the turn in a worker thread and emits
`progress` events for context gathering, model calls (“Thinking”), tools, model-authored notes and
provider-supplied reasoning summaries when available. A final `result` carries the same body a JSON
client receives. **Stop** closes the stream and sets a cancellation flag. A call already in flight
can finish. The loop checks the flag before its next model or tool call, and completed proposals and
questions remain available for review.
[Streaming implementation](../apps/catalog/src/catalog_api/streaming.py) ·
[Progress and cancellation tests](../apps/catalog/tests/test_agent_progress.py)

The default limits are **8 generation calls and 24 tool calls per run**. The accountant tracks each
request’s input capacity separately from the cumulative tokens, cost and time for the whole turn.
Nested retrieval and embeddings share that accountant. When a model window is known, capacity
reserves space for output and tool results. The default soft threshold is 75% of input capacity.
Under pressure the window first removes optional context, then shortens older read results while
keeping their call IDs. At a hard limit it can start a fresh exchange with saved proposal and
question IDs, completed write results and recent reads that fit. The defaults allow two such
restarts and up to two retries after a provider context rejection. Large encrypted continuations are
estimated from retained output usage, while encoded HTTP bytes have their own limit.
[Window reduction](../packages/ihub-semantic/src/ihub_semantic/assistant_window.py) ·
[Accounting](../packages/ihub-semantic/src/ihub_semantic/accounting.py) ·
[Budget settings](workspace.md#token-accounting-and-run-limits)

Expand **What I looked at** in the reply to inspect the run. The API result includes
`run_id`, `llm`, `reply`, `change_set_id`, `proposals`, `questions`, `tool_log`, `context_sections`,
`retrieval` and `context_budget`. `llm` identifies whether the turn took the model path.
`tool_log` gives the calls in order, and `proposals` and `questions` identify saved work.
`context_budget.stop_reason` distinguishes normal completion, a budget stop, cancellation or a
provider failure. A provider failure ends the turn with a categorized reply. The run record stores
the mode, selection, model or `offline`, prompt digest, budget and created IDs.
`GET /api/assistant/metrics` joins these IDs to later review outcomes.
[Turn result](../packages/ihub-semantic/src/ihub_semantic/assistant.py#L394) ·
[Run records and review metrics](../packages/ihub-semantic/src/ihub_semantic/store.py#L519)

To replay the appointments example from the workspace root, run the fixture against its temporary
SQLite catalog. Its scripted model makes the tool order reproducible.

```bash
uv run pytest -q apps/catalog/tests/test_workbench_assistant.py::test_parse_and_apply_workbench_options_against_successive_drafts
```
