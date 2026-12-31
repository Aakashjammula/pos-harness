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
  <img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="Python 3.12+">
  <a href="https://github.com/Aakashjammula/pos-harness/stargazers"><img src="https://img.shields.io/github/stars/Aakashjammula/pos-harness" alt="GitHub stars"></a>
</div>

<br>

**pos** is an open-source, token-efficient agent harness built for local models (`4B–35B` in llama.cpp, LM Studio, or Ollama) and cloud models (Anthropic, Gemini, OpenAI, Azure, OpenRouter, DeepSeek, Groq…). Local and private — no account, no telemetry.

![Plan mode: the plan, HLD and LLD beside the chat](.github/screenshots/plan-mode.png)

## Quickstart

```bash
git clone https://github.com/Aakashjammula/pos-harness.git && cd pos-harness
uv sync                   # optional: --no-group browser / --no-group voice
cp .env.example .env      # set LMSTUDIO_BASE_URL, OPENAI_API_KEY, etc.
uv run pos                # opens http://127.0.0.1:8000
```

- **Local models:** set `LMSTUDIO_BASE_URL=http://localhost:1234/v1` (or `llama.cpp` / `Ollama`) with ≥ 32K context. No Node.js needed.
- **Windows:** use `Copy-Item .env.example .env`, install [Git for Windows](https://git-scm.com/download/win), and use `docker compose up -d --build` for the shell sandbox ([Windows notes](docs/USAGE.md#on-windows)).
- Full setup, models, connectors, and sandbox options live in the [usage guide](docs/USAGE.md).

## What's inside

- **Isolated Chat, Code & Desktop modes + Projects** — each mode remembers its own model, thinking level, and permissions:
  - **Chat** — lightweight conversation + web, browser, MCP, skills & Projects with **Manual / Auto** permissions (no shell/write/desktop tools loaded, saving ~2k tokens/turn).
  - **Code** — folder-scoped coding agent with file/shell/git tools, bubblewrap/Docker sandbox, read-only `explore_codebase` subagent, folder trust, and full permission modes.
  - **Desktop (Linux)** — dedicated OS screen & app control with approval gates (off by default; tools load only in Desktop mode).
- **[Plan mode](docs/USAGE.md#plan-mode)** — researches read-only, writes HLD, LLD, and Changes docs (with Mermaid diagrams), and builds only after you approve.
- **33 model providers** — llama.cpp, LM Studio, Ollama, OpenAI, Azure, Claude/ChatGPT subscriptions (via Claude Code / Codex), native Anthropic & Gemini, plus 24 presets.
- **[Connectors](docs/USAGE.md#connectors), [Browser](docs/USAGE.md#connectors) & [Skills](docs/USAGE.md#skills)** — 71 remote OAuth MCP presets + 9 local `uvx`/stdio presets, built-in browser profile, and 25 toggleable skills (PDF, Office, TDD, code review…).
- **[Local Voice & Live Read Aloud](docs/USAGE.md#voice)** — private STT (**Cohere Transcribe 2 Nano** for GPU/16 GB, **TinyASR INT4** for CPU-only, plus Moonshine, Parakeet, Whisper) and live sentence-streaming TTS (**NeuTTS Mini 1** — 122 MB, ~115 ms first audio on CPU) with fast barge-in.
- **Live Artifacts, [Trace](docs/USAGE.md#trace) & [Files changed](docs/USAGE.md#files-changed)** — sandboxed HTML/SVG/Mermaid preview, per-turn diffs, step-by-step trace graph, usage stats, and live CPU/RAM/GPU monitor.
- **Automation** — slash commands (`/compact`, `/init`, `/memory`, `/review`…), [scheduled tasks](docs/USAGE.md#scheduled-tasks), [headless CLI](docs/USAGE.md#headless-runs) (`pos -p "…"`), [hooks](docs/USAGE.md#hooks), and [permission rules](docs/USAGE.md#permission-rules).

## Local Setup & RAM / VRAM Guide

Voice/TTS models lazy-load (0 MB when typing) and auto-unload after 10 min idle. **Auto** STT device keeps STT on CPU if `< 1 GB` VRAM is free; **NeuTTS Mini 1** and **TinyASR** always use **0 MB VRAM**.

| Machine | Recommended Stack | Extra Overhead *(excl. LLM)* |
|---|---|---|
| **16 GB RAM + 8 GB GPU** *(sweet spot)* | Local 4B–35B MoE + **Cohere Transcribe 2 Nano** + **NeuTTS Mini 1** | **~0.8–1.0 GB RAM**, **0–0.75 GB VRAM** |
| **8–16 GB RAM, CPU-only / tight VRAM** | Local/cloud LLM + **TinyASR INT4** (CPU) + **NeuTTS Mini 1** (CPU) | **~0.61 GB RAM**, **0 MB VRAM** |
| **Fastest live captions** | Local/cloud LLM + **Moonshine Streaming Small** + **NeuTTS Mini 1** | **~0.55 GB RAM**, **0 MB VRAM** |

<details>
<summary><b>Component memory breakdown (LLM, STT, TTS, tools)</b></summary>

| Component | Option | Disk | Active RAM | Active VRAM |
|---|---|---:|---:|---:|
| **pos server** | FastAPI + SQLite + MCP | — | ~155 MB | 0 MB |
| **Local LLM** | `4B–9B` Q4/Q8 (`llama.cpp` / LM Studio) | 3–10 GB | 0.5–1 GB | 4–7 GB |
| **Local LLM (MoE)** | `Qwen4-35B-A3B` Q4/UD (`llama.cpp`) | 16–22 GB | 10–14 GB | 6–8 GB |
| **STT** | **Cohere Transcribe 2 Nano** (`Q8_0`, GPU/16 GB) | 528 MB | ~350–600 MB | ~750 MB *(CPU fallback)* |
| **STT** | **TinyASR INT4** (CPU-only, 17× RT) | 67 MB | ~243 MB | 0 MB |
| **STT** | **Moonshine Streaming** Tiny/Small (`Q8_0`) | 50–150 MB | ~150–300 MB | 0–250 MB |
| **TTS** | **NeuTTS Mini 1** (`Q8_0`, 19× RT, ~115 ms) | 122 MB | ~212 MB | 0 MB |
| **TTS** | Phonon 40M / Supertonic 3 / Kokoro 82M | 75–250 MB | ~180–500 MB | 0 MB |
| **Voice VAD + Turn** | Silero VAD + Smart Turn v3 (ONNX) | 11 MB | ~60 MB | 0 MB |
| **Browser / MCP** | Playwright Chromium / local `uvx` servers | ~166 MB+ | ~250–400 MB / ~40–100 MB ea | 0 MB |

</details>

## Benchmarks

Evaluated on a 40-task suite (coding, multi-file debugging, PDF/Office docs, web/browser, data analysis, shell workflows).

### Cloud: pos vs Claude Code

| Model | Harness | Pass | Prompt tokens | Output tokens | 1st-turn prompt |
|---|---|---:|---:|---:|---:|
| **Claude Opus 5.6** | **pos** | **40/40** | **1.06M** *(2.2× less)* | **41k** | **6.4k** |
| Claude Opus 5.6 | Claude Code | 40/40 | 2.31M | 49k | 16.4k |
| **Claude Sonnet 5.6** | **pos** | **40/40** | **1.43M** *(1.9× less)* | **43k** | **6.5k** |
| Claude Sonnet 5.6 | Claude Code | 40/40 | 2.77M | 56k | 16.6k |
| **Claude Haiku 5.5** | **pos** | **40/40** | **2.16M** *(1.9× less)* | **92k** | **6.5k** |
| Claude Haiku 5.5 | Claude Code | 40/40 | 4.01M | 124k | 16.8k |

### Local: pos vs OpenCode, Hermes & Spark (`qwen4-35b-a3b`)

| Harness | Pass | Prompt tokens | Output tokens | Total time *(avg/task)* |
|---|---:|---:|---:|---:|
| **pos** | **40/40** *(100%)* | **~2.20M** *(55k/task)* | **~66k** | **~67 min** *(100s)* |
| Spark | 38/40 *(95.0%)* | 2.21M | 94k | 78 min *(116s)* |
| Hermes | 38/40 *(95.0%)* | 4.77M | 146k | 155 min *(233s)* |
| OpenCode | 39/40 *(97.5%)* | 6.19M | 204k | 124 min *(185s)* |

On a local 35B MoE model, pos uses **~2.8× fewer prompt tokens** and **~3× fewer output tokens** than OpenCode while finishing faster than Spark, OpenCode, and Hermes.

---

[Usage Guide](docs/USAGE.md) · [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [License (Apache-2.0)](LICENSE) ([NOTICE](NOTICE))
