# The catalog application as one image: the API, the built UI and the `catalog` command line.
#
#     uv run tools/image.py                 build it, labelled with the commit it was built from
#     docker compose up                     run it on the offline sample (compose.yaml)
#
# The image holds no settings and no secrets: a container gets both from its environment. It is written for
# Docker and Podman alike, so it has no "# syntax" line, names every image in full and declares no HEALTHCHECK
# (the OCI image format has none; compose and pipeline files ask GET /readyz instead).
#
# This file says what the image is built from, and never where that is fetched. With nothing said, each tool
# fetches from its own public source, so `docker build .` works as it is. A machine that cannot reach those
# says where to fetch from in a file of its own, .env.build, and tools/image.py passes its lines to the build
# as the arguments below (.env.build.example lists them, each with its public default). Credentials for a
# private registry, and a certificate authority to trust, reach the build as secrets and are gone when a step
# ends:
#     npmrc   an .npmrc for the npm registry
#     netrc   "machine <host> login <user> password <token>" lines, for the Python index, the package
#             repositories, the tokenizer source, the model source and the Copilot runtime source
#     ca      a PEM bundle of every authority the build should trust, for a network that inspects TLS

# The images the build starts from, each named whole: the public one, or the image a machine's own registry
# holds in its place, under whatever name and tag it has there. What each must hold is this file's to say,
# and the build stops with the reason when one holds something else: Python 3.14 on Debian 13, Node.js 26,
# and uv 0.10.8 or newer.
ARG PYTHON_IMAGE=docker.io/library/python:3.14-slim-trixie
ARG NODE_IMAGE=docker.io/library/node:26-trixie-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.10.8
# Where uv comes from: "image" is UV_IMAGE. "base" is PYTHON_IMAGE: the uv it holds already, or, when it
# holds none, the same version installed by its pip from the Python index. UV_IMAGE is then not pulled.
ARG UV_FROM=image


# ---------------------------------------------------------------- Python, for the build and for what runs
# Debian 13 is the release that Microsoft's package repository for the ODBC driver, and the key its packages
# are checked against, are written down for (tools/container). An image of a machine's own may run as a user
# of its own, so each stage says who it runs as: root while the image is built, and never when it runs.
FROM ${PYTHON_IMAGE} AS base
USER 0:0
RUN set -eu; \
    . /etc/os-release; \
    python="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo none)"; \
    if [ "${python}" != 3.14 ] || [ "${ID:-}" != debian ] || [ "${VERSION_ID:-}" != 13 ]; then \
        echo "PYTHON_IMAGE holds Python ${python} on ${PRETTY_NAME:-a system that does not say what it is}." \
             "This image is built on Python 3.14 on Debian 13." >&2; \
        exit 1; \
    fi


# ---------------------------------------------------------------- uv, which installs the Python packages
FROM ${UV_IMAGE} AS uv_image

# The uv of the Python image, when it holds one that is new enough. Otherwise the pinned version, which the
# image's pip installs from the Python index and checks against the hashes in tools/container/uv.txt. It is
# installed in this stage, which the image that runs is not made from.
FROM base AS uv_base
USER 0:0
ENV HOME=/root
ARG PYTHON_INDEX
RUN --mount=type=bind,source=tools/container/uv_from_base.sh,target=/tmp/uv_from_base.sh \
    --mount=type=bind,source=tools/container/uv.txt,target=/tmp/uv.txt \
    --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    PYTHON_INDEX="${PYTHON_INDEX}" sh /tmp/uv_from_base.sh /tmp/uv.txt /uv

# The one of the two that UV_FROM names. An engine builds only the stages the image is made from, so the
# image of the other is never pulled.
FROM uv_${UV_FROM} AS uv


