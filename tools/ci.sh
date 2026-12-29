#!/bin/sh
# What a pipeline runs: stages of tools/check.py, on a machine that may have nothing but git and Python 3.
#
#     sh tools/ci.sh lint contracts
#     sh tools/ci.sh --setup browser-image
#
# It fetches uv when the machine has none, from whichever Python index pip is configured with (so a private
# index works), and hands over. Nothing else belongs here or in a pipeline file: a check is a stage of
# tools/check.py, so that it is the same on a laptop, on GitHub Actions and on Azure Pipelines.
set -eu

UV_VERSION=0.10.8

if ! command -v uv >/dev/null 2>&1; then
    tools="${RUNNER_TEMP:-${AGENT_TEMPDIRECTORY:-${TMPDIR:-/tmp}}}/ihub-uv"
    python3 -m venv "$tools"
    "$tools/bin/python" -m pip install --quiet --disable-pip-version-check "uv==${UV_VERSION}"
    PATH="$tools/bin:$PATH"
    export PATH
fi

cd "$(dirname "$0")/.."
exec uv run --frozen tools/check.py "$@"
