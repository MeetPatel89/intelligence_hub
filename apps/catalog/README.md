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
