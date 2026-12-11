---
name: uv
description: Manage Python projects, dependencies, virtual environments, scripts, CLI tools, and Docker builds with Astral's uv. Use for any Python project setup, package install/upgrade, pyproject.toml, uv.lock, uvx, or pytest run.
default: on
---

# uv — Python Project & Package Manager

Follow these rules whenever working on Python projects or scripts.

## Core Rules

1. **Use `uv`, never `pip` or `venv`**: Do not run `pip install`, `python -m venv`, or `source .venv/bin/activate`.
2. **Never hand-edit `uv.lock`**: Update dependencies with `uv add`, `uv remove`, or `uv lock`.
3. **Offline sandbox**: If shell commands have no network, use `uv run --offline --no-sync <cmd>` (or `.venv/bin/<cmd>`). Do **not** retry failing `uv add` / `uv sync` / `uvx` downloads — give the user the exact command to run in their terminal, then continue.
4. **Always execute inside the env**: Run tests and code with `uv run pytest`, `uv run python ...`, not bare `python` or `pytest`.
5. **Dev tools go in dependency groups**: Use `uv add --dev` (writes `[dependency-groups]`), not `[project.optional-dependencies]`.

## Quick Command Reference

| Task | Command |
|---|---|
| New app / library / minimal project | `uv init my-app` / `uv init --lib my-lib` / `uv init --bare` |
| Pin Python version (`.python-version`) | `uv python pin 3.13` (install with `uv python install 3.13`) |
| Add runtime dependency | `uv add fastapi "pydantic>=2"` |
| Add dev or named group dependency | `uv add --dev pytest ruff` / `uv add --group docs mkdocs` |
| Add from `requirements.txt` | `uv add -r requirements.txt` |
| Remove dependency | `uv remove requests` |
| Sync `.venv` from `uv.lock` | `uv sync` (prod only: `uv sync --locked --no-dev`) |
| Upgrade one package in `uv.lock` | `uv lock --upgrade-package ruff` |
| Check lockfile is up to date (CI) | `uv lock --check` |
| Run command in project env | `uv run pytest` / `uv run python main.py` |
| Run with temporary extra package | `uv run --with httpx python script.py` |
| Run CLI tool without installing | `uvx ruff check .` / `uvx pytest` |
| Install CLI tool globally | `uv tool install ruff` (editable local CLI: `uv tool install -e .`) |
| Build wheel & sdist / publish | `uv build` / `uv publish` |

## Important Flags

- `--offline` (`UV_OFFLINE=1`): Use local cache only; never touch the network.
- `--no-sync` (`UV_NO_SYNC=1`): Run without updating `.venv` (fast & safe when offline).
- `--locked` (`UV_LOCKED=1`): Fail if `uv.lock` is missing or out of date with `pyproject.toml`.
- `--frozen` (`UV_FROZEN=1`): Use `uv.lock` as-is without checking or modifying it (best for Docker).
- `--group <name>` / `--no-group <name>` / `--no-dev`: Control which `[dependency-groups]` are installed.

## Single-File Scripts (PEP 723)

For standalone scripts without a `pyproject.toml`, declare deps inline:

```python
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx", "rich"]
# ///
import httpx
```

- Add a dep to a script: `uv add --script tool.py httpx`
- Lock a script: `uv lock --script tool.py`
- Run it: `uv run tool.py` (or `uv run --script tool.py`)

## Docker Best Practice

Install dependencies before copying source code so rebuilds stay cached:

```dockerfile
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-install-project --no-dev

COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"
CMD ["python", "-m", "myapp"]
```

## Workspaces (Monorepos)

In the root `pyproject.toml`:

```toml
[tool.uv.workspace]
members = ["packages/*"]
```

Run or sync a specific member with `--package`: `uv run --package api pytest`.

## Common Pitfalls

- **`uv run` tries to download in offline sandbox**: Pass `--offline --no-sync`, or run `.venv/bin/pytest` directly.
- **Wrong Python version**: Check `.python-version` and `requires-python` in `pyproject.toml`; pin with `uv python pin <ver>`.
- **Editable local package not importable**: Ensure `[build-system]` is present in `pyproject.toml` (or run `uv init --package`) and re-sync with `uv sync`.
