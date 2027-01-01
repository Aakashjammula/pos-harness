# Changelog

All notable changes to pos. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (while the major version is 0, a
minor bump can include breaking changes).

## [Unreleased]

### Changed
- **Recents by date** — chats in Chat and Desktop mode are listed under Today, Yesterday, Previous 7 days, Previous 30 days and then their month, with each chat's date and time on hover.
- **Greeting-only chats** — a chat that starts with only "hi" is called "New chat" without a model call, and is named once its next message says what it is about. A name you gave it stays.

### Fixed
- **The bubble closes again** — it hides when you come back to the pos page (once a reply it shows has ended) and when you leave desktop mode, instead of staying over every window. It still opens when you leave the page; only its × or `pos bubble --stop` keeps it closed.
- **Claude plan sends nothing extra** — the Claude Code pos starts has telemetry, error reporting, feedback, update checks and feature flags off, and no longer makes an extra Haiku call to name each session.

## [0.7.0] - 2026-12-31

### Added
- **Desktop control (Linux)** — a built-in `desktop` connector that reads and uses the apps open on your desktop: it lists an app's controls by number, then presses and types by name, without screenshots or moving your mouse. For games and apps that name nothing it looks at the screen and uses the mouse and keyboard, with close-ups for small text, and rules it follows by itself in games too fast for a model; the best ones are remembered for each game. It can also circle things on your screen to show you where to click. `pos stop` ends whatever it is doing. Your own limits: guide only, private apps, one app or half the screen, and mouse speed. It stops while the screen is locked. Off until switched on in Settings → Plugins. Payments, credentials and terminals ask in every mode; password managers, permission dialogs and pos itself are off limits.
- **Desktop mode and the bubble (Linux)** — a third mode beside Chat and Code for using your apps, with its own list of chats, and a small window that floats over them and opens by itself when you leave the page or give pos a task (or with `pos bubble`): type or speak, watch what pos is doing, change its course or stop it, and answer approvals without going back to the page. Plain commands such as "scroll down" or "new tab" run at once, without a model; so do "show numbers" and "click 7", and routines you save. It can read replies out loud, and on KDE Meta+Shift+Backspace stops pos from any app. Notes for an app are passed to the model when it uses that app.
- **Chat names** — a model names each new chat in a few words, in place of its first message: a small model of the same provider (Haiku for Claude), or your local model once it has replied. A name you give stays, and the ✦ button beside it while you rename writes one from the whole chat.
- **Claude and ChatGPT plan providers** — chat on your own Claude or ChatGPT subscription through the Claude Code or Codex you installed and signed in to. pos's own tools, approvals and sandbox stay in charge, and pos never sees the login. Off until switched on in Settings → Providers; optional in the Docker image (`POS_CLAUDE_CODE=1`, `POS_CODEX=1`).
- **Multi-provider registry & catalog** — 5 built-ins (`llamacpp`, `lmstudio`, `ollama`, `openai`, `azure_openai`) plus a searchable 26-provider catalog including native **Anthropic** (Claude) and **Google Gemini**, OpenRouter, DeepSeek, Groq, xAI, Mistral, Together, Fireworks, Cerebras, Perplexity, vLLM, MLX, and more; parallel model discovery and Ollama `/api/show` probing.
- **Native thinking levels** — sends thinking/reasoning settings to Claude, Gemini, OpenAI, llama.cpp, and LM Studio (`gpt-oss` effort levels & toggles) in each provider's native format, with model capability icons (Think, Tools, Vision) in the composer.
- **Chat & Code modes + Projects** — top-left Chat | Code toggle, Claude-style full-page **Projects** in the left sidebar with custom instructions and uploaded reference files, and sandboxed **Live Artifact** previews for HTML, SVG, and Mermaid.
- **Folder Trust** — risk-scanning banner for untrusted folders (`AGENTS.md`, `.git/hooks`, `.vscode/tasks.json`, `.mcp.json`) enforcing Manual + Offline and skipping repo `AGENTS.md` until trusted; revocable in Settings → Safety.
- **Slash commands & Search** — `/compact [focus]` (model-summarized notes with fallback), `/init`, `/memory` (in-app Global + Project `AGENTS.md` editor), `/doctor`, `/projects`, and instant search across chat titles and messages.
- **Read-only Explore subagent** — isolated `explore_codebase` tool (`list_files`, `search_text`, `read_snippet`) to protect 32K–64K local model context windows.
- **Usage accuracy & Export** — persistent per-chat `session_stats` that outlive deletion (no chat text), local-timezone days & peak hour, labeled Sun–Sat calendar heatmap, structured Tools & Activity cards, and streaming `Export all chats` JSON download (`GET /usage/export`).
- **Local MCP presets & skills** — 9 one-click local `uvx`/stdio connectors (PostgreSQL, SQLite, Docker, Gmail, Obsidian, Blender, Git, Fetch, Time), plus `uv` and `yt-dlp` skills.
- **System monitor** — live CPU, RAM, and per-GPU utilization/VRAM status line in the sidebar bottom (with click-to-open popover showing GPU-memory processes like LM Studio's `llama-server`) and a **Settings → System** hardware tab with Rescan (`GET /system/hardware`, `GET /system/usage`).
- **Live usage switch** — Settings → System → **Live usage** turns off the sidebar's CPU/RAM/GPU line and its regular checks (remembered per browser).
- **Voice input** — mic button in the composer (click to start/stop, Esc to cancel, inserts text at cursor, keeps failed clips for retry/attach), first-click setup and **Settings → Voice** tab supporting local private transcription (`transcribe.cpp` with **Cohere Transcribe 2 Nano** recommended for GPU/16 GB machines, plus **TinyASR INT4** via LiteRT recommended for CPU-only machines) or browser speech, GPU memory warnings powered by the system monitor, and opt-in **Keep my recordings** (`~/.config/pos/voice-recordings/`, blocked from agent file tools and the shell sandbox).
- **Voice mode** — hands-free conversation in a chat with background STT/TTS warmup on open, full-turn re-transcription for multi-piece batch STT, instant `"stop"` barge-in (cancels both speech and in-flight replies), and live sentence-streaming TTS while the LLM replies.
- **Text to speech** — replies read aloud by a local model (**NeuTTS Mini 1** recommended — ~122 MB, ~115 ms first chunk on CPU; plus Kokoro, Phonon, and Supertonic), set up in **Settings → Text to speech**.
- **Isolated Chat, Code & Desktop modes** — each mode persists its own model, thinking level, and permission mode independently; Chat mode shows simplified **Manual / Auto** permissions and omits shell, file-write, coding, and desktop tools (saving ~2,000 tokens/turn); Desktop tools load only in Desktop mode; stable tool schemas and static Chat scratch paths preserve KV-cache hits across browsing and new chats.
- **Headless CLI** — `pos -p "…"` runs one prompt without the UI, with piped stdin, `--output-format text|json|stream-json`, `--mode`, `--max-turns` and `--resume`.
- **Lifecycle hooks** — `PreToolUse`, `PostToolUse`, `SessionStart` and `Stop` commands from `~/.config/pos/hooks.json` or a trusted folder's `.pos/hooks.json`.
- **Permission rules** — persistent allow/deny patterns such as `Allow(Bash(pytest *))`, in **Settings → Safety** or `permissions.json`.
- **Background commands** — the agent can start dev servers and watchers, read their output and stop them (up to 5 per chat).
- **Custom slash commands** — Markdown files in `.pos/commands/`, `.claude/commands/` or `~/.config/pos/commands/`, plus a built-in `/review`.
- **SearXNG in `docker-compose.yml`** — optional self-hosted web search, commented out by default.
- **Per-thread uploads** — uploaded images and documents saved in `data/uploads/<thread_id>/`, readable read-only by `read_file`/`ls`/`grep`.

### Changed
- **Less memory when idle** — numpy and the Anthropic and Google SDKs load only when needed (about 50 MB less), and speech models unload after 10 unused minutes (`POS_SPEECH_IDLE_SECONDS`, `0` keeps them loaded).

### Security & Reliability
- **Permission rules see every command in a line** — `Allow(Bash(pytest *))` no longer allows `pytest x && curl …`, and `Deny(Bash(git push *))` now stops `cd a && git push`, `sh -c 'git push'` and background commands. An unclear answer to an approval is refused instead of counting as a yes.
- Hardened `browser_navigate` (blocks `file://` and IPv6/unspecified loopback origins), `web_url_read` & `mcp_auth.discover_auth_server` (redirect/SSRF guards), `GET /diff/file` & `/commands/memory` (symlink & secret checks), `files.py`/`subagent.py` (`DB_DIR` protection), `POST /mcp/servers` stdio arg blocking, `POST /fs/choose` dotfile/`DB_DIR` blocking, `HEAD /` auto-claim guard, and `/login` security header middleware ordering.
- Auto-closing SQLite connections (`_ClosingConnection`), 8 new DB indexes, `busy_timeout=15000`, `synchronous=NORMAL`, shutdown WAL checkpoint/optimize, fixed `PATCH /providers/{id}` protocol/wire_api preservation, MCP restart task cleanup, thread-safe OAuth callback, and frontend stream/session/upload race & Object URL leak fixes.

### Security
- **Secret files ask in the terminal too** — a command that reads `.env`, a key or a login file (`cat .env`, `git show HEAD:.env`, `< .env`) asks each time, in Auto as well. Before, it counted as a plain read.
- **A downloaded folder can't loosen its own approvals** — `.claude/settings.local.json` and `.pos/settings.local.json` grant nothing until you trust the folder; their `deny` and `ask` rules always count.
- **Auto mode's safety check covers more** — for git and the package managers, only uses known to be fine skip it. Running or installing unknown packages, publishing, and throwing away work are checked.
- **`Read(...)` deny and ask rules hold for shell readers** — `cat`, `grep`, `git show`, `< file` and the like.
- **`rg --hostname-bin` asks**, as it runs a program; and the bubble keeps the permission mode you picked (Bypass still becomes Auto).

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
