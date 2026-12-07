# ihub-metiq

Installing this wheel registers `metiq` in the chat and embedder entry-point
groups. Set `METIQ_ENDPOINT_URL` to the MetIQ use-case segment. Requests go to
`<METIQ_BASE_URL>/<METIQ_ENDPOINT_URL>/<route>`. `METIQ_BASE_URL` defaults to
`https://internal2.apis.metlife.com/channel/metiq/webapi/api/v2`. A full
`https://` value in `METIQ_ENDPOINT_URL` is used as the API root unchanged.
Set `OCP_APIM_SUBSCRIPTION_KEY` for `Ocp-Apim-Subscription-Key` and
`METIQ_API_KEY` for `api-key`. Both credentials are required independently;
missing or blank values fail locally before a request is sent.

```dotenv
IHUB_CHAT_MODEL=metiq:gpt-4o
IHUB_EMBEDDING_MODEL=metiq:text-embedding-3-small
METIQ_ENDPOINT_URL=<use-case>
METIQ_API_KEY=
OCP_APIM_SUBSCRIPTION_KEY=
# On a TLS-inspecting company network, point at the corporate root bundle if needed.
# IHUB_CA_BUNDLE=C:\path\to\corp-root.pem
```

Install with `uv sync --frozen --all-packages --all-extras` (or
`--package catalog-app --extra metiq`). Behind a TLS-inspecting proxy, set
`UV_SYSTEM_CERTS=1` so uv trusts the Windows certificate store.

Select the company plugin with `IHUB_CHAT_MODEL=metiq:<model>` or
`IHUB_EMBEDDING_MODEL=metiq:<model>` after installing it in the application.
Generation and embeddings can use different providers. For example,
`IHUB_CHAT_MODEL=openai:<model>` selects OpenAI Responses while
`IHUB_EMBEDDING_MODEL=metiq:<model>` uses the company embedding route.
OpenAI generation uses `OPENAI_*` settings and MetIQ uses the company settings
above. [Catalog provider selection](../../apps/catalog/README.md#model-selection-and-startup)

An embedding call posts one `{"text": "..."}` to `embeddings/<model>`,
then decodes `value` and `tokensUsed`. Inputs longer than 8,191 tokens are
truncated locally (keeping table identity ahead of wide column lists). Batching,
tracing and concurrency are supplied by ihub-providers. Only HTTP 429 is
retried, up to five times. Each retry waits the gateway's `TimeToWait`
(fractional seconds, at the top level or inside `error` as an object or JSON
string, falling back to Retry-After), or 55 seconds plus up to 2^n seconds of
jitter when no wait is given. Other errors fail immediately.

A chat call posts `{"prompt": {"role": "User", ...}, "history": [...], "filters": []}`
to `chat`. The use case fixes the deployment, so the `<model>` in
`metiq:<model>` only labels usage, profiles and token counting. The codec
decodes `content` and reports `promptTokensUsed`, `completionTokensUsed` and
`cachedPromptTokensUsed` as input, output and cached input. When those are
absent, `tokensUsed` counts as an unattributed total.

The gateway has no native system, tool or JSON-mode fields, so the codec
emulates them:

- System messages, tool schemas and the JSON instruction precede the latest
  message in `prompt.content`.
- Earlier user and assistant turns become `history`. Consecutive turns with
  the same role are merged.
- The model calls tools by replying with
  `{"tool_calls": [{"name": ..., "arguments": {...}}]}`. The codec assigns
  call IDs. Tool results are sent as `User` turns that start with
  `Tool result for call <id>`.
- JSON replies may be fenced or wrapped in prose. The codec extracts the JSON
  object.

This enables the assistant tool loop, the LLM planner and Studio inference.
Compare a sanitized request and response with the fixtures, then run a live
embedding call and a chat call on the company network. The repository
contains synthetic examples only.
