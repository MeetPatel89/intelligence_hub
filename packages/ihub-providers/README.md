# ihub-providers

Use `create_chat_model("openai:<model>")`, `create_embedder("openai:<model>")`
or `create_chat_model("anthropic:<model>")`. The suffix is the model name on
that endpoint. Factories resolve installed entry points in `ihub.chat_models`
and `ihub.embedders`. An optional `env` mapping makes configuration explicit.
The built-ins use `OPENAI_BASE_URL` / `OPENAI_API_KEY` and
`ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY`. A custom base URL includes
the version prefix, for example `https://gateway.example/v1`.

`openai:<model>` uses `POST /responses` for generation. For a gateway that
implements Chat Completions, select `openai-chat:<model>` explicitly. Both
selectors use `OPENAI_BASE_URL` and `OPENAI_API_KEY`. Embeddings use
`openai:<model>` and `POST /embeddings`.

A plugin factory takes `(model, env)` and returns a `Binding` with its codec,
base URL, headers and default retry policy. The codec implements `build`,
`parse` and `error`. Chat codecs declare capabilities. Embedding codecs
declare their maximum wire batch size. Register only the operations the
backend supports in the plugin distribution's entry points.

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
defaults. Responses tools use flattened function definitions and preserve
the existing `ToolSpec` schema semantics with `strict: false`, including
optional fields and arbitrary JSON payloads. `json_output=True` requests
JSON object output through `text.format`.

The parser collects text parts and function calls from the typed `output`
array and reads `input_tokens` and `output_tokens`. Tool calls use `call_id`
as their neutral ID. Tool results become `function_call_output` items.
Refusals and content filtering raise `ContentFilterError`. Incomplete
responses raise `ResponseFormatError` before any partial tool calls reach
the caller. Failed responses map into the shared error and retry taxonomy.

Keep each returned `Message` intact when appending it to the same model's
history. Its `provider_data["openai.responses"]` retains the complete output
array, including encrypted reasoning, item IDs, message phases and call order.
The codec replays those items on the next request. The client keeps its state
in the caller's history, so concurrent conversations can share one transport.
Provider data participates in opt-in content capture and context budgeting.
The catalog assistant carries it within a request's tool loop. The catalog's
UI conversation history currently stores text turns across requests.

Anthropic chat converts system
messages and tool results to Messages API blocks. A JSON-only request forces
a single tool whose object input is returned as JSON text.
[OpenAI Responses migration](https://developers.openai.com/api/docs/guides/migrate-to-responses) ·
[Reasoning continuation](https://developers.openai.com/api/docs/guides/reasoning#keeping-reasoning-items-in-context) ·
[Function calling and strict mode](https://developers.openai.com/api/docs/guides/function-calling#strict-mode) ·
[OpenAI embeddings](https://developers.openai.com/api/reference/resources/embeddings/methods/create) ·
[Anthropic tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)
