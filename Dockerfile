FROM node:24-bookworm-slim AS base
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git python3 ripgrep fd-find \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/fdfind /usr/local/bin/fd
ARG BOX_UID=1000
ARG BOX_GID=1000
# Match the host user so edits to bind-mounted project files keep their owner.
RUN set -eu; \
    if ! getent group "$BOX_GID" >/dev/null; then \
        groupadd -g "$BOX_GID" boxgroup; \
    fi; \
    usermod -u "$BOX_UID" -g "$BOX_GID" -d /agent-data node; \
    mv /home/node /agent-data; \
    ln -s /agent-data /home/node; \
    chown "$BOX_UID:$BOX_GID" /agent-data
# Host authentication and relay implementation stay outside the image.
COPY runtime/guest.mjs runtime/start.mjs runtime/control.mjs \
     runtime/protocol.mjs runtime/guest-relay.mjs runtime/agent-config.mjs \
     runtime/tool-config.mjs runtime/json-settings.mjs /opt/agentbox/runtime/
COPY runtime/tools/host-tools.mjs runtime/tools/server-instructions.md \
     runtime/tools/request-directory-access.md runtime/tools/run-host-command.md \
     /opt/agentbox/runtime/tools/
# Settings, logins, sessions, caches, and ordinary temporary files all live in
# this persistent mount. /home/node remains an alias for older saved paths.
ENV HOME=/agent-data \
    XDG_CONFIG_HOME=/agent-data/.config \
    XDG_CACHE_HOME=/agent-data/.cache \
    XDG_DATA_HOME=/agent-data/.local/share \
    XDG_STATE_HOME=/agent-data/.local/state \
    TMPDIR=/agent-data/tmp \
    PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /agent-data/tmp /agent-data/work \
    && chown "$BOX_UID:$BOX_GID" /agent-data/tmp /agent-data/work
WORKDIR /agent-data/work

FROM base AS pi
RUN npm install -g --ignore-scripts @earendil-works/pi-coding-agent && pi --version
USER node

FROM base AS codex
RUN npm install -g @openai/codex && codex --version
USER node

FROM base AS claude
RUN npm install -g @anthropic-ai/claude-code && claude --version
USER node
