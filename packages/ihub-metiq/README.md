# ihub-metiq

Installing this wheel registers `metiq` in the chat and embedder entry-point
groups. Set `METIQ_ENDPOINT_URL` (or the fallback `METIQ_BASE_URL`) to the
gateway's API root. Set `OCP_APIM_SUBSCRIPTION_KEY` for
`Ocp-Apim-Subscription-Key`. A configured `METIQ_API_KEY` supplies the
`api-key` header and also serves as the subscription key when it is the
only credential. When both are configured, the two headers keep their
respective values.

Select the company plugin with `IHUB_CHAT_MODEL=metiq:<model>` or
`IHUB_EMBEDDING_MODEL=metiq:<model>` after installing it in the application.
Generation and embeddings can use different providers. For example,
`IHUB_CHAT_MODEL=openai:<model>` selects OpenAI Responses while
`IHUB_EMBEDDING_MODEL=metiq:<model>` uses the company embedding route.
OpenAI generation uses `OPENAI_*` settings and MetIQ uses the company settings
above. [Catalog provider selection](../../apps/catalog/README.md#model-selection-and-startup)

An embedding call posts one `{"text": "..."}` to `embeddings/<model>`,
then decodes `value` and `tokensUsed`. Batching, tracing and concurrency
are supplied by ihub-providers. The retry policy allows five attempts with a
55-second initial backoff. HTTP 429 `TimeToWait` durations include fractional
seconds. The larger of that duration and Retry-After is the minimum server wait.

The chat codec is provisional. Its fixture assumes `POST chat/<model>`,
a messages array, and a string `value` response. It advertises single-turn
text only. The catalog uses offline authoring and planning when this
provisional codec is selected for chat.
Chat `tokensUsed` contributes to run consumption as an unattributed total. Embedding
`tokensUsed` counts as input. If a response omits usage, the catalog marks its charge as estimated.
Before enabling more capabilities, compare a sanitized company request and
response with the fixtures and run a live single-text embedding and chat call
on the company network. The repository contains synthetic examples only.
