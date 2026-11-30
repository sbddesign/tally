# tally-server image: Python 3.12 + uv + hledger (static Linux binary) + git (journal history).
# Build from the repo root:  docker build -f deploy/Dockerfile -t tally-server .
FROM python:3.12-slim-bookworm AS base

ARG HLEDGER_VERSION=1.51.2
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:/root/.local/bin:$PATH"

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates git tar \
 && curl -fsSL "https://github.com/simonmichael/hledger/releases/download/${HLEDGER_VERSION}/hledger-linux-x64.tar.gz" \
      | tar -xz -C /usr/local/bin hledger \
 && chmod +x /usr/local/bin/hledger && hledger --version \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /uvx /usr/local/bin/

WORKDIR /app
# Only the server side ships in the image; the agent runs on the user's machine.
COPY pyproject.toml uv.lock ./
COPY packages/tally-core/pyproject.toml packages/tally-core/
COPY packages/tally-connectors/pyproject.toml packages/tally-connectors/
COPY packages/tally-server/pyproject.toml packages/tally-server/
COPY packages/tally-agent/pyproject.toml packages/tally-agent/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package tally-server
COPY packages/tally-core packages/tally-core
COPY packages/tally-connectors packages/tally-connectors
COPY packages/tally-server packages/tally-server
COPY packages/tally-agent packages/tally-agent
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package tally-server

ENV TALLY_BIND=0.0.0.0:8420 \
    TALLY_JOURNAL_DIR=/data/journal \
    TALLY_DB=/data/tally.db \
    TALLY_SECRETS_DIR=/data/secrets \
    TALLY_INBOX_DIR=/data/inbox \
    TALLY_SCHEDULER=daily@06:30
VOLUME ["/data"]
EXPOSE 8420
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8420/healthz').status==200 else 1)"
ENTRYPOINT ["tally-server"]
CMD ["serve"]
