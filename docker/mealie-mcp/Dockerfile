# Mealie plus the opt-in Mealie MCP add-on. Built by .github/workflows/mealie-mcp-image.yml; by hand:
#   docker build --build-arg BASE_TAG=latest --build-arg MEALIE_MCP_REF=<upstream commit SHA or tag> \
#     -t ghcr.io/catduckgnaf/mealie-mcp:latest .
# BASE_TAG is any tag of the official Mealie image (latest, nightly); the workflow passes tag@sha256:digest
# so the base is exactly the one recorded in the labels.
ARG BASE_TAG=latest
ARG UV_VERSION=0.13.14

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv
FROM ghcr.io/mealie-recipes/mealie:${BASE_TAG} AS base

# Build stage: fetch the upstream MCP server at one exact ref and install it into its own venv with its own
# interpreter. Mealie's /opt/mealie venv (Python 3.14) is not touched.
FROM base AS build
ARG MEALIE_MCP_REF
COPY --from=uv /uv /usr/local/bin/uv
# The upstream Dockerfile and uv.lock target Python 3.12 (requires-python >=3.12), so use a uv-managed 3.12
# kept outside /root so the unprivileged Mealie user can run it.
ENV UV_PYTHON_INSTALL_DIR=/opt/mealie-mcp-python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_PROJECT_ENVIRONMENT=/opt/mealie-mcp \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
# `patch` is only needed here, to apply patches/registry.json to the upstream source; this stage is not shipped.
RUN apt-get update && apt-get install -y --no-install-recommends patch && rm -rf /var/lib/apt/lists/*
COPY patches /patches
COPY apply_patches.py /usr/local/bin/apply_patches.py
RUN set -eux; \
    test -n "$MEALIE_MCP_REF"; \
    mkdir /src; \
    curl -fsSL "https://codeload.github.com/rldiao/mealie-mcp-server/tar.gz/${MEALIE_MCP_REF}" \
        | tar -xz -C /src --strip-components=1; \
    cd /src; \
    python3 /usr/local/bin/apply_patches.py /src /patches /licenses/mealie-mcp-patches.txt; \
    test -f uv.lock; \
    test -f LICENSE; \
    uv sync --frozen --no-dev --no-editable --python 3.12; \
    /opt/mealie-mcp/bin/python --version; \
    test -x /opt/mealie-mcp/bin/mealie-mcp-server; \
    install -D -m 0644 LICENSE /licenses/mealie-mcp-server-LICENSE

FROM base
ARG BASE_TAG
ARG BASE_DIGEST=unknown
ARG MEALIE_MCP_REF=unknown
COPY --from=build /opt/mealie-mcp-python /opt/mealie-mcp-python
COPY --from=build /opt/mealie-mcp /opt/mealie-mcp
COPY --from=build /licenses /licenses
COPY --chmod=0755 entrypoint.sh /usr/local/bin/mealie-mcp-entrypoint
LABEL org.opencontainers.image.title="mealie-mcp" \
      org.opencontainers.image.description="Official Mealie image plus the opt-in rldiao/mealie-mcp-server add-on (MEALIE_MCP_ENABLE=true)" \
      org.opencontainers.image.source="https://github.com/catduckgnaf/catduck-unraid-templates" \
      net.catduck.mealie-mcp.base-tag="${BASE_TAG}" \
      net.catduck.mealie-mcp.base-digest="${BASE_DIGEST}" \
      net.catduck.mealie-mcp.mcp-ref="${MEALIE_MCP_REF}"
EXPOSE 8765
ENTRYPOINT ["/usr/local/bin/mealie-mcp-entrypoint"]
