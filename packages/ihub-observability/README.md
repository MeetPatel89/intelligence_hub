# ihub-observability

Pass a sink to a provider factory using `telemetry=`. Each span records the
operation, fully qualified model ID, elapsed seconds and token usage or error
class. Retries share a span. Each embedding batch has its own span.

`LoggingTelemetry()` emits JSON lines at INFO through `ihub.calls`. Supply
a logger to route them elsewhere. `RecordingTelemetry().records` exposes
finished calls in completion order for tests and short offline runs. Both
sinks use the Python standard library. The no-op sink lives in ihub-core.

Content capture defaults to off. The runner supplies content only when the
sink requests it. An explicit `capture_content=True` captures the neutral
request and response, which can include catalog descriptions, prompt text and
tool results. For Responses, captured assistant messages also include their
`provider_data["openai.responses"]` output items, including encrypted reasoning,
message phases and function-call metadata. Message reprs omit provider data,
while explicit content capture serializes it. The neutral operation name stays
`chat` for both `openai:<model>` and `openai-chat:<model>`. The full model ID
identifies the selected API. Headers and credentials stay inside the transport binding.
