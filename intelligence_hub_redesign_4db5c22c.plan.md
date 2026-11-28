---
name: Intelligence Hub Redesign
overview: Restructure the repo into a uv workspace of independently installable `ihub-*` packages over a small stdlib-only contracts package, with model providers (OpenAI-compatible, Anthropic, MetIQ) plugged in by name through entry points. The existing semantic catalog becomes one component plus one app, rewired onto the new packages.
todos:
  - id: scaffold-and-move
    content: Convert root to a uv workspace; move catalog to packages/ihub-semantic, FastAPI app + CLI to apps/catalog, frontend to apps/catalog/ui, tests to apps/catalog/tests; rename imports, fix path resolution, delete stray root package-lock.json; existing suite green
    status: completed
  - id: core-contracts
    content: "Build ihub-core (stdlib only): chat/embedding/vector-store types and protocols, filter tree, error taxonomy, Telemetry API with no-op, RetryPolicy, entry-point loader, fakes in ihub_core.testing, unit tests"
    status: completed
  - id: providers-kit
    content: "Build ihub-providers: shared httpx transport, codec runner (sync + async), batching/telemetry/retry/concurrency layers, create_chat_model/create_embedder factories; OpenAI-compatible (chat + embeddings) and Anthropic (chat) codecs with recorded-fixture tests"
    status: completed
  - id: metiq-plugin
    content: "Build ihub-metiq as an isolated plugin: embeddings codec (model in route, one text per request, TimeToWait parsing, subscription-key headers), provisional chat codec, entry points, settings using company env names, fixture tests"
    status: completed
  - id: vectorstore
    content: "Build ihub-vectorstore: InMemoryVectorStore, NumpyVectorStore behind the numpy extra with atomic persistence, collection embedding-model pinning, conformance suite in ihub_vectorstore.testing"
    status: completed
  - id: observability
    content: "Build ihub-observability: LoggingTelemetry and RecordingTelemetry with content capture off by default"
    status: completed
  - id: retrieval
    content: Build ihub-retrieval by extracting lexical scoring, dense search, reciprocal rank fusion, fingerprint-based sync and lexical fallback from catalog retrieval.py
    status: completed
  - id: rewire-catalog
    content: "Rewire ihub-semantic and apps/catalog: ai.py service holder, neutral types in assistant/planner, capability checks, app settings + wiring with legacy LLM_*/EMBEDDING_* mapping, delete llm.py, rewrite tests that monkeypatch llm.* to use fakes"
    status: completed
  - id: guardrails
    content: Add import-linter layer contracts and tools/check.py (lint, contracts, per-package isolated tests, full suite); update README commands
    status: completed
isProject: false
---

# Intelligence Hub Redesign

The implemented workspace and developer commands are documented in the [onboarding guide](docs/workspace.md).

## Verdict on the uv workspace

Keep it. A uv workspace gives one lockfile and atomic cross-package changes while each package still ships as its own wheel with its own dependencies. Alternatives I rejected:

- **One distribution with extras** (`intelligence-hub[numpy,openai]`): boundaries become convention only, and a proprietary adapter cannot ship separately.
- **Namespace packages** (`ihub.vectorstore`): one stray `__init__.py` breaks every install. Flat `ihub_*` names give the same branding with no magic.
- **Separate repos**: every cross-package change needs coordinated releases. A workspace package can still be split out later without changing imports.
- **LangChain / LlamaIndex / LiteLLM as the foundation**: a third party would own the contracts, and the dependency trees are what "self-contained" rules out. They can be wrapped as adapters later.

Two changes to your component list:

- **LLM and embedding clients share one package, split by provider.** One provider usually serves both and shares auth, transport and rate limits. The contracts stay separate (`ChatModel`, `Embedder`).
- **Observability and evals are separate packages.** Telemetry sits on the production path and must stay light; evals are an offline tool.

## Target layout

Third-party dependencies are in brackets; every package also depends on `ihub-core`.

```
pyproject.toml                 workspace root, shared dev tools, one uv.lock
packages/
  ihub-core/                   contracts only                      [stdlib]
  ihub-providers/              adapter kit, OpenAI-compatible, Anthropic   [httpx]
  ihub-metiq/                  proprietary plugin, isolated        [ihub-providers]
  ihub-vectorstore/            in-memory store; numpy store        [none; numpy as extra]
  ihub-observability/          logging and recording telemetry     [stdlib; otel/langfuse extras later]
  ihub-retrieval/              lexical, dense, fusion, index sync  [stdlib]
  ihub-semantic/               the catalog domain                  [sqlglot, sqlalchemy, pyyaml, pydantic, ihub-retrieval]
apps/
  catalog/                     FastAPI API, CLI, ui/ (React)       [fastapi, uvicorn + the packages it wires]
```

