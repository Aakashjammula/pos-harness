<div align="center">
  <a href="docs/USAGE.md">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset=".github/logo-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset=".github/logo-light.svg">
      <img alt="pos logo" src=".github/logo-light.svg" width="30%">
    </picture>
  </a>
</div>

<div align="center">
  <h3>The agent harness for local models.</h3>
</div>

<div align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License"></a>
  <a href="https://github.com/Aakashjammula/pos-harness/actions/workflows/tests.yml"><img src="https://github.com/Aakashjammula/pos-harness/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="CHANGELOG.md"><img src="https://img.shields.io/github/v/tag/Aakashjammula/pos-harness?label=version" alt="Version"></a>
  <img src="https://img.shields.io/badge/python-3.14%2B-blue" alt="Python 3.14+">
  <a href="https://github.com/Aakashjammula/pos-harness/stargazers"><img src="https://img.shields.io/github/stars/Aakashjammula/pos-harness" alt="GitHub stars"></a>
</div>

<br>

pos is an open-source agent harness — the loop, tools, skills and guardrails
around a model — built for the models you run yourself. Plan mode, skills,
Chat & Code modes, Projects, MCP connectors and a sandboxed shell, tuned to
spend as few tokens as possible, so a 4B–35B local model in llama.cpp,
LM Studio or Ollama can plan and build real projects. Cloud models (Anthropic,
Google Gemini, OpenAI, Azure, OpenRouter, DeepSeek, Groq…) work too.

![Plan mode: the plan, HLD and LLD beside the chat](.github/screenshots/plan-mode.png)

## Quickstart

```bash
git clone https://github.com/Aakashjammula/pos-harness.git && cd pos-harness
uv sync                   # add --no-group browser / --no-group voice to skip the browser connector / local mic input
cp .env.example .env      # choose your model, below
uv run pos                # opens http://127.0.0.1:8000
```

In `.env`, fill in one provider. For LM Studio the server address is all it
needs, and the model picker lists whatever LM Studio has loaded:

```env
LMSTUDIO_BASE_URL=http://localhost:1234/v1
```

For OpenAI set `OPENAI_API_KEY`; for Azure, `AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_API_KEY` and `POS_MODEL` (the deployment name). Comment out
the Azure lines in `.env` if you don't use it.

No Node.js needed. The browser connector uses a Chrome, Chromium or Edge
you already have.

