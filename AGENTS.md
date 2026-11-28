# Working in Intelligence Hub

Start with the [workspace development guide](docs/workspace.md) for the package
map, request flow, configuration, tests and release process. The root README
contains runnable catalog walkthroughs. Each package README covers its public
API and operating assumptions.

Use Python 3.13 or newer and run uv commands from the workspace root. The
lockfile and shared development tools belong at the root. Runtime dependencies
belong in the member that imports them. Keep concrete provider selection in
`apps/catalog`. The semantic library receives its AI services by injection.

Run `uv run tools/check.py` for import contracts, isolated package tests and
the complete regression suite. Run `npm --prefix apps/catalog/ui run build`
after changing the React UI. Update the owning package guide and the workspace
guide when an interface, environment setting or developer workflow changes.
