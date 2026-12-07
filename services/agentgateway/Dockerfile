# Denkzeug native gateway: pi-messages + OpenAI-compat LLM router + MCP federation.
# Node 24 runs the TypeScript gateway (built-in node:sqlite, @earendil-works/pi-ai)
# plus npx/uvx runtimes for managed stdio MCP targets and cli_oauth.py.
FROM node:24-trixie-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /usr/local/bin/
RUN npm install -g --ignore-scripts npm@11.21.3 && npm cache clean --force
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 gateway \
    && useradd --uid 65532 --gid 65532 --home-dir /data/mcp --no-create-home --shell /usr/sbin/nologin gateway \
    && mkdir -p /data/mcp /app \
    && chown -R 65532:65532 /data

COPY brave/package.json brave/package-lock.json /opt/brave/
# Fast-path for the built-in Brave Search stdio target.
RUN npm ci --prefix /opt/brave --omit=dev --ignore-scripts --no-audit --no-fund \
    && test -f /opt/brave/node_modules/@brave/brave-search-mcp-server/dist/index.js \
    && npm cache clean --force

WORKDIR /app
COPY package.json package-lock.json tsconfig.json /app/
RUN npm ci --ignore-scripts --no-audit --no-fund && npm cache clean --force
COPY src/ /app/src/
RUN npm run build && npm prune --omit=dev && rm -rf /app/src /app/tsconfig.json

COPY cli_oauth.py cli_oauth_browser.py /app/
RUN chmod 755 /app/cli_oauth_browser.py
COPY --chown=65532:65532 data/ /data/

ENV AGENTGATEWAY_ENV=container HOME=/data/mcp
WORKDIR /data
USER 65532:65532
RUN node --version && npm --version && uvx --version && python3 --version && test -f /app/dist/index.js
ENTRYPOINT ["node", "/app/dist/index.js"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=5 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:15021/healthz/ready',{signal:AbortSignal.timeout(4000)}).then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