On Windows, use `Copy-Item .env.example .env`, and install
[Git for Windows](https://git-scm.com/download/win) so the agent gets a bash
shell. For the shell sandbox on Windows, run `docker compose up -d --build`
instead ([Windows notes](docs/USAGE.md#on-windows)).

Click **Open folder**, pick a project and start chatting. The
[usage guide](docs/USAGE.md) covers models, connectors, skills and the sandbox.

> [!TIP]
> For anything bigger than a small fix, switch the mode to **Plan**. pos
> researches read-only, writes a plan with HLD, LLD and a before → after
> Changes doc, and builds only when you approve.

> [!TIP]
> Running a small local model? Load it in LM Studio with at least a 32K
> context window — pos keeps its prompts small so a 4B model can plan and
> build real projects.

## What's inside

- **Chat & Code modes + Projects** — switch between general Chat (with Claude-style Projects for shared instructions & reference files) and Code mode (folder-scoped agent).
- **Live Artifacts** — sandboxed in-app preview for HTML, SVG, and Mermaid diagrams with Code/Preview toggle, Copy, and Download.
- **33 model providers** — built-in llama.cpp, LM Studio, Ollama, OpenAI, and Azure, your own Claude or ChatGPT plan (through Claude Code or Codex), plus a searchable catalog with native Anthropic (Claude) & Google Gemini and 24 one-click cloud/local presets.
- **[Plan mode](docs/USAGE.md#plan-mode)** — plans with HLD, LLD and Changes docs (Mermaid diagrams), approve or revise, then build.
- **[Modes](docs/USAGE.md#modes) & Folder Trust** — Manual, Auto (safe), Full auto and Plan, plus per-folder trust prompts that lock untrusted repos to Manual + Offline and ignore repo `AGENTS.md`.
- **Slash commands & Search** — `/compact [focus]`, `/init`, `/memory` (in-app `AGENTS.md` editor), `/doctor`, `/projects`, `/review`, [your own commands](docs/USAGE.md#custom-commands), and instant search across all chats.
- **Explore subagent** — isolated read-only `explore_codebase` tool that keeps main context clean on 32K–64K local models.
- **[Connectors](docs/USAGE.md#connectors)** — 71 remote MCP presets (OAuth) + 9 local `uvx`/stdio presets (PostgreSQL, SQLite, Docker, Gmail, Obsidian, Blender, Git, Fetch, Time), or any custom server.
- **[Skills](docs/USAGE.md#skills)** — 25 built in (PDF, Word, Excel, PowerPoint, `uv`, `yt-dlp`, TDD, code review, planning…); switch each on or off, or add your own.
- **[Files changed](docs/USAGE.md#files-changed)** — exactly what a turn or a whole feature changed, file by file.
- **[Trace](docs/USAGE.md#trace) & Usage** — step-by-step trace graph, per-chat persistent usage stats, calendar activity heatmap, model breakdown, and JSON session export.
- **[Scheduled tasks](docs/USAGE.md#scheduled-tasks)** — run a prompt daily, weekly or every few hours, read-only by default, with spending limits and optional email.
- **System monitor** — live CPU, RAM, and GPU usage + VRAM process breakdown in the sidebar footer, plus a **Settings → System** hardware tab. **Live usage** there turns it off.
- **Voice input** — click-to-talk mic button in the composer backed by local private speech-to-text (`transcribe.cpp`, installed by default; Cohere Transcribe 2 Nano or another model from Settings → Voice input) or browser speech, with optional local recording archive (blocked from agent tools).
- **[Voice mode & read aloud](docs/USAGE.md#voice)** — hands-free conversation in a chat, and replies spoken by a local text-to-speech model.
- **[Headless runs](docs/USAGE.md#headless-runs)** — `pos -p "…"` for scripts, with piped input and JSON output.
- **[Hooks](docs/USAGE.md#hooks) & [permission rules](docs/USAGE.md#permission-rules)** — run your own commands on agent events, and always allow or deny command patterns.
- **[Browser](docs/USAGE.md#connectors)** — a built-in browser connector that keeps your sign-ins in its own profile.
- **[Desktop control](docs/USAGE.md#desktop-control-linux)** — the agent reads and uses the apps open on your Linux desktop, with your approval. Off by default.

## Why use pos?

- **Token-efficient by design** — short prompts and tool descriptions, skills that load only what a task needs, one command per job. Less context spent on the harness means more left for your code.
- **Local and private** — your folder, your machine, your model. No account, no login, no telemetry.
- **Plans like an engineer** — high-level and low-level design for every change, kept in your repo as living docs.
- **Safe by default** — on Linux, shell commands run in a bubblewrap sandbox with no network; on Windows the same sandbox runs in Docker, and run natively each command asks first. Risky actions ask first, and every reply can be undone.
- **Connects to your tools** — the same remote MCP servers claude.ai uses, signed in with OAuth, plus local ones.
- **Open all the way down** — Apache-2.0, with every bundled skill under an open license.

## Benchmarks

Evaluated on a 40-task harness suite covering coding, hard multi-file debugging, PDF/Office documents, web search & browsing, data analysis, shell workflows, and multi-step tasks.

### Cloud: pos vs Claude Code

| Model | Harness | Pass | Prompt tokens | Output tokens | 1st-turn prompt |
|---|---|---:|---:|---:|---:|
| **Claude Opus 5.6** | **pos** | **40/40** | **1.06M** *(2.2× less)* | **41k** | **6.4k** |
| Claude Opus 5.6 | Claude Code | 40/40 | 2.31M | 49k | 16.4k |
| **Claude Sonnet 5.6** | **pos** | **40/40** | **1.43M** *(1.9× less)* | **43k** | **6.5k** |
| Claude Sonnet 5.6 | Claude Code | 40/40 | 2.77M | 56k | 16.6k |
| **Claude Haiku 5.5** | **pos** | **40/40** | **2.16M** *(1.9× less)* | **92k** | **6.5k** |
| Claude Haiku 5.5 | Claude Code | 40/40 | 4.01M | 124k | 16.8k |

pos matches Claude Code's 40/40 pass rate across Haiku, Sonnet, and Opus while spending ~2× fewer prompt tokens (~6.5k vs ~16.6k turn-1 system/tool overhead).

### Local: pos vs OpenCode, Hermes & Spark (`qwen4-35b-a3b`)

| Harness | Pass | Prompt tokens | Output tokens | Total time *(avg/task)* |
|---|---:|---:|---:|---:|
| **pos** | **37/40** *(92.5%)* | **2.17M** | **64k** | **53 min** *(80s)* |
| Spark | 38/40 *(95.0%)* | 2.21M | 94k | 78 min *(116s)* |
| Hermes | 38/40 *(95.0%)* | 4.77M | 146k | 155 min *(233s)* |
| OpenCode | 39/40 *(97.5%)* | 6.19M | 204k | 124 min *(185s)* |

On a local 35B MoE model, pos uses **2.85× fewer prompt tokens** and **3.2× fewer output tokens** than OpenCode, finishing **1.5×–2.9× faster** than Spark, OpenCode, and Hermes.

---

## Resources

- [Usage guide](docs/USAGE.md) — install, models, modes, connectors, skills, troubleshooting.
- [Roadmap](ROADMAP.md) — what's next.
- [Changelog](CHANGELOG.md) — every release.
- [Contributing guide](CONTRIBUTING.md) — issues first, then pull requests.
- [Security policy](SECURITY.md) — report vulnerabilities privately.
- [Code of Conduct](CODE_OF_CONDUCT.md) — be kind.
- [License](LICENSE) — Apache-2.0 © Aakash Jammula and contributors; bundled skills keep their own licenses ([NOTICE](NOTICE)).
