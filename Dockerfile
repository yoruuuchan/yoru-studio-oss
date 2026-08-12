# Exact Python patch, Debian release and multi-platform manifest digest. Update
# deliberately as a maintenance change; never let a deployment float to a new
# interpreter or OS underneath the locked application dependencies.
FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_DEFAULT_TIMEOUT=120
ARG PIP_RETRIES=5
ARG STUDIO_BUILD_COMMIT=unknown

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STUDIO_PRODUCTION_COMMIT=${STUDIO_BUILD_COMMIT} \
    PATH=/app/.venv/bin:${PATH}

LABEL org.opencontainers.image.revision=${STUDIO_BUILD_COMMIT}

WORKDIR /app

RUN groupadd --system studio \
    && useradd --system --gid studio --home-dir /var/lib/studio studio \
    && install -d -m 0750 -o studio -g studio \
        /var/lib/studio \
        /var/lib/studio/data \
        /var/lib/studio/uploads \
        /var/lib/studio/logs \
        /var/lib/studio/backups

COPY pyproject.toml uv.lock README.md ./

# uv itself is a pinned build tool. Every application dependency, including
# hashes and transitive versions, comes from uv.lock under --frozen; pip never
# resolves the project's broad pyproject ranges during an image build.
RUN python -m pip install --no-cache-dir "uv==0.11.19" \
    && UV_DEFAULT_INDEX="${PIP_INDEX_URL}" \
       uv lock --check \
    && UV_DEFAULT_INDEX="${PIP_INDEX_URL}" \
       uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY config ./config
# The deploy tree is intentionally tightened to 0640 before Docker build.
# Normalize the tracked, non-secret runtime config so the final non-root
# studio user can traverse the directory and read the example config.
RUN chmod 0755 ./config \
    && chmod 0444 ./config/config.example.toml
COPY scripts/frontend-bundle-manifest.py \
    /usr/local/lib/studio/frontend-bundle-manifest.py
RUN chmod 0444 /usr/local/lib/studio/frontend-bundle-manifest.py

# Frontend bundle must be built locally/CI and placed under
# src/studio/web/static/app BEFORE the image build. Never build it here
# (Assessment 5.3: no frontend builds on the server).
RUN UV_DEFAULT_INDEX="${PIP_INDEX_URL}" \
      uv sync --frozen --no-dev --no-editable

# Fail the build loudly if the frontend bundle is not in the INSTALLED package.
# Checking /app/src would prove nothing: the source can be present while packaging
# silently drops it. index.html alone is not enough either -- a stale or empty
# assets/ directory serves a blank page just as effectively.
RUN python /usr/local/lib/studio/frontend-bundle-manifest.py verify-installed \
      --expected-commit "${STUDIO_BUILD_COMMIT}"

USER studio

# Build-time proof that the runtime identity can read its configured TOML.
RUN test -r /app/config/config.example.toml

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).read()" || exit 1

CMD ["studio", "serve"]
