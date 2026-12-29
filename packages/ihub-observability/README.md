# ihub-observability

Pass a sink to a provider factory using `telemetry=`. Each span records the
operation, fully qualified model ID, elapsed seconds and token usage or error
class. Retries share a span. Each embedding batch has its own span.
The numeric usage breakdown includes cache reads, cache writes, reasoning and
unattributed tokens. The `reported` flag distinguishes a measured zero from missing usage.

`LoggingTelemetry()` emits JSON lines at INFO through `ihub.calls`. Supply
a logger to route them elsewhere. `RecordingTelemetry().records` exposes
finished calls in completion order for tests and short offline runs. Both
sinks use the Python standard library. The no-op sink lives in ihub-core.

These sinks report model calls as they happen. The catalog's stored record of
each agent run is separate and does not pass through a sink.
[Agent runs](../../apps/catalog/README.md#agent-runs)

Content capture defaults to off. The runner supplies content only when the
sink requests it. An explicit `capture_content=True` captures the neutral
request and response, which can include catalog descriptions, prompt text and
tool results. For Responses, captured assistant messages also include their
`provider_data["openai.responses"]` output items, including encrypted reasoning,
message phases and function-call metadata. Message reprs omit provider data,
while explicit content capture serializes it. The neutral operation name stays
`chat` across generation providers. The full model ID identifies the provider
and model. Headers and credentials stay inside the transport binding.