Each package has its own `pyproject.toml`, `src/<import_name>/` and `tests/`. `pip install ihub-vectorstore[numpy]` brings in `ihub-core` and numpy, nothing else.

## Dependency rule

```mermaid
flowchart TD
    catalogApp["apps/catalog"] --> semantic[ihub_semantic]
    catalogApp --> providers[ihub_providers]
    catalogApp --> vectorstore[ihub_vectorstore]
    catalogApp --> observability[ihub_observability]
    catalogApp -.->|"optional extra"| metiq[ihub_metiq]
    semantic --> retrieval[ihub_retrieval]
    semantic --> core[ihub_core]
    retrieval --> core
    metiq --> providers
    providers --> core
    vectorstore --> core
    observability --> core
```

- Consumers (`ihub_retrieval`, `ihub_semantic`) depend on contracts in `ihub_core` and receive implementations by injection. Only the app chooses implementations.
- Libraries never read environment variables or `.env` at import. Only the app and explicit `from_env()` helpers do.
- Enforcement: `import-linter` layer contracts, plus `tools/check.py`, which tests each package in an environment containing only that package (`uv run --isolated --package <name> --with pytest pytest packages/<name>/tests`).

## Contracts in `ihub-core`

```python
class ChatModel(Protocol):
    model_id: str                     # "openai:gpt-...", "metiq:..."
    capabilities: ChatCapabilities    # tools, json_output, system_prompt, multi_turn, streaming
    def complete(self, request: ChatRequest) -> ChatResponse: ...
    async def acomplete(self, request: ChatRequest) -> ChatResponse: ...

class Embedder(Protocol):
    model_id: str
    max_batch_size: int               # 1 for MetIQ, 2048 for OpenAI
    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings: ...
```

- **Types:** frozen dataclasses for `Message` (typed content parts, text only for now), `ToolSpec`, `ToolCall`, `Usage`, `VectorRecord`, and a small filter tree (`Eq`, `In`, `And`, `Or`, `Not`). App code never sees a vendor's wire format.
- **`VectorStore`:** `ensure_collection(name, dimensions, metric, embedding_model)`, `upsert`, `query(vector, k, where)`, `delete`, `get`, `count`. It stores vectors and knows nothing about embedders. A collection pins its embedding model and dimensions and rejects mismatches.
- **Errors:** `ProviderError` with `RateLimitError(retry_after)`, timeout, unavailable, authentication, invalid request, context length, content filter and response format; `MissingDependencyError` names the extra to install.
- **`Telemetry`:** `start_call(...)` returns a span with `finish(usage=...)`, the same shape as the company's `GenAiTelemetry`. The default is a no-op and prompt content capture is off by default.
- **Also in core:** the entry-point plugin loader, `RetryPolicy`, and fakes in `ihub_core.testing`.

## Provider plugins

An adapter is a codec: pure functions that build a request, parse a response and map an error, with no network code. The kit in `ihub-providers` runs any codec over one shared httpx transport (timeouts, proxy, CA bundle), so every adapter gets sync and async, and is tested against recorded JSON fixtures.

```python
class MetIQEmbeddingCodec:
    max_batch_size = 1
    def build(self, texts, purpose):  return HttpCall("POST", f"embeddings/{self.model}", json={"text": texts[0]})
    def parse(self, result):          # body["value"], body["tokensUsed"]
    def error(self, result):          # 429 -> RateLimitError(retry_after=<TimeToWait "H:MM:SS.fff" in seconds>)
```

- **Shared layers**, applied by `create_chat_model()` and `create_embedder()` in this order: batching, telemetry, retry, concurrency cap, adapter.
  - Retry honours the server's wait and a total deadline, and applies per request. A failure on text 900 of 1000 does not redo the first 899.
  - This replaces the retry, prints and telemetry inlined in the company's `MetIQEmbeddingProvider`, and gives the chat path the same protection.
- **Discovery** is by entry point. Switching the app to the company model means installing `ihub-metiq` and setting `IHUB_CHAT_MODEL=metiq:<model>`; no hub code changes.

```toml
# packages/ihub-metiq/pyproject.toml
[project.entry-points."ihub.chat_models"]
metiq = "ihub_metiq:chat_model"
[project.entry-points."ihub.embedders"]
metiq = "ihub_metiq:embedder"
```

- **Settings:** each plugin owns its settings.
  - MetIQ keeps the company names (`METIQ_API_KEY`, `OCP_APIM_SUBSCRIPTION_KEY`, `METIQ_ENDPOINT_URL`, `METIQ_BASE_URL`), with no default URL committed. Its default retry is 5 attempts with a 55 s base.
  - The existing `LLM_*` and `EMBEDDING_*` variables keep working, mapped to the OpenAI-compatible adapter.
- **Capabilities:** the catalog assistant uses its tool loop only when `capabilities.tools` is true; otherwise it takes the existing offline path. The planner needs only JSON output.

