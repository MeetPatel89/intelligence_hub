# ihub-core

Import public types from `ihub_core`. This is the dependency root for all hub
packages and has no runtime dependencies. Consumers accept the structural
`ChatModel`, `Embedder`, `VectorStore` and `Telemetry` protocols.
Changes to this API follow semantic versioning.

`ChatModel.complete()` and `ChatRequest` describe provider-neutral generation.
The selected provider codec determines the HTTP API. For example, the
`openai` chat entry point implements this protocol through OpenAI Responses.
[Provider selectors and APIs](../ihub-providers/README.md)

Construct a `ChatRequest` from a tuple of messages. Use `Message.from_text`
for user, system and tool turns. Assistant responses carry typed text parts and
tool calls. A tool call retains JSON argument text so a caller can return a
validation error to the model. Tool results carry the originating call ID.
Check the model's capabilities before requesting tools or JSON output.

An assistant message can carry namespaced, JSON-compatible `provider_data`.
Keep the returned message intact when appending it to the same model's history.
The owning codec uses this opaque data to replay continuation items such as
encrypted reasoning and tool calls in their original order. Treat this data
as model response content when choosing where to persist or log it.
It is omitted from message reprs.

For Responses, `ToolCall.id` carries the wire `call_id`. Pass that value in
`Message.from_text("tool", result, tool_call_id=call.id)` after executing
the tool. Append the original assistant message before its tool results so
the codec can replay reasoning, text and function calls in their original order.

Embedders distinguish document and query purposes and return ordered vectors
with aggregate token usage. Collection identity includes dimensions, metric
and embedding model. Query results sort by descending score, then ascending ID.
Filters compose over scalar metadata. Missing keys fail equality and membership.

`RetryPolicy` expresses a total per-call budget in seconds. Only rate limits,
timeouts and unavailable services are retryable. `load_plugin(group, name)`
loads exactly one installed entry point. Tests can inject `FakeChatModel` with
a script or callback and `FakeEmbedder` with a deterministic text encoder.
