# ihub-core

Import public types from `ihub_core`. This is the dependency root for all hub
packages and has no runtime dependencies. Consumers accept the structural
`ChatModel`, `Embedder`, `VectorStore`, `TextIndex` and `Telemetry` protocols.
Changes to this API follow semantic versioning. A word index that keeps how
often each record holds each word may also offer `TextCounts`, and is then
asked for the counts where a text would otherwise be read again.

`ChatModel.complete()` and `ChatRequest` describe provider-neutral generation.
The selected provider codec determines the HTTP API. For example, the
`openai` chat entry point implements this protocol through OpenAI Responses.
[Provider selectors and APIs](../ihub-providers/README.md)

Construct a `ChatRequest` from a tuple of messages. Use `Message.from_text`
for user, system and tool turns. Assistant responses carry typed text parts and
tool calls. A tool call retains JSON argument text so a caller can return a
validation error to the model. Tool results carry the originating call ID.
Check the model's capabilities before requesting tools or JSON output.

`ChatRequest.tool_choice` is `"auto"` or `"none"`. `"none"` asks for a reply
in text while the tools stay in the request, so a provider's cached prefix
still applies. A codec for a provider with a tool choice sends it. A model
whose tools are described in its prompt may still call one, so a caller that
must not run a tool checks the reply for calls.

An assistant message can carry namespaced, JSON-compatible `provider_data`.
Keep the returned message intact when appending it to the same model's history.
The owning codec uses this opaque data to replay continuation items such as
encrypted reasoning and tool calls in their original order. Treat this data
as model response content when choosing where to persist or log it.
It is omitted from message reprs.

`Message.reasoning` holds reasoning summaries a provider wrote, as plain text
for display. It is empty unless the codec was asked for summaries, and replay
uses `provider_data`, never this field.

For Responses, `ToolCall.id` carries the wire `call_id`. Pass that value in
`Message.from_text("tool", result, tool_call_id=call.id)` after executing
the tool. Append the original assistant message before its tool results so
the codec can replay reasoning, text and function calls in their original order.

Embedders distinguish document and query purposes and return ordered vectors
with aggregate token usage. Collection identity includes dimensions, metric
and embedding model. Query results sort by descending score, then ascending ID.
`ids(name)` lists a collection's record IDs in order without their vectors.
Filters compose over scalar metadata. Missing keys fail equality and membership.

`RetryPolicy` expresses a total per-call budget in seconds. Only rate limits,
timeouts and unavailable services are retryable. `load_plugin(group, name)`
loads exactly one installed entry point. `provider_name(provider)` returns
what a provider's distribution says it is called (the string it registers
under `ihub.provider_names`), or the provider's own name when it says
nothing. Tests can inject `FakeChatModel` with
a script or callback and `FakeEmbedder` with a deterministic text encoder.

Model profiles describe a deployment's context and output limits, token encoding,
safety margin, optional native counting and optional prices in USD per million
tokens. A chat model exposes its profile and counts the input to a `ChatRequest`.
A `TokenCount` identifies the method and the number of opaque messages. Usage
includes cache reads and writes within input and reasoning within output.
Total-only reports use `unattributed_tokens`. A response with missing usage sets
`reported=False`. `CallStats` records HTTP attempts and body bytes across retries.
`Calibration` learns a bounded rolling percentile using only caller-supplied samples.
