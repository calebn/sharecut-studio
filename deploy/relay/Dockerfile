FROM python:3.11-slim

WORKDIR /app

# Pin relay runtime dependencies to exact uv.lock versions (#3710).
# Remove opentelemetry-api<1.46 cap when supported FastAPI releases can use the 1.46 API (#5314).
RUN pip install --no-cache-dir \
    "fastapi==0.165.1" \
    "opentelemetry-api==1.45.3" \
    "uvicorn[standard]==0.55.0" \
    "websockets==17.4" \
    "filelock==4.3.2" \
    "cryptography==51.0.1"

ARG PODCAST_RELAY_VERSION=
ARG PODCAST_RELAY_GIT_SHA=
ENV PODCAST_RELAY_VERSION=${PODCAST_RELAY_VERSION}
ENV PODCAST_RELAY_GIT_SHA=${PODCAST_RELAY_GIT_SHA}

# Relay package + the FOSS util modules it imports (rate limits, body caps, proxy path checks,
# shared guest WebSocket protocol limits, and the tunnel frame/claim package util/relay_protocol).
# util/__init__.py pulls review/text, so copy those too.
COPY src/podcast_mcp/__init__.py podcast_mcp/__init__.py
COPY src/podcast_mcp/settings.py podcast_mcp/settings.py
COPY src/podcast_mcp/util/__init__.py podcast_mcp/util/__init__.py
COPY src/podcast_mcp/util/review.py podcast_mcp/util/review.py
COPY src/podcast_mcp/util/text.py podcast_mcp/util/text.py
COPY src/podcast_mcp/util/rate_limit.py podcast_mcp/util/rate_limit.py
COPY src/podcast_mcp/util/rate_limit_http.py podcast_mcp/util/rate_limit_http.py
COPY src/podcast_mcp/util/file_locks.py podcast_mcp/util/file_locks.py
COPY src/podcast_mcp/util/host_platform.py podcast_mcp/util/host_platform.py
COPY src/podcast_mcp/util/body_limits.py podcast_mcp/util/body_limits.py
COPY src/podcast_mcp/util/proxy_paths.py podcast_mcp/util/proxy_paths.py
COPY src/podcast_mcp/util/ws_limits.py podcast_mcp/util/ws_limits.py
COPY src/podcast_mcp/util/ws_delivery.py podcast_mcp/util/ws_delivery.py
COPY src/podcast_mcp/util/diagnostics_bundle_contract.py podcast_mcp/util/diagnostics_bundle_contract.py
COPY src/podcast_mcp/util/sqlite_tx.py podcast_mcp/util/sqlite_tx.py
COPY src/podcast_mcp/util/sqlite_open.py podcast_mcp/util/sqlite_open.py
COPY src/podcast_mcp/util/sqlite_wal.py podcast_mcp/util/sqlite_wal.py
COPY src/podcast_mcp/util/relay_protocol/ podcast_mcp/util/relay_protocol/
COPY src/podcast_relay/ podcast_relay/
COPY deploy/relay/VERSION podcast_relay/VERSION

EXPOSE 8081

ENV PODCAST_RELAY_HOST=0.0.0.0
ENV PODCAST_RELAY_PORT=8081

CMD ["python", "-m", "podcast_relay.app"]
