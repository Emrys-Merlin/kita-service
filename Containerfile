# Multi-stage build: uv resolves and installs into /app/.venv in the builder, the runtime stage
# only gets that venv plus rclone (fetching from pCloud) and poppler-utils (pdftoppm). Builds with
# podman and docker:
#   podman build -f Containerfile -t kita-service .
#
# The package version normally comes from the git tag, but .git is not in the build context. CI
# passes it in instead:
#   podman build -f Containerfile --build-arg VERSION=1.2.3 --build-arg REVISION=<sha> -t kita-service .
# Without the build args (local builds) the version is the placeholder 0.0.0+unknown.

FROM python:3.14-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_DEV=1
WORKDIR /app

# Dependencies first, so this layer is cached while only the source changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# Declared here, not at the top, so a new version does not invalidate the dependency layer.
ARG VERSION=0.0.0+unknown
RUN --mount=type=cache,target=/root/.cache/uv \
    SETUPTOOLS_SCM_PRETEND_VERSION_FOR_KITA_SERVICE="$VERSION" uv sync --locked --no-editable


FROM python:3.14-slim
# rclone fetches the PDF from pCloud, pdftoppm (poppler-utils) renders its pages. ca-certificates
# for rclone's HTTPS. Debian's packages, so `podman auto-update` picks up their fixes with the
# next release.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates poppler-utils rclone \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 1000 kita \
    && useradd --system --uid 1000 --gid kita --home-dir /app --no-create-home kita \
    && mkdir -p /config /data \
    && chown kita:kita /data
COPY --from=builder --chown=kita:kita /app/.venv /app/.venv
# KITA_CONFIG: the TOML config (read-only mount). /data: state database, work files and
# rclone.conf, which rclone rewrites when it refreshes the pCloud token (so it lives on the
# writable volume, not in /config).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    KITA_CONFIG=/config/config.toml \
    KITA_DB=/data/kita-service.db \
    KITA_WORK_DIR=/data/work \
    RCLONE_CONFIG=/data/rclone.conf
VOLUME ["/config", "/data"]
USER kita
WORKDIR /app
# Last, so a new version only changes the metadata, not the cached layers above.
ARG VERSION=0.0.0+unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.title="kita-service" \
      org.opencontainers.image.description="Weekly group post helper: a PDF from pCloud becomes one Telegram post" \
      org.opencontainers.image.source="https://github.com/Emrys-Merlin/kita-service" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION"
ENTRYPOINT ["kita-service"]
# No CMD yet: `kita-service run` (the long-running service) arrives with its issue, which adds
# CMD ["run"] here.
