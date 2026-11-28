# ihub-providers

Use `create_chat_model("openai:<model>")`, `create_embedder("openai:<model>")`
or `create_chat_model("anthropic:<model>")`. The suffix is the model name on
that endpoint. Factories resolve installed entry points in `ihub.chat_models`
and `ihub.embedders`. An optional `env` mapping makes configuration explicit.
The built-ins use `OPENAI_BASE_URL` / `OPENAI_API_KEY` and
`ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY`. A custom base URL includes
the version prefix, for example `https://gateway.example/v1`.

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

OpenAI-compatible chat uses Chat Completions. Anthropic chat converts system
messages and tool results to Messages API blocks. A JSON-only request forces
a single tool whose object input is returned as JSON text.
[OpenAI chat](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) ·
[OpenAI embeddings](https://developers.openai.com/api/reference/resources/embeddings/methods/create) ·
[Anthropic tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)