# ---------------------------------------------------------------- the UI, built from source
FROM ${NODE_IMAGE} AS ui
USER 0:0
# Root's home, wherever the image's own user had theirs: a step looks for the build's secrets there.
ENV HOME=/root
# The npm registry, when it is not npm's own.
ARG NPM_REGISTRY
RUN found="$(node --version 2>/dev/null || echo none)"; \
    case "${found}" in \
        v26.*) ;; \
        *) echo "NODE_IMAGE holds Node.js ${found}. The UI is built with Node.js 26." >&2; exit 1 ;; \
    esac
WORKDIR /src/apps/catalog/ui
COPY apps/catalog/ui/package.json apps/catalog/ui/package-lock.json ./
# package-lock.json names the public registry; npm fetches the same files, checked against the lock's
# hashes, from whichever registry it is given. An image that sets NODE_ENV=production would leave out the
# packages the UI is built with, so they are asked for by name.
RUN --mount=type=secret,id=npmrc,target=/root/.npmrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/ca; fi && \
    npm ci --include=dev --no-audit --no-fund ${NPM_REGISTRY:+--registry="${NPM_REGISTRY}"}
COPY apps/catalog/ui/ ./
RUN npm run build


# ---------------------------------------------------------------- the Python environment, from the lock
FROM base AS build
USER 0:0
ENV HOME=/root
# The Python index, and where the tokenizer's files, the embedding model and the Copilot runtime are
# published, when they are not the public ones. Each of the three may be "none", for a build that reaches
# no such place: the image is built without that part, and the app does without it.
ARG PYTHON_INDEX
ARG TOKENIZER_SOURCE
ARG MODEL_SOURCE
ARG COPILOT_RUNTIME_SOURCE
# "index" when the ODBC driver is the wheel of it that the Python index holds (see the last stage).
ARG MICROSOFT_PACKAGES
COPY --from=uv /uv /usr/local/bin/uv
# The lockfile is read as the uv that wrote it reads it, or a newer one.
RUN found="$(uv --version 2>/dev/null | cut -d ' ' -f 2)"; \
    if [ -z "${found}" ] || [ "$(printf '%s\n' 0.10.8 "${found}" | sort -V | head -n 1)" != 0.10.8 ]; then \
        echo "The build was given uv ${found:-that does not run here}. It needs uv 0.10.8 or newer." >&2; \
        exit 1; \
    fi
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /src

# Third-party packages first, so a change to the code does not install them again. uv.lock records where the
# public index keeps each file, so the lock is exported as exact versions with their hashes and installed
# from whichever index the build is given: the same files, wherever they come from. The app's project file
# comes with the lock, because a newer uv exports for a package only where it finds that package's project.
COPY pyproject.toml uv.lock ./
COPY apps/catalog/pyproject.toml apps/catalog/
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi && \
    if [ -n "${PYTHON_INDEX}" ]; then export UV_DEFAULT_INDEX="${PYTHON_INDEX}"; fi && \
    if [ "${MICROSOFT_PACKAGES}" = index ]; then driver="--extra odbc-driver"; fi && \
    uv export --quiet --frozen --no-dev --no-emit-workspace --package catalog-app ${driver:-} \
        --output-file /tmp/locked.txt && \
    uv venv --python "$(command -v python3)" /opt/venv && \
    uv pip install --python /opt/venv/bin/python --require-hashes --no-deps --requirement /tmp/locked.txt

# Then the workspace's own packages, as wheels and not as links into /src. The app's wheel carries the UI.
COPY packages packages
COPY apps/catalog/README.md apps/catalog/
COPY apps/catalog/src apps/catalog/src
COPY --from=ui /src/apps/catalog/ui/dist apps/catalog/ui/dist
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi && \
    if [ -n "${PYTHON_INDEX}" ]; then export UV_DEFAULT_INDEX="${PYTHON_INDEX}"; fi && \
    uv export --quiet --frozen --no-dev --no-editable --no-hashes --package catalog-app \
        | grep '^\./' > /tmp/members.txt && \
    uv pip install --python /opt/venv/bin/python --no-deps --requirement /tmp/members.txt && \
    uv pip check --python /opt/venv/bin/python

