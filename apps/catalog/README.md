# Catalog application

`catalog_api.app:app` serves the HTTP API and built React UI. The `catalog`
console script provides `serve`, `login`, `check-source` and `load-sample`.
Run `uv run catalog --help` in the workspace to inspect the options.

From the workspace root, run `npm --prefix apps/catalog/ui ci` and
`npm --prefix apps/catalog/ui run build` before serving the UI or building
the application wheel. Hatch includes the Vite output as `catalog_api/static`.
In a checkout the server also discovers the Vite build under `ui/dist`.

Set `CATALOG_HOME` to the deployment directory for the application's `.env`
and default `data/` directory. Editable installs default to the workspace
root and standalone installs default to the working directory.
`CATALOG_DATA_DIR` overrides the data location. Exported settings take
precedence over values in `.env`. See the repository README for SQL
credentials, available profiles and the authoring workflow.

## Model selection and startup

FastAPI's lifespan creates the services in `catalog_api.wiring.open_services`.
It shares one HTTP transport across the selected chat and embedding clients.
Request middleware binds the services to the current context, including the
thread where FastAPI runs synchronous endpoints. Shutdown closes the transport.
The offline path builds neither HTTP pools nor vector files.

| Setting | Behavior |
| --- | --- |
| `IHUB_CHAT_MODEL` | Selects a generation entry point and model. `openai:model` uses Responses, `openai-chat:model` uses Chat Completions, and `anthropic:model` uses Messages. |
| `IHUB_EMBEDDING_MODEL` | Selects a separate embedder, e.g. `openai:deployment` or `metiq:model`. |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | API root, including the version path, and credential for OpenAI Responses, Chat Completions or embeddings. Defaults to `https://api.openai.com/v1`. |
| `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` | Messages API root and credential. |
| `IHUB_TELEMETRY`, `IHUB_CAPTURE_CONTENT` | `noop` by default. `logging` emits JSON on the Uvicorn error logger. `true` explicitly enables request and response capture. |
| `IHUB_MAX_CONCURRENCY`, `IHUB_HTTP_TIMEOUT` | Shared in-process call limit (8) and HTTP timeout in seconds (90). The request retry budget also bounds attempts. |
| `IHUB_HTTP_PROXY`, `IHUB_CA_BUNDLE` | Optional proxy URL and path to a trusted CA bundle. |

A named selector takes priority. For a named OpenAI-compatible model, explicit
`OPENAI_*` settings take priority over legacy settings. With legacy selectors,
`LLM_MODEL` and `LLM_BASE_URL` select `openai-chat:<model>` for existing Chat
Completions gateways. `EMBEDDING_MODEL` selects embeddings
with its own `EMBEDDING_BASE_URL` or the LLM base URL. The embedding key falls
back from `EMBEDDING_API_KEY` to `LLM_API_KEY`. This keeps independent chat
and embedding gateways working. Restart the application after changing settings.

For a new OpenAI integration, set `IHUB_CHAT_MODEL=openai:<model>` and
`OPENAI_API_KEY`. The provider sends `POST /responses`. A custom
`OPENAI_BASE_URL` must serve that endpoint. To migrate an existing deployment,
set the named selector explicitly. It can reuse the legacy endpoint and key
when corresponding `OPENAI_*` settings are absent. A gateway that serves
Chat Completions uses `IHUB_CHAT_MODEL=openai-chat:<model>`. Select the API
explicitly for custom gateways. [OpenAI provider details](../../packages/ihub-providers/README.md)

Install the proprietary plugin with `uv run --package catalog-app --extra metiq catalog serve`. Set the company gateway and credentials described in the
[ihub-metiq guide](../../packages/ihub-metiq/README.md). Optional packages are
discovered from installed wheel metadata.

Dense retrieval stores disposable collections under the active profile's
`vectors/` directory. Endpoint, model, domain and kind filters determine
the collection. The first search embeds visible documents, and later searches
embed new or changed text. Existing catalog databases continue to hold
authoring history. Any old `retrieval_embeddings` table is ignored and can
remain in place. The catalog never needs that table to rebuild its index.
