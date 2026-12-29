#!/bin/sh
# Give a build uv from its Python image (UV_FROM=base), and pull no image of uv for it. The Dockerfile runs
# this once, as root, in a stage that no image is made from.
#
#     sh uv_from_base.sh PINNED TARGET
#
#   PINNED               the version of uv the build is written for, with the hashes of its files (uv.txt)
#   TARGET               where the build expects to find uv
#   PYTHON_INDEX         the Python index, when it is not the one pip uses by itself
#   ~/.netrc             credentials for that index
#   /run/secrets/ca      a PEM bundle of the authorities to trust
#
# The uv that the Python image holds is used, when it is the pinned version or a newer one. An image that
# holds none, or an older one, is given the pinned version by its own pip, from the Python index: only the
# files whose hashes are written down are accepted. A uv installed here is used by the build and is no part
# of the image that runs, which starts from the Python image as it came.
set -eu

pinned="$1"
target="$2"
wanted="$(sed -n 's/^uv==\([0-9][0-9.]*\).*/\1/p' "${pinned}")"
if [ -z "${wanted}" ]; then
    echo "${pinned} names no version of uv." >&2
    exit 1
fi

found="$(command -v uv || true)"
if [ -n "${found}" ]; then
    held="$("${found}" --version 2>/dev/null | cut -d ' ' -f 2)"
    if [ -n "${held}" ] && [ "$(printf '%s\n' "${wanted}" "${held}" | sort -V | head -n 1)" = "${wanted}" ]; then
        echo "The Python image holds uv ${held}, which the build uses."
        cp "${found}" "${target}"
        exit 0
    fi
    echo "The Python image holds uv ${held:-that does not run here}, and the build needs ${wanted} or newer."
else
    echo "The Python image holds no uv."
fi

if ! python3 -m pip --version >/dev/null 2>&1; then
    echo "UV_FROM=base installs uv ${wanted} with the pip of PYTHON_IMAGE, which has none. Give the build" \
         "an image of uv instead: UV_FROM=image, with UV_IMAGE." >&2
    exit 1
fi
if [ -s /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi
if [ -n "${PYTHON_INDEX:-}" ]; then export PIP_INDEX_URL="${PYTHON_INDEX}"; fi
echo "Installing uv ${wanted} from the Python index."
scratch="$(mktemp -d)"
if ! PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore \
    python3 -m pip install --quiet --no-input --no-deps --require-hashes --only-binary :all: \
        --target "${scratch}" --requirement "${pinned}"; then
    echo "pip did not install uv ${wanted} from the Python index. Where that is an index of your own, check" \
         "PYTHON_INDEX and the secrets it is reached with: netrc for its login, ca for its authority." >&2
    exit 1
fi
cp "${scratch}/bin/uv" "${target}"
rm -rf "${scratch}"
"${target}" --version