## Other components

- **`ihub-vectorstore`:**
  - `InMemoryVectorStore`, pure Python.
  - `NumpyVectorStore`: float32 matrix, exact top-k, atomic persistence to a directory.
  - `ihub_vectorstore.testing`, a conformance suite any future backend must pass.
- **`ihub-retrieval`:** the generic half of [backend/catalog_app/retrieval.py](packages/ihub-semantic/src/ihub_semantic/retrieval.py).
  - Moves here: lexical scoring, dense search over `Embedder` + `VectorStore`, reciprocal rank fusion, fingerprint-based incremental sync, and the fallback to lexical on provider failure.
  - Stays in the catalog: `documents(model)`.
  - The persisted vector collection replaces the SQLite embedding cache.
- **`ihub-observability`:** `LoggingTelemetry` and `RecordingTelemetry`. This is where the OpenTelemetry and Langfuse exporters will go.
- **`ihub-semantic`:** everything in [backend/catalog_app/](packages/ihub-semantic/src/ihub_semantic/) except `main.py`.
  - `backend/catalog_app/llm.py` is deleted. A small `ai.py` holds the injected `ChatModel`, `Embedder`, `VectorStore` and `Telemetry`.
  - [backend/catalog_app/assistant.py](packages/ihub-semantic/src/ihub_semantic/assistant.py) and [backend/catalog_app/planner.py](packages/ihub-semantic/src/ihub_semantic/planner.py) move to the neutral types and catch `ProviderError` instead of `httpx.HTTPError`.
- **`apps/catalog`:**
  - [backend/catalog_app/main.py](apps/catalog/src/catalog_api/app.py) becomes `catalog_api/app.py`.
  - Root [main.py](apps/catalog/src/catalog_api/cli.py) becomes the `catalog` console script (`uv run catalog serve`).
  - [frontend/](apps/catalog/ui/) becomes `ui/`.
  - New `settings.py` and `wiring.py` build the providers and telemetry.
  - [backend/tests/](apps/catalog/tests/) moves here as the regression gate.

## Choices that avoid a later redesign

- Dependencies point one way and the check script enforces it.
- Vendor wire formats stop at the adapter.
- Every adapter has sync and async from the start.
- Errors carry `retry_after`, so rate limits are handled in one place.
- Collections record their embedding model, so changing models creates a new collection instead of mixing vectors.
- Filters are a neutral tree, ready for permission-scoped retrieval.
- Adapters declare capabilities rather than the app assuming them.
- All packages share one version; `ihub-core` follows strict semantic versioning.
- Deployment: `uv build --all-packages` produces wheels for an internal index; `uv sync --frozen --no-dev --package catalog-app` installs only what that app needs.

## Build order

The existing test suite stays green after each step.

1. Convert the root to a workspace and move the catalog, UI and tests. Rename imports from `catalog_app` to `ihub_semantic`. Resolve paths from one settings object instead of `parents[2]`. Delete the stray root `package-lock.json`.
2. `ihub-core`: contracts, fakes, unit tests.
3. `ihub-providers`: transport, codec runner, shared layers, factories, then the OpenAI-compatible (chat and embeddings) and Anthropic (chat) codecs with fixture tests.
4. `ihub-metiq`: the embeddings codec in full and a provisional chat codec, with fixtures built from the shapes in the screenshots.
5. `ihub-vectorstore`: both stores and the conformance suite.
6. `ihub-observability`: logging and recording telemetry.
7. `ihub-retrieval`: extract from `retrieval.py`.
8. Rewire the catalog: `ai.py`, neutral types in assistant and planner, app settings and wiring, delete `llm.py`, and rewrite the roughly ten tests that monkeypatch `llm.*` to use fakes.
9. Guardrails: `import-linter` contracts, `tools/check.py`, and updated commands in [README.md](README.md).

## Assumptions and open items

- **Python floor is 3.13.** The workspace and every wheel declare Python 3.13 or newer.
- **Naming is `ihub-*` / `ihub_*`.** This is cheap to change now and expensive later.
- **The MetIQ chat codec is provisional.** The photos do not show `ChatRequest`, `ChatResponse` or `ChatMessage` (roughly lines 1-112 of `client.py`). Until I have them it declares no tool support.
- **MetIQ cannot be called from this machine.** The adapter is verified against fixtures only and needs one live run on the company machine.
- **The company machine appears to be Windows.** Packages use no POSIX-only code, but nothing in this pass runs on Windows.

## Not in this pass

- An evals package; the existing `evaluate` CLI moves with `ihub-semantic` and keeps working.
- OpenTelemetry and Langfuse exporters.
- Streaming.
- A prompted-tools shim for models without native tool calling.
- More vector backends.
- A rate limiter shared across replicas.
- Replacing the catalog's import-time `CATALOG_*` config with injected settings.
