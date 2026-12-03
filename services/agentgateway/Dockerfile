ARG AGENTGATEWAY_VERSION=v1.8.1
FROM cr.agentgateway.dev/agentgateway:${AGENTGATEWAY_VERSION} AS gateway

# The gateway starts stdio targets inside this container. Trixie matches the
# upstream binary's glibc build baseline; Node and Python cover npx and uvx MCPs.
FROM node:24-trixie-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /usr/local/bin/
RUN npm install -g --ignore-scripts npm@11.21.3 && npm cache clean --force
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 gateway \
    && useradd --uid 65532 --gid 65532 --home-dir /data/mcp --no-create-home --shell /usr/sbin/nologin gateway \
    && mkdir -p /data/mcp \
    && chown -R 65532:65532 /data

COPY --from=gateway /app/agentgateway /app/agentgateway
COPY --from=busybox:1.38.0-musl /bin/busybox /usr/local/bin/busybox
COPY brave/package.json brave/package-lock.json /opt/brave/
# Only the exact built-in npm launch is rewritten; other custom launches are unchanged.
RUN npm ci --prefix /opt/brave --omit=dev --ignore-scripts --no-audit --no-fund \
    && test -f /opt/brave/node_modules/@brave/brave-search-mcp-server/dist/index.js \
    && npm cache clean --force
COPY config/config.yaml /config/config.yaml
COPY entrypoint.py cli_oauth.py cli_oauth_browser.py stdio_supervisor.py runtime_telemetry.py /app/
RUN chmod 755 /app/cli_oauth_browser.py /app/stdio_supervisor.py
COPY --chown=65532:65532 data/ /data/

ENV AGENTGATEWAY_ENV=container HOME=/data/mcp
WORKDIR /data
USER 65532:65532
# Fail the build if the upstream binary or either package runtime cannot run.
RUN /app/agentgateway --version && node --version && npm --version && uvx --version && python3 --version
ENTRYPOINT ["python3", "/app/entrypoint.py"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=5 \
    CMD ["/usr/local/bin/busybox", "wget", "-q", "-T", "4", "-O", "/dev/null", "http://127.0.0.1:15021/healthz/ready"]
