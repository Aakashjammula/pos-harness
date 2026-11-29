# Changelog

All notable changes to pos. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (while the major version is 0, a
minor bump can include breaking changes).

## [0.6.1] — 2026-11-29

A security patch: dependency upgrades only, no changes to how pos works.

### Security
- Upgraded dependencies with known vulnerabilities: pypdf 7.2, Pillow 13.0,
  langgraph 1.2.24, langgraph-checkpoint-sqlite 3.1.3, langgraph-sdk 0.4.14,
  certifi, soupsieve, pyasn1, wcmatch, and Next.js 16.4.6 (plus sharp and
  source-map-js) for the UI build.

## [0.6.0] — 2026-11-29

Plan mode, a connector catalog, curated skills, and a security hardening pass.

### Added
- **Plan mode.** Read-only research, then a plan with **HLD**, **LLD** and a
  before → after **Changes** doc (Mermaid diagrams), shown beside the chat.
  Approve to build (Auto or ask-each-step) or keep planning with feedback.
  New projects get Plan · HLD · LLD; existing ones also get Changes.
- **Features.** Every approved plan is a feature, with its docs and status;
  mark it done or abandon it. Design docs live in `docs/design/` and
  `docs/features/`, or privately in pos's data folder per project.
- **Files changed** — per turn, per feature, or against git, with diffs.
- **Full auto** mode — never asks (the sandbox stays on); warns every time
  it's turned on and is never remembered. Auto is now **Auto (safe)**.
- **Connector catalog** — 71 verified remote MCP presets in Settings →
  Plugins, with logos, categories and search; one-click add and OAuth
  sign-in; client ID/secret for services without dynamic registration.
- **Plugins page** redesigned like claude.ai: your plugins, then the catalog.
- **17 curated skills** — TDD, verification, planning, brainstorming, code
  review, architecture, MCP building, web-app testing, skill creation, data
  analysis, statistics, charts, SQL, finance, task management — and
  **on/off switches** per skill.
- **Personal skills folder** `~/.config/pos/skills` that overrides built-ins.
- Mermaid diagrams render in chat and plan docs.

### Changed
- **pdf, docx, xlsx and pptx skills rewritten** as pos's own, open-source
  skills (see `docs/clean-room.md`).
- Prompts trimmed for small local models: ~40% fewer tokens per request in
  plan mode, shorter tool descriptions everywhere; smaller shell output on
  small context windows.
- The agent is told plainly the sandbox has no network, and failed installs
  get a hint — no more hunting for packages.
- Skills' scripts get pos's own Python (read-only) inside the sandbox, so
  pypdf, openpyxl, python-docx and python-pptx work on Linux.
- A plan answer is its own message; steps' text stays in separate paragraphs.

### Security
- Per-install API token on every route (cookie), file routes limited to
  opened folders, one shared list of secret files.
- `.git/hooks`, `.git/config`, editor task files and `AGENTS.md` can't be
  changed without asking, in any mode; read-only in the sandbox.
- Connectors can't declare their own tools read-only; Auto (safe) asks before
  fetching from new sites.
- pos's data folder hidden from the sandbox; OAuth tokens bound to the
  server URL; stricter URL checks; safer `/mcp/check`.
- Answering an approval after switching modes always applies your answer.

### Fixed
- Signed-in connectors no longer ask to sign in again after a restart
  (token expiry kept; refresh before expiry; one refresh at a time; the
  server's real token endpoint saved with the sign-in or looked up, instead
  of a guessed `/token`).

## [0.5.0] — 2026-11-28

Safety and connectors.

### Added
- Shell commands run in a **bubblewrap sandbox** (only the open folder is
  writable, no network, home folder hidden).
- **Approvals** before shell commands and deletes; **Manual / Auto** modes.
- **Undo** a reply's file changes (per-turn snapshots).
- Summarize long chats at 65% of the model's context window.
- **Custom connectors** from the UI, with OAuth sign-in; Tavily and SearXNG
  search connectors; a switch to watch the agent's browser.
- **Attach files and images**; more `/` commands, skills as commands.
- Real cache numbers from LM Studio; per-round speed; titles without a model
  call; each model offers only its real thinking levels.

### Changed
- Skills and memory work like Claude Code's — nothing mounted into your folder.

## [0.4.0] — 2026-10-03

Files.

### Added
- VS Code-style **file panel** beside the chat, with a code view and a
  sandboxed HTML preview.
- **@-mentions** of files and **/ commands** in the message box.
- **Stop** a reply mid-way (button or Esc).
- Context length read from LM Studio.

### Changed
- README rewritten around setup from a clone, with screenshots.

## [0.3.0] — 2026-09-24

pos becomes a local coding agent.

### Removed
- **Breaking:** the voice agent and the multi-user backend (Postgres, auth).

### Added
- Text agent built on LangChain and deepagents, working inside one folder.
- Global **skills** and **AGENTS.md** memory.
- New UI around folders, a trace view and settings.
- Packaged as a single command (`pos`), no Node at runtime; Docker image.
- Any model: OpenAI, Azure and LM Studio, detected from your keys, with
  rates looked up automatically.
- Tool calls and results shown inline as they happen.

## [0.2.0] — 2026-09-22

Multi-user platform (since removed in 0.3.0).

### Added
- Postgres, Docker Compose, and per-user data.
- Sign-in with magic links and passwords; device sessions; account export
  and deletion.
- Encrypted per-user provider credentials; a tool registry with per-user
  tool settings.
- Text chat streaming over SSE; model listing per provider key.

## [0.1.0] — 2026-09-16

Voice agent (since removed in 0.3.0).

### Added
- Local speech-to-speech voice agent with voice activity detection, wake
  word and push-to-talk.
- Browser and CLI clients over WebSockets; text mode.
- Seven LLM providers (local, OpenAI, Azure, Anthropic, Gemini, Bedrock,
  OpenRouter), token and cost reporting, context-window lookup.
- Session history with titles, resume and delete.

[0.6.1]: https://github.com/Aakashjammula/pos-harness/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/Aakashjammula/pos-harness/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Aakashjammula/pos-harness/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Aakashjammula/pos-harness/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Aakashjammula/pos-harness/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Aakashjammula/pos-harness/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Aakashjammula/pos-harness/releases/tag/v0.1.0
