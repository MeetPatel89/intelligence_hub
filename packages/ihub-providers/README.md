# ihub-providers

Use `create_chat_model("openai:<model>")`, `create_embedder("openai:<model>")`
or `create_chat_model("anthropic:<model>")`. The suffix is the model name on
that endpoint. Factories resolve installed entry points in `ihub.chat_models`
and `ihub.embedders`. An optional `env` mapping makes configuration explicit.
The built-ins use `OPENAI_BASE_URL` / `OPENAI_API_KEY` and
`ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY`. A custom base URL includes
the version prefix, for example `https://gateway.example/v1`.

Choose the entry point for the operation and wire API your endpoint serves.

| Factory | Selector | API path relative to the base URL |
| --- | --- | --- |
| `create_chat_model` | `openai:<model>` | `POST /responses` |
| `create_chat_model` | `anthropic:<model>` | `POST /messages` |
| `create_embedder` | `openai:<model>` | `POST /embeddings` |

OpenAI generation uses Responses through `openai:<model>`, following OpenAI's
recommendation. The OpenAI generation client and embedder use
`OPENAI_BASE_URL`, defaulting to `https://api.openai.com/v1`, and
`OPENAI_API_KEY`. Configure a custom base URL with its version prefix.
The neutral `ChatModel.complete()` contract is implemented by each generation
codec. [OpenAI migration guidance](https://developers.openai.com/api/docs/guides/migrate-to-responses)

```python
from ihub_core import ChatRequest, Message
from ihub_providers import create_chat_model

# Reads OPENAI_API_KEY and optional OPENAI_BASE_URL from the environment.
model = create_chat_model("openai:your-chat-model")
try:
    request = ChatRequest((Message.from_text("user", "Describe a semantic catalog."),))
    reply = model.complete(request)
    print(reply.message.text)
finally:
    model.close()
```

A plugin factory takes `(model, env)` and returns a `Binding` with its codec,
base URL, headers and default retry policy. The codec implements `build`,
`parse` and `error`. Chat codecs declare capabilities. Embedding codecs
declare their maximum wire batch size. Register only the operations the
backend supports in the plugin distribution's entry points.

A provider is selected by its entry point's name, as in `openai:<model>`.
What it is called where people read it is a string the distribution may
register under `ihub.provider_names`, by the same name, and
`ihub_core.provider_name("openai")` returns it. A provider that registers
none is called by the name it is selected with.

```toml
[project.entry-points."ihub.embedders"]
own = "own_gateway:embedder"

[project.entry-points."ihub.provider_names"]
own = "own_gateway:NAME"    # NAME = "Own Gateway"
```

A model that is not reached over HTTP (one that runs inside the process, or
one behind another program's SDK) returns a `Direct` instead. Its `make`
receives a `Context` with the selected `provider:model`, the telemetry and the
caller's profile and retry policy, and returns the finished client: an object
with `complete` and `acomplete`, or `embed` and `aembed`, which says its own
`model_id`, `profile` and `capabilities`. Such a client reports each call with
`call_span` and ends it by `call_deadline`, as the runner does. No HTTP
transport is opened for it.

An embedder says the `namespace` its vectors are kept under. For an HTTP
embedder that is a digest of the endpoint, so two gateways serving a model of
the same name do not share vectors. A `Direct` embedder chooses its own.

One span covers each chat call or embedding batch, including retries. The
runner validates the response before advancing to the next batch. HTTP
timeouts, connection failures and rate limits use the shared retry policy.
A server wait longer than the remaining deadline propagates the failure.
A permit covers one network attempt and is released during backoff.

Pass one `HttpTransport(timeout=..., max_concurrency=..., proxy=..., ca_bundle=...)`
to share connection pools and a concurrency cap across clients. The creator
owns the transport. Call `close()` after sync use or `await aclose()` after
async or mixed use. With the default transport, close the returned client.
Use an async pool within one event loop. Tests inject `httpx.MockTransport`
and replay checked-in JSON fixtures.

## OpenAI conversation state

Responses requests send the supplied history as `input` with `store: false`
and request `reasoning.encrypted_content`. Generation options follow model
defaults, with one opt-in: `OPENAI_REASONING_SUMMARY` (`auto`, `concise` or
`detailed`) sends `reasoning.summary` so the model writes summaries of its
reasoning. Leave it unset for models without reasoning summaries, which reject
the parameter; any other value raises `ValueError`. Responses tools use flattened function definitions and preserve
the existing `ToolSpec` schema semantics with `strict: false`, including
optional fields and arbitrary JSON payloads. `json_output=True` requests
JSON object output through `text.format`. `tool_choice="none"` sends
`tool_choice: "none"` with the tools, for a reply in text.

The parser collects text parts and function calls from the typed `output`
array and reads `input_tokens` and `output_tokens`. The `summary_text` parts
of reasoning items become `Message.reasoning`, which callers may show while a
run works; replay never reads it. Tool calls use `call_id`
as their neutral ID. Tool results become `function_call_output` items.
Refusals and content filtering raise `ContentFilterError`. Incomplete
responses caused by output limits raise `ResponseFormatError`. The parser
requires a completed response before returning tool calls to the caller.
Failed responses map into the shared error and retry taxonomy.

A `ChatResponse` also carries what the provider said about the response when
it says: `finish_reason` (the Responses `status`, the Anthropic
`stop_reason`), `response_id` and `served_model`. They are `None` when a
provider omits them, they do not take part in equality, and nothing branches
on them. They exist so a stored run can name the provider's own record.

Keep each returned `Message` intact when appending it to the same model's
history. Its `provider_data["openai.responses"]` retains the complete output
array, including encrypted reasoning, item IDs, message phases and call order.
The codec replays those items on the next request. The client keeps its state
in the caller's history, so concurrent conversations can share one transport.
Provider data participates in opt-in content capture and context budgeting.
The catalog assistant carries it within a request's tool loop. Across
requests the catalog's conversation store keeps text turns only: a question
and its reply, never provider data.

## Migrating an existing OpenAI selection

`create_chat_model("openai:<model>")` sends Responses requests. Configure an
API root that serves `POST /responses` and choose a supported model. The
base URL includes its version prefix, and the model name follows the colon.

The catalog's historical `LLM_MODEL` plus `LLM_BASE_URL` settings resolve to
`openai:<model>` and use Responses. An explicit `IHUB_CHAT_MODEL` takes
priority. The application resolves environment precedence before calling
the factories. [Catalog configuration and migration](../../apps/catalog/README.md#model-selection-and-startup)

## Verification

Run `uv run pytest packages/ihub-providers/tests` from the workspace root.
The Responses fixtures exercise sync and async generation, complete ordered
reasoning replay, multiple tool calls, neutral history, JSON output, refusals,
incomplete and malformed responses, retries and shared transport admission.
Separate fixtures cover embeddings and Anthropic. The
catalog wiring tests exercise its assistant tool loop and JSON planner with
the installed Responses entry point. These checks use local HTTP fixtures.
A live catalog workbench turn also exercised Responses function calling and
the model's reply after it received the extraction result. JSON planning,
embeddings and error cases are verified with fixtures.
[Verification scope and sample result](../../docs/workspace.md#check-a-change)

## Anthropic Messages

Anthropic chat converts system messages and tool results to Messages API
blocks. A JSON-only request forces a single tool whose object input is
returned as JSON text. `tool_choice="none"` sends `{"type": "none"}` with the
tools.
[Anthropic tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)

## OpenAI references

[OpenAI Responses migration](https://developers.openai.com/api/docs/guides/migrate-to-responses) ·
[Reasoning continuation](https://developers.openai.com/api/docs/guides/reasoning#keeping-reasoning-items-in-context) ·
[Function calling and strict mode](https://developers.openai.com/api/docs/guides/function-calling#strict-mode) ·
[OpenAI embeddings](https://developers.openai.com/api/reference/resources/embeddings/methods/create)

## Token counting and usage

Clients accept an optional core `ModelProfile`. Local estimation uses the codec's
message and tool format with tiktoken. An explicit encoding takes precedence
over the model mapping. Unknown aliases and Anthropic's proxy use `o200k_base`.
If loading fails the client reports a character heuristic. Pre-populate
`TIKTOKEN_CACHE_DIR` for offline deployments, and set `TIKTOKEN_OFFLINE=1`
there: tiktoken then reads an encoding from that directory or not at all, where
it would otherwise ask its public address for a missing one and wait, with no
time limit, for the network to refuse. The setting is read at each download and
holds for the whole process, a plug-in that calls tiktoken itself included
(`ihub_providers.counting`). The container image sets it. Each client bounds its text-count
cache and excludes opaque assistant messages from local tokenization.

A profile can enable `native_count` for Responses `input_tokens` or Messages
`count_tokens`. A failed native request switches that client to local estimation.
Usage includes cached input and reasoning in their respective totals. Anthropic
cache reads and writes are added to its reported ordinary input. `CallStats`
measures HTTP body bytes across attempts. HTTP headers are excluded. A request
can set `max_output_tokens`. The two codecs translate it to their wire options.
