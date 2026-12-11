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
MCP connectors and a sandboxed shell, tuned to spend as few tokens as possible,
so a 4B model in LM Studio can plan and build real projects. Bigger models
(OpenAI, Azure) work too.

![Plan mode: the plan, HLD and LLD beside the chat](.github/screenshots/plan-mode.png)

## Quickstart

```bash
git clone https://github.com/Aakashjammula/pos-harness.git && cd pos-harness
uv sync                   # add --no-group browser to skip the browser connector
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

- **[Plan mode](docs/USAGE.md#plan-mode)** — plans with HLD, LLD and Changes docs (Mermaid diagrams), approve or revise, then build.
- **[Modes](docs/USAGE.md#modes)** — Manual, Auto (safe), Full auto and Plan: from asking before every change to never asking.
- **[Connectors](docs/USAGE.md#connectors)** — 71 one-click MCP presets (Linear, Notion, Sentry, Stripe, Supabase, Context7…), OAuth sign-in, or any custom server.
- **[Skills](docs/USAGE.md#skills)** — 21 built in, from PDF, Word, Excel and PowerPoint to TDD, code review and planning; switch each on or off, or add your own.
- **[Files changed](docs/USAGE.md#files-changed)** — exactly what a turn or a whole feature changed, file by file.
- **[Trace](docs/USAGE.md#trace)** — every step of a chat with tokens, cache hits, cost and timing.
- **[Scheduled tasks](docs/USAGE.md#scheduled-tasks)** — run a prompt daily, weekly or every few hours, read-only by default, with spending limits and optional email.
- **[Browser](docs/USAGE.md#connectors)** — a built-in browser connector that keeps your sign-ins in its own profile.

## Why use pos?

- **Token-efficient by design** — short prompts and tool descriptions, skills that load only what a task needs, one command per job. Less context spent on the harness means more left for your code.
- **Local and private** — your folder, your machine, your model. No account, no login, no telemetry.
- **Plans like an engineer** — high-level and low-level design for every change, kept in your repo as living docs.
- **Safe by default** — on Linux, shell commands run in a bubblewrap sandbox with no network; on Windows the same sandbox runs in Docker, and run natively each command asks first. Risky actions ask first, and every reply can be undone.
- **Connects to your tools** — the same remote MCP servers claude.ai uses, signed in with OAuth, plus local ones.
- **Open all the way down** — Apache-2.0, with every bundled skill under an open license.

---

## Resources

- [Usage guide](docs/USAGE.md) — install, models, modes, connectors, skills, troubleshooting.
- [Roadmap](ROADMAP.md) — what's next.
- [Changelog](CHANGELOG.md) — every release.
- [Contributing guide](CONTRIBUTING.md) — issues first, then pull requests.
- [Security policy](SECURITY.md) — report vulnerabilities privately.
- [Code of Conduct](CODE_OF_CONDUCT.md) — be kind.
- [License](LICENSE) — Apache-2.0 © Aakash Jammula and contributors; bundled skills keep their own licenses ([NOTICE](NOTICE)).
