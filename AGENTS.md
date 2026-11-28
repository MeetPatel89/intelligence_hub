# Working in Intelligence Hub

Start with the [workspace development guide](docs/workspace.md) for the package
map, request flow, configuration, tests and release process. The root README
contains runnable catalog walkthroughs. Each package README covers its public
API and operating assumptions.

Use Python 3.13 or newer and run uv commands from the workspace root. The
lockfile and shared development tools belong at the root. Runtime dependencies
belong in the member that imports them. Keep concrete provider selection in
`apps/catalog`. The semantic library receives its AI services by injection.

For OpenAI generation, `openai:<model>` selects the Responses API.
`openai-chat:<model>` selects Chat Completions for compatible gateways.
Both use `OPENAI_BASE_URL` and `OPENAI_API_KEY`. The app maps historical
`LLM_MODEL` plus `LLM_BASE_URL` settings to `openai-chat:<model>`.
OpenAI embeddings use the separate `openai` embedder entry point.

`ChatModel` and `ChatRequest` are provider-neutral generation contracts.
Preserve returned assistant `Message` objects when extending tool-loop
history. The Responses codec replays their `provider_data` to carry forward
encrypted reasoning and function calls. The assistant budget and opt-in
telemetry content capture include this data. See the
[provider guide](packages/ihub-providers/README.md) for the wire contract,
state ownership and fixture-based verification.

Run `uv run tools/check.py` for import contracts, isolated package tests and
the complete regression suite. Run `npm --prefix apps/catalog/ui run build`
after changing the React UI. Update the owning package guide and the workspace
guide when an interface, environment setting or developer workflow changes.
