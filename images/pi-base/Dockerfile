# "Plain Docker" pattern from https://pi.dev/docs/latest/containerization
FROM node:24-bookworm-slim

# Tooling shared by every agent set. Keep Python and browser installations outside
# /root: the broker runs project agents as an unprivileged user with HOME=/workspace.
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/
# Node's bundled npm lags behind security fixes in the supported npm 11 line.
RUN npm install -g --ignore-scripts npm@11.21.3 && npm cache clean --force
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_BIN_DIR=/usr/local/bin \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers

RUN apt-get update \
  && apt-get upgrade -y --no-install-recommends \
  && apt-get install -y --no-install-recommends \
      bash ca-certificates curl git ripgrep build-essential pkg-config \
  && rm -rf /var/lib/apt/lists/*

# The workspace targets Python 3.13. --default also exposes python and python3.
RUN uv python install --default 3.13 \
  && uv cache clean

# Match services/frontend/package-lock.json. Preinstall both Chromium and its OS
# libraries/fonts so browser tests need no privileged apt install at runtime.
ARG PLAYWRIGHT_VERSION=1.65.1
RUN npm install -g --ignore-scripts playwright@${PLAYWRIGHT_VERSION} \
  && playwright install --with-deps chromium \
  && chmod -R a+rX /opt/python /opt/playwright-browsers \
  && npm cache clean --force \
  && rm -rf /var/lib/apt/lists/*

# Keep only the pinned catalog and fixed installer in the image. The broker
# prepares verified, immutable CLI volumes before advertising agent readiness.
# Runtime mounts are read-only; no app downloads or extra capabilities in turns.
COPY artcraft/ /usr/local/lib/nautionette/artcraft/

# Pi updates must not invalidate the much larger Chromium/OS dependency layer.
RUN npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.5.2 \
  && npm cache clean --force
# Verify Pi's public SDK and host dependencies without installing duplicate peers.
# Third-party packages must support Pi 1.0's exports (see docs/pi-packages.md).
COPY verify-pi-runtime.mjs /usr/local/lib/nautionette/verify-pi-runtime.mjs
RUN node /usr/local/lib/nautionette/verify-pi-runtime.mjs

# Model traffic goes to agentgateway's OpenAI-compatible endpoint, so no
# provider key ever enters this container.
ENV PI_OFFLINE=1 \
    PI_SKIP_VERSION_CHECK=1 \
    PI_TELEMETRY=0 \
    PI_CODING_AGENT_DIR=/root/.pi/agent

# The whole contract of a run: AGENT_JOB in, NDJSON out, then the container exits.
COPY brand.json /usr/local/lib/nautionette/brand.json
COPY agent-run.mjs /usr/local/lib/nautionette/agent-run.mjs
COPY telemetry.mjs /usr/local/lib/nautionette/telemetry.mjs
COPY trace-fetch.mjs /usr/local/lib/nautionette/trace-fetch.mjs
COPY project-git.mjs /usr/local/lib/nautionette/project-git.mjs
COPY context-usage.mjs /usr/local/lib/nautionette/context-usage.mjs
COPY chat-control.mjs /usr/local/lib/nautionette/chat-control.mjs
COPY chat-recovery.mjs /usr/local/lib/nautionette/chat-recovery.mjs
COPY chat-compaction-extension.mjs /usr/local/lib/nautionette/chat-compaction-extension.mjs
COPY chat-files.mjs /usr/local/lib/nautionette/chat-files.mjs
COPY chat-session.mjs /usr/local/lib/nautionette/chat-session.mjs
COPY session-sync.mjs /usr/local/lib/nautionette/session-sync.mjs
COPY chat-session-extension.mjs /usr/local/lib/nautionette/chat-session-extension.mjs
COPY tool-context.mjs /usr/local/lib/nautionette/tool-context.mjs
COPY image-context.mjs /usr/local/lib/nautionette/image-context.mjs
COPY mcp-app-events.mjs /usr/local/lib/nautionette/mcp-app-events.mjs
COPY package-install.mjs /usr/local/lib/nautionette/package-install.mjs
COPY package-runtime.mjs /usr/local/lib/nautionette/package-runtime.mjs
RUN printf '#!/bin/sh\nexec node /usr/local/lib/nautionette/agent-run.mjs "$@"\n' \
      > /usr/local/bin/agent-run \
  && chmod +x /usr/local/bin/agent-run
RUN chmod 755 /root

# Agent sets extend this image: extensions under /root/.pi/agent/extensions,
# auto-discovered by pi, plus whatever packages that set needs.
WORKDIR /workspace
ENTRYPOINT ["agent-run"]