# Provider plug-ins of this machine's own: whatever its plugins folder holds, which git ignores, each a
# project folder or a wheel. Nothing is resolved for them, so the locked versions above stand, and the build
# stops when a plug-in needs a package that is not there.
COPY plugins plugins
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi && \
    if [ -n "${PYTHON_INDEX}" ]; then export UV_DEFAULT_INDEX="${PYTHON_INDEX}"; fi && \
    set -- && \
    for entry in plugins/*; do \
        if [ -f "${entry}/pyproject.toml" ] || [ "${entry%.whl}" != "${entry}" ]; then set -- "$@" "./${entry}"; \
        elif [ -e "${entry}" ]; then echo "${entry} is neither a project folder nor a wheel." >&2; exit 1; fi; \
    done && \
    if [ $# -gt 0 ]; then \
        echo "plug-ins: $*" && \
        uv pip install --python /opt/venv/bin/python --no-deps --no-sources "$@" && \
        uv pip check --python /opt/venv/bin/python; \
    fi

# tiktoken downloads an encoding the first time it counts with it. Baked in, a container needs no internet
# to count tokens: the current OpenAI chat models' encoding and the one their embedding models use. Without
# them (TOKENIZER_SOURCE=none) the app estimates.
COPY tools/container/bake_tokenizer.py /tmp/bake_tokenizer.py
RUN --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export REQUESTS_CA_BUNDLE=/run/secrets/ca; fi && \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken TOKENIZER_SOURCE="${TOKENIZER_SOURCE}" \
        /opt/venv/bin/python /tmp/bake_tokenizer.py o200k_base cl100k_base

# The default model of the embedder that runs inside the app (fastembed:default). Baked in, a deployment with
# no embedding service still searches by meaning, and sends no text anywhere to do it. The files come over
# plain HTTP, from Hugging Face or from the source the build is given, and one text is embedded to see that
# they load. MODEL_SOURCE=none leaves the folder empty.
COPY tools/container/bake_model.py /tmp/bake_model.py
RUN --mount=type=secret,id=netrc,target=/root/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export REQUESTS_CA_BUNDLE=/run/secrets/ca SSL_CERT_FILE=/run/secrets/ca; fi && \
    MODEL_SOURCE="${MODEL_SOURCE}" HF_HUB_DISABLE_XET=1 HF_HUB_DISABLE_TELEMETRY=1 \
        /opt/venv/bin/python /tmp/bake_model.py /opt/fastembed && \
    chmod -R a+rX /opt/fastembed

# The Copilot runtime, which the Copilot SDK would otherwise download at a person's first request. It is
# started once here, signed in to nothing, so a build fails if it does not run on this base image. The SDK
# keeps it for the user that fetched it alone; the app runs as another, so both baked folders are made
# readable to all. The step's home is /tmp, as a container's is, so that is where it looks for a .netrc.
# COPILOT_RUNTIME_SOURCE=none leaves the folder empty, and the app then offers Copilot to nobody.
COPY tools/container/bake_copilot.py /tmp/bake_copilot.py
RUN --mount=type=secret,id=netrc,target=/tmp/.netrc \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi && \
    COPILOT_RUNTIME_SOURCE="${COPILOT_RUNTIME_SOURCE}" COPILOT_CLI_EXTRACT_DIR=/opt/copilot HOME=/tmp \
        /opt/venv/bin/python /tmp/bake_copilot.py && \
    chmod -R a+rX /opt/copilot


# ---------------------------------------------------------------- what runs
FROM base AS runtime
USER 0:0
# A mirror of Debian's packages, when the public ones cannot be reached, and where Microsoft's ODBC driver
# comes from when not from Microsoft's package repository: the address of a proxy of that repository,
# "index" for Microsoft's wheel of the driver, which the Python index holds, or "none" for no driver.
ARG DEBIAN_MIRROR
ARG MICROSOFT_PACKAGES

# Microsoft ODBC Driver 18 for SQL Server, which Azure SQL and SQL Server are reached through. Its packages
# are checked against Microsoft's signing key, kept beside this file instead of downloaded with them: the key
# of the repositories Microsoft has created since April 2025, of which Debian 13's is one. Where that
# repository is, which no tool knows by itself, is written in the apt source file kept beside the key.
# tools/container/system_packages.sh says what is installed in each case, and why libcurl is. A machine that
# keeps system packages in a repository of its own gives its sources file as the secret "apt", and apt
# reads that file alone. Installing the driver, from either place, accepts Microsoft's licence terms for
# it. The image is left with the package sources its base came with, whatever it was built from.
COPY tools/container/microsoft-2025.asc /usr/share/keyrings/microsoft-prod.asc
RUN --mount=type=bind,source=tools/container/system_packages.sh,target=/tmp/system_packages.sh \
    --mount=type=bind,source=tools/container/microsoft-prod.sources,target=/tmp/microsoft-prod.sources \
    --mount=type=secret,id=netrc,target=/etc/apt/auth.conf.d/build.conf \
    --mount=type=secret,id=apt,target=/run/secrets/apt \
    --mount=type=secret,id=ca,target=/run/secrets/ca \
    MICROSOFT_PACKAGES="${MICROSOFT_PACKAGES}" DEBIAN_MIRROR="${DEBIAN_MIRROR}" sh /tmp/system_packages.sh

COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/tiktoken /opt/tiktoken
COPY --from=build /opt/fastembed /opt/fastembed
COPY --from=build /opt/copilot /opt/copilot

# The driver loads here, or the build stops and says what is missing. One that came as a wheel is registered
# first, under the name Microsoft's package gives it.
RUN --mount=type=bind,source=tools/container/odbc_driver.py,target=/tmp/odbc_driver.py \
    MICROSOFT_PACKAGES="${MICROSOFT_PACKAGES}" /opt/venv/bin/python -B /tmp/odbc_driver.py

# The app writes under /data and nowhere else (a container can run with a read-only root filesystem and a
# writable /tmp). It runs as a user that is not root; /data also belongs to group 0, so it stays writable
# where the engine picks the user ID itself, as rootless Podman and OpenShift do.
RUN mkdir /app /data && chown 10001:0 /data && chmod 0770 /data

# Where things are inside the image, the same wherever it was built. A container downloads neither of the
# two parts it cannot keep: it counts tokens with the encodings it holds and estimates without them
# (TIKTOKEN_OFFLINE), and it starts the Copilot runtime it holds or offers Copilot to nobody
# (COPILOT_SKIP_CLI_DOWNLOAD). CATALOG_IDENTITY_MODE: a container started with nothing configured refuses
# every API request, instead of letting any caller choose a role. A local run sets "demo" itself, as
# compose.yaml does.
ENV PATH=/opt/venv/bin:${PATH} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    CATALOG_HOME=/app \
    CATALOG_DATA_DIR=/data \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    TIKTOKEN_OFFLINE=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed \
    COPILOT_CLI_EXTRACT_DIR=/opt/copilot \
    COPILOT_SKIP_CLI_DOWNLOAD=1 \
    CATALOG_IDENTITY_MODE=trusted_proxy

USER 10001:0
WORKDIR /app
EXPOSE 8080
CMD ["catalog", "serve", "--host", "0.0.0.0", "--port", "8080"]

# Last, so a new commit rebuilds nothing above. tools/image.py fills these in.
ARG REVISION=unknown
ARG VERSION=0.0.0
ARG CREATED=unknown
LABEL org.opencontainers.image.title="Intelligence Hub catalog" \
      org.opencontainers.image.description="Semantic catalog API, UI and command line" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"
