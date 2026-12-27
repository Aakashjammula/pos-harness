# Build context is the repo root.
#
# There is no Node stage: the UI is built ahead of time with
# `npm run build:app` and committed to src/pos/static/, so this image
# only has to install Python dependencies and copy the source.
#
# Also the way to run pos sandboxed on Windows (docker-compose.yml): the
# agent's commands run inside the container, and inside it in bubblewrap,
# the same sandbox as on Linux. A container has no display, so the native
# folder picker cannot open; the workspace you mount is the folder.

FROM python:3.14-slim AS builder
# Pinned rather than :latest, per Astral's Docker guide -- a moving uv is a
# moving build.
COPY --from=ghcr.io/astral-sh/uv:0.9.9 /uv /uvx /bin/

# The cache and the target venv are on different filesystems once a cache
# mount is involved, so hardlinking fails; copying silences the warning.
ENV UV_LINK_MODE=copy

WORKDIR /app

# Dependencies first, without the project: they change rarely, so this layer
# is reused across source edits.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=README.md,target=README.md \
    uv sync --frozen --no-install-project --no-dev --compile-bytecode --extra browser

COPY . /app/
# With the browser connector's Playwright package (the `browser` extra).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --compile-bytecode --extra browser
# Built from a Windows checkout, shell scripts can arrive with CRLF line
# endings, and bash then fails on `$'\r'`.
RUN find /app/skills -name '*.sh' -exec sed -i 's/\r$//' {} +


FROM python:3.14-slim

# git because the agent shells out to it; bubblewrap for the shell sandbox
# (sandbox.py) -- without it every command would run unsandboxed in the
# container, able to read the API keys from /proc/1/environ.
#
# DOC_TOOLS=1 adds what the document skills use beyond Python: LibreOffice
# (convert, recalculate), poppler (render), pandoc and tesseract (OCR).
# About 600 MB, so off unless asked for (POS_DOC_TOOLS=1 in .env).
#
# Chromium for the browser connector. Settings → "Show the browser window"
# opens it on your desktop (docker-compose.yml shares the display).
ARG DOC_TOOLS=0
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates bubblewrap \
        chromium \
    && if [ "$DOC_TOOLS" = "1" ]; then \
        apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc libreoffice-impress \
            poppler-utils pandoc tesseract-ocr; \
    fi \
    && rm -rf /var/lib/apt/lists/*

# Codex, for the ChatGPT plan provider (POS_CODEX=1 in .env). Pinned: pos uses
# a part of it that OpenAI still calls experimental.
ARG CODEX=0
ARG CODEX_VERSION=0.180.0
RUN if [ "$CODEX" = "1" ]; then \
        python -c "import platform, tarfile, urllib.request as u; \
url = 'https://github.com/openai/codex/releases/download/rust-v$CODEX_VERSION/codex-package-%s-unknown-linux-musl.tar.gz' % platform.machine(); \
tarfile.open(fileobj=u.urlopen(url), mode='r|gz').extractall('/opt/codex', filter='data')" \
        && ln -s /opt/codex/bin/codex /usr/local/bin/codex && codex --version; \
    fi

# Claude Code, for the Claude plan provider (POS_CLAUDE_CODE=1 in .env). Its
# installer, run further down as the app user, needs curl.
ARG CLAUDE_CODE=0
RUN if [ "$CLAUDE_CODE" = "1" ]; then \
        apt-get update && apt-get install -y --no-install-recommends curl \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# uid 1000 matches a typical host user, so files the agent writes into the
# mounted workspace belong to you rather than to root.
RUN useradd --create-home --uid 1000 app

COPY --from=builder --chown=app:app /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    POS_DATA_DIR=/data \
    POS_ROOT_DIR=/workspace

RUN mkdir -p /data /workspace /home/app/.config/pos \
    && chown -R app:app /data /workspace /home/app/.config
USER app

# From Anthropic's own installer. You sign in inside the container; the logins
# sit in the data volume, so they survive a rebuild.
RUN if [ "$CLAUDE_CODE" = "1" ]; then \
        curl -fsSL https://claude.ai/install.sh -o /tmp/install.sh \
        && bash /tmp/install.sh && rm /tmp/install.sh && "$HOME/.local/bin/claude" --version; \
    fi
ENV PATH="/home/app/.local/bin:$PATH" \
    CLAUDE_CONFIG_DIR=/data/claude \
    CODEX_HOME=/data/codex
RUN mkdir -p /data/claude /data/codex
WORKDIR /app

EXPOSE 8000
# The folders again: a data volume from before they existed has neither, and
# Codex refuses to start (or sign in) without its own.
CMD ["sh", "-c", "mkdir -p /data/claude /data/codex && exec uvicorn pos.app:app --host 0.0.0.0 --port 8000"]
