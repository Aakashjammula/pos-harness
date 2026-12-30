# Using pos

Everything you need to install pos, connect a model, and get the most out of
it. New here? Do [Install](#install) and [Models](#models), then read
[Modes](#modes) and [Plan mode](#plan-mode).

- [Install](#install)
- [Models](#models)
- [Your first chat](#your-first-chat)
- [Modes](#modes)
- [Plan mode](#plan-mode)
- [Files changed](#files-changed)
- [Connectors](#connectors)
- [Skills](#skills)
- [Custom commands](#custom-commands)
- [Voice](#voice)
- [The sandbox](#the-sandbox)
- [Permission rules](#permission-rules)
- [Hooks](#hooks)
- [Headless runs](#headless-runs)
- [Scheduled tasks](#scheduled-tasks)
- [Trace](#trace)
- [Settings reference](#settings-reference)
- [Troubleshooting](#troubleshooting)

## Install

**You need**

- [uv](https://docs.astral.sh/uv/) — installs Python 3.14 and every
  dependency for you.
- **Linux:** [bubblewrap](https://github.com/containers/bubblewrap)
  (`bwrap`), for the shell sandbox. Most distributions package it
  (`apt install bubblewrap`, `pacman -S bubblewrap`, `dnf install bubblewrap`).
- **Windows:** [Git for Windows](https://git-scm.com/download/win)
  (`winget install Git.Git`). pos runs the agent's commands in its Git Bash,
  so the bash commands models write just work; without it, PowerShell.
- **Optional, for the browser connector:** Chrome, Chromium or Edge already
  installed (another one: `PLAYWRIGHT_BROWSER_PATH=/path/to/chrome`). No
  Node.js needed.
- **Optional, for documents:** LibreOffice (`soffice`) for converting and
  recalculating Office files, poppler (`pdftotext`, `pdftoppm`), pandoc, and
  tesseract for OCR of scanned PDFs. On Windows:
  `winget install TheDocumentFoundation.LibreOffice JohnMacFarlane.Pandoc UB-Mannheim.TesseractOCR`
  (pos finds LibreOffice in Program Files, no PATH change needed); for
  poppler, `scoop install poppler` or `conda install -c conda-forge poppler`.

**Install and run**

```bash
git clone https://github.com/Aakashjammula/pos-harness.git && cd pos-harness
uv sync                   # --no-group browser / --no-group voice skip the browser connector / local mic
cp .env.example .env      # then set up a model, below
uv run pos                # serves http://127.0.0.1:8000 and opens it
```

On Windows, in PowerShell:

```powershell
git clone https://github.com/Aakashjammula/pos-harness.git; cd pos-harness
uv sync
Copy-Item .env.example .env   # then set up a model, below
uv run pos
```

`uv run` needs no activated venv. To activate it anyway, PowerShell must be
allowed to run its script once per session:
`Set-ExecutionPolicy -Scope Process RemoteSigned; .venv\Scripts\Activate.ps1`.

`uv run pos --port 9000` picks another port; `--no-browser` skips opening one.
`uv run pos <folder>` opens a project, and `--lmstudio`, `--llama` or
`--url <address>` picks the local server. `uv run pos --help` lists the rest.

**Updating:** `git pull && uv sync`.

**Signing in.** The browser that opens when pos starts is signed in
automatically. For another browser, either set a password once with
`uv run pos password` and sign in at `/login`, or use the link that
`uv run pos link` prints.

## Models

Set up one provider in `.env`, or add one in **Settings → Providers**. If you fill in several, Azure is used first,
then OpenAI, then LM Studio. You can switch model per chat from the model
picker under the message box.

### LM Studio (local, free)

```env
LMSTUDIO_BASE_URL=http://localhost:1234/v1
```

That's all. The model picker lists whatever LM Studio has loaded.
`POS_MODEL=<model id>` picks the default, and `LMSTUDIO_API_KEY` is needed
only if you turned on **Require API token** in LM Studio's server settings.

1. In LM Studio, **load the model** and start the local server
   (Developer → Status: Running).
2. Give it room: set the model's **context length to 32K or more**
   (64K is comfortable). pos reads the size from LM Studio.
3. Thinking models: LM Studio's **Reasoning budget** (Inference tab) caps how
   long the model thinks. Too low and a reply can stop mid-way; too high and
   each step is slow. Around 5,000–16,000 tokens works well. In pos, the
   **On/Off** switch next to the model turns thinking on or off per chat.

Local models cost $0; pos still shows token counts.

**llama.cpp and other OpenAI-compatible servers** work the same way: point
`LMSTUDIO_BASE_URL` at them (e.g. `http://localhost:8080/v1` for
`llama-server`). pos reads the context size from llama-server's `/props`. For
a server that doesn't report it, set `POS_CONTEXT_WINDOW=<tokens>` -- without
it pos can't summarize long chats before they overflow the model.

### Your Claude or ChatGPT plan

Use the subscription you already pay for, with no API key. pos runs the
vendor's own program, which makes the model calls under its own login. pos's
tools, approvals and sandbox stay in charge, and pos never sees the login.

| | Claude plan | ChatGPT plan |
|---|---|---|
| Install | [Claude Code](https://code.claude.com/docs) | [Codex](https://developers.openai.com/codex/cli) |
| Sign in | `claude auth login` | `codex login` |

Then switch the provider on in **Settings → Providers** and press **Test**.
Its models appear in the picker.

In Docker, build the program into the image and sign in inside the container.
The login is kept in the data volume:

```sh
# in .env: POS_CLAUDE_CODE=1 and/or POS_CODEX=1
docker compose up -d --build
docker compose exec app claude auth login
docker compose exec app codex login --device-auth
```

- Chats count toward your plan's limits, so pos shows them as $0.
- An API key in `.env` is not used for these providers, and a program that is
  signed in with an API account instead of a plan is refused.
- Each open chat keeps a program running for up to 10 minutes after a reply
  (an hour while a tool waits for you), at most four at a time.
- Codex reports token counts only once its tools have run, so pos estimates
  them for replies that call a tool. The part of Codex pos uses is still
  marked experimental by OpenAI: an update to it can break this provider.
- These are your personal plans, under Anthropic's and OpenAI's terms. Don't
  share a pos that uses them with other people.

### OpenAI

```env
OPENAI_API_KEY=sk-...
POS_MODEL=gpt-5
```

### Azure OpenAI

```env
AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com
AZURE_OPENAI_API_KEY=your-key
OPENAI_API_VERSION=2025-04-01-preview
POS_MODEL=your-deployment-name
```

`POS_MODELS` lists extra models for the picker; see
[`.env.example`](../.env.example).

### Other providers

**Settings → Providers** has llama.cpp, LM Studio, Ollama, OpenAI and Azure
built in, plus a catalog of 26 more: Anthropic, Google Gemini, OpenRouter,
DeepSeek, Groq, Mistral, vLLM and others. Add one, paste its API key, and its
models appear in the picker. They're saved in `~/.config/pos/providers.json`.

## Your first chat

1. Click **Open folder** and choose a project (or an empty folder).
2. Type what you want. The agent reads files, edits them, runs commands and
   tells you what it changed.
3. Useful extras:

| | |
|---|---|
| `@` | Mention a file or folder; small files are attached |
| `/` | Commands: `/compact`, `/init`, `/memory`, `/doctor`, `/review`, `/new`, `/model`, `/help` and more, plus skills and [your own](#custom-commands) |
| `+` | Attach images (vision models) or files |
| ■ or `Esc` | Stop the reply; typing while it works queues your next message |
| **Files** | Folder tree, code view and a sandboxed HTML preview |
| **Features** | Plans made in this folder, their docs and what they changed |
| **Trace** | Every step of the chat, with tokens and timing |
| **undo changes** | Under any reply: put the folder back as it was before it |

## Modes

Pick the mode next to the model, under the message box.

| Mode | What happens | Use it for |
|---|---|---|
| **Manual** | Asks before every command, delete, browser action or connector action | Unfamiliar projects, careful work |
| **Auto (safe)** | Runs on its own; stops only for risky things — `rm -rf`, `git push`, new websites, writes to `.git`/editor tasks/`AGENTS.md` | Everyday work |
| **Full auto** | Never asks. Warns you every time you turn it on, and is never remembered as the default | Trusted, fast iterations |
| **Plan** | Reads and asks only; changes nothing until you approve a plan | Anything bigger than a small fix |

In every mode the shell stays in the [sandbox](#the-sandbox), and files that
run later outside it (git hooks, `.vscode` tasks, `AGENTS.md`) always ask.

### Permission rules

**Settings → Safety → Permission rules** keeps your own answers, for example
`Allow(Bash(pytest *))` or `Deny(Bash(git push *))`. A deny rule always wins.

- A line can hold several commands. An allow rule must cover each of them:
  `pytest x && curl …` still asks. So does writing to a file (`> out.txt`).
- A deny rule counts wherever the command is in the line, `sh -c '…'` and
  background commands included.
- Other spellings count too: `git -C . push`, `/usr/bin/git push`,
  `X=push; git $X`.
- Rules match the text of a command. They can't see what a script runs, or a
  command built while running (`git $(echo push)`). The sandbox is the real
  limit.
- `Read(...)` deny and ask rules also hold for commands that name the file:
  `cat`, `grep`, `git show`, `< file`.

Commands that name a secret file (`.env`, keys, login files) ask each time, in
Auto too, unless a rule of yours allows them, they run in the sandbox, or you
picked Bypass. A script, or a search through a whole folder (`grep -r KEY .`),
can still reach one without naming it: turn the sandbox on to stop that.

In Auto, git and the package managers skip the safety check only for uses known
to be fine: commits, tests, builds, installing what the project declares.

## Plan mode

Switch the mode to **Plan** and describe what you want.

1. **Research.** The agent reads your code and may ask you questions. Anything
   that would change files, run commands or act on other services is refused.
2. **Design docs.** It writes them as you watch:
   - **New project** (empty folder): **Plan · HLD · LLD** for the proposed
     system.
   - **Existing project:** **Plan · HLD · LLD · Changes** — the Changes doc
     shows how this feature changes the design, before → after.

   Diagrams are Mermaid and render in pos.
3. **Review.** The plan opens beside the chat. Then choose:
   **Build it (Auto)**, **Build it (ask each step)**, or **Keep planning** with
   what to change.
4. **Build.** pos switches mode and builds. When it's done, it updates the
   living HLD/LLD to match the code.

**Where the docs live.** In your project, so they travel with the code:

```
docs/design/hld.md                       the system as built
docs/design/lld.md
docs/features/<date>-<name>/plan.md      one folder per feature
docs/features/<date>-<name>/changes.md
```

For confidential work, open **Features** and tick **Keep design docs
private**: the docs then live in pos's data folder and nothing is written
into the project.

**Features.** Every approved plan is a feature. **Features** lists them with
their status; open one to see its docs and what it changed, or mark it done.

## Files changed

In **Features**, the Files changed list shows every file with lines added and
removed; click a file for its diff. Pick the source:

- **This feature** — everything the feature changed since its plan was approved.
- **This turn** — what the last reply changed.
- **Current (git)** — your working tree against the last commit.

## Connectors

Connectors are MCP servers that give the agent tools from outside: issue
trackers, docs, payments, databases, search.

Open **Settings → Plugins**:

- **Your plugins** — connectors and skills you have, with their status and an
  on/off switch.
- **The catalog** — 71 ready-made connectors by category. Hover one and press
  **+**, then sign in. Ones that need no sign-in (Context7, DeepWiki,
  Hugging Face, Microsoft Learn…) work straight away.
- **Add → Custom connector** — any MCP server by URL, with OAuth sign-in or
  request headers (API keys).

Some services (Slack, HubSpot, GitHub OAuth…) don't let apps register
themselves: create an OAuth app on their developer site with the redirect URL
pos shows, then paste its client ID and secret under **Advanced**.

**Built in:** a browser and web search. The browser is installed with pos
(`uv sync`; skipped with `--no-group browser`) and needs a
Chrome, Chromium or Edge already installed. It keeps sign-ins in its own
profile, so log in to a site once. For web search, set `TAVILY_API_KEY`, or
run [SearXNG](#searxng-optional) and set `SEARXNG_URL`.

Connector tools that change things ask for approval in Manual and Auto (safe).

### Desktop control (Linux)

The built-in **desktop** connector lets the agent use the apps open on your computer. Switch it on in
Settings → Plugins → **desktop**, open the app, then ask: "In KCalc, work out 12 x 7".

- **By name** — it reads an app through the accessibility service that screen readers use, so it needs no screenshots or
  vision model, and your mouse doesn't move. That service is switched on while the connector is on, and put back afterwards.
- **By sight** — for games, drawings and apps that name nothing, it looks at your screen and uses the mouse and keyboard.
  This needs a model that sees images. On Wayland your desktop first asks you to share the screen and allow control; that
  needs GStreamer with its PipeWire plugin (`gstreamer`, `gst-plugin-pipewire`). On X11 it needs `libXtst`. The sharing
  ends after ten minutes without use.
- **Fast games** — the model writes rules such as "red in this area: press Up", and pos follows them many times a second,
  for up to ten minutes at a time. Games with flat, clear colours suit this best. The rules that lasted longest in each
  game are kept for next time, on your computer only, in `desktop/games.json` in pos's data folder. Delete it to forget them.
- **Showing you** — ask "where do I click to…?" and it circles the place on your screen instead of clicking.
- **Taking over** — move your mouse and it waits; once the mouse rests, it looks again and carries on (KDE only). Switch
  windows, or keep moving for ten seconds, and it stops. Stop always works.
  `uv run pos stop` stops everything. On KDE, while the bubble is open, **Meta+Shift+Backspace** does too (or
  Meta+Backspace, where KDE doesn't use that; typing "help" in the bubble tells which). On other desktops, put `pos stop`
  on a key yourself.
- **What it asks** — Manual asks before each action. Auto asks before risky ones, such as delete, send or install,
  before it presses Enter in a chat or mail app (it goes by the app's name and window title),
  and, outside Desktop mode, before it first uses the mouse and keyboard in a chat (**Always allow** settles that).
  In Desktop mode on KDE it doesn't ask for that: picking the mode is your yes. On other desktops it asks once per chat,
  because pos can't tell there which button is under the mouse. Desktop mode starts in Auto and keeps its own setting,
  apart from Chat and Code.
  Payments, credentials and terminals ask in every mode, Full included.
- **A locked screen** — pos stops when the screen locks, and does nothing until you unlock it.
- **What it never touches** — password managers, permission dialogs, and pos itself. It doesn't type into password fields
  the app marks as such.
- **Privacy** — what it reads goes to the model you chat with. With a cloud model, that leaves your computer. A picture
  shows your whole screen, so close what is private first. On KDE, password managers and permission dialogs are blacked out.
- **Your own limits** — in Settings → Plugins → **desktop**. They count at once, and pos holds to them whatever a model asks:
  - **Guide only** — it looks and points, and never clicks, types or opens anything.
  - **Keep private** — words from app names or window titles. Those windows are never read or used, and are black in
    pictures. Where windows can't be blacked out (not KDE), pos takes no picture while one is open.
  - **Share only one app**, or **part of the screen** — the rest is black and off limits. One app by sight needs KDE.
  - **Mouse speed** — slower, to follow what it does.
- **Small models** — with a context window under 64,000 tokens, pos sends fewer and smaller pictures.
- **Limits** — an app that shows no controls may need a
  restart, or may not support accessibility. The risky-word list is English. Tested on KDE Plasma (Wayland) only; it uses
  the same service on GNOME, X11 and Hyprland, but hasn't been run there. Not available in Docker, or to scheduled tasks.

With pip, install the extra: `pip install pos-harness[desktop]`.

#### Desktop mode and the bubble

**Desktop** is the third button beside Chat and Code. It works like Chat (no folder) and is set up for using your apps. If
desktop control is off, it offers to switch it on. Its chats have a list of their own, apart from Chat's; from before that
was so, a chat is listed under Desktop if it used your apps.

The bubble is a small window that floats over your other apps. In Desktop mode it opens by itself: small when you switch to
another tab or window, and opened up when you give pos a task, which it then shows step by step. What you go on to do in
the bubble shows on the page too. Close it with its ×, or `uv run pos bubble --stop`, and it stays closed until your next
task; it also closes when pos stops. `uv run pos bubble` in a terminal opens it at any time, while pos is running.

- **Use it** — click the pill to open it, type, and press Enter. It lists each step pos takes, what the
  model is thinking, and how long it has been waiting, with a **Stop** button. Esc
  stops too, once you have clicked the text field. **+** starts a new chat. Drag it anywhere; it remembers its place.
- **Instant commands** — "scroll down", "new tab", "go back", "zoom in", "open Firefox" and the like run at once, without a
  model or tokens, in the app in front. Also the volume, "pause the music", "copy", "save" and "switch window". "Again"
  repeats the last one, "stop" stops, and "help" lists them all. English only.
- **Numbers** — "show numbers" puts a number on each button of the app in front; "click 7" presses one. Risky buttons are
  left to you. KDE and X11 only, for apps that say where their buttons are.
- **Notes for an app** — "note for Thunderbird: sign as Aki" is told to the model whenever it reads or looks at that app.
  "notes" lists them, "forget the notes for Thunderbird" removes them. Don't put passwords in one.
- **Routines** — "save routine morning: open Firefox; new tab", then "run morning". Up to eight parts; without a model when
  every part is an instant command. "routines" lists them, "forget routine morning" removes one.
- **Change its mind** — send another message while it works. It stops what it is doing and carries on from what you said.
- **Your keyboard stays in your app** — the bubble takes it only when you click its text field, and gives it back when you
  send.
- **Approvals** — they open in the bubble, and only a click on **Approve** or **Reject** answers them. Saying or typing
  "yes" doesn't.
- **Speaking** — the microphone button uses pos's voice mode (Settings → Voice input) for one message at a time. It needs
  `parec` (PulseAudio tools) or `arecord` (ALSA tools).
- **Reading replies out loud** — switch it on in Settings → Plugins → **desktop**. It uses the voice from Settings → Voice,
  reads the start of long replies, and stops when you send something, speak or press Stop.
- **Model and permission mode** — the ones picked on the page when it opens from there. From a terminal: the last chat's
  model, and Auto. Bypass never carries over: it becomes Auto.
- **A keyboard shortcut** — add one in your desktop's own shortcut settings for `uv run pos bubble`. pos doesn't set one.

| Desktop | How it floats |
| --- | --- |
| KDE Plasma (Wayland) | An overlay above everything, full-screen apps included. |
| Hyprland, Sway and other wlroots desktops | The same overlay, if KDE's `layer-shell-qt` is installed. Not tested. |
| X11, and GNOME with XWayland | A window that asks to stay on top. Not tested on those desktops. |
| No Qt `qml` program | A plain GTK 4 window. It can't stay on top or remember its place. |

It needs Qt 6's `qml` program (`qt6-declarative`) or GTK 4 for Python (`python3-gi`, `gir1.2-gtk-4.0`). Not available in
Docker: a container can't open a window on your desktop.

### SearXNG (optional)

Free, self-hosted web search. It's in `docker-compose.yml`, commented out:

1. Uncomment the `searxng` service in `docker-compose.yml`.
2. In `.env`, set a secret (`openssl rand -hex 32` makes one) and the URL:

   ```bash
   SEARXNG_SECRET=<that secret>
   SEARXNG_URL=http://searxng:8080     # pos in Docker
   # SEARXNG_URL=http://localhost:8888 # pos run directly on your machine
   ```

3. Start it:

   ```bash
   docker compose up -d            # pos in Docker: starts both
   docker compose up -d searxng    # pos on your machine: SearXNG only, then restart pos
   ```

## Skills

Skills are instructions plus scripts for specific jobs. The agent sees each
skill's name and description and loads it when a task fits.

- **Built in:** PDF, Word (docx), Excel (xlsx) and PowerPoint (pptx);
  test-driven development, verification, planning, brainstorming, code
  review, debugging, architecture, frontend design, MCP-server building,
  web-app testing, skill creation; `uv` and `yt-dlp`;
  data analysis, statistics, charts and SQL; finance (variance analysis,
  reconciliation, financial statements); task management.
- **On/off:** **Settings → Skills**. Only skills that are on go into the
  prompt — turn off what you don't use to save context on small models.
- **Your own:** put skill folders (each with a `SKILL.md`) in
  `~/.config/pos/skills/` (or `POS_USER_SKILLS_DIR`). They're never
  committed, and one with the same name as a built-in replaces it.

## Custom commands

A Markdown file becomes a `/` command named after the file. pos looks in
`~/.config/pos/commands/`, then the project's `.pos/commands/` and
`.claude/commands/`; on a name clash, the later folder wins.

```markdown
---
description: Explain a file
argument-hint: <path>
---
Explain $ARGUMENTS in plain words, with a short example.
```

Saved as `.pos/commands/explain.md`, this runs as `/explain src/app.py`.
`$1`, `$2`… are the single arguments. `/review` is built in and reviews your git
changes; a file named `review.md` replaces it.

## Voice

Speech runs on your machine with local models you download in Settings.

- **Voice input** — click the mic under the message box and speak; the text goes
  in at the cursor. Set it up in **Settings → Voice input**, or choose browser
  speech there (your browser may send that audio to its own service).
- **Voice mode** — a hands-free conversation in a chat: pos listens, notices when
  you finish speaking, and replies on screen or out loud. It needs the small
  listening models from **Settings → Voice input**.
- **Read aloud** — the 🔊 button speaks a reply. Pick a model (Kokoro, Phonon or
  Supertonic) and a voice in **Settings → Text to speech**.

`uv sync` installs what these need; `--no-group voice` and `--no-group tts` skip
it.

## The sandbox

On Linux, every shell command the agent runs goes through bubblewrap:

- only the open folder is writable;
- your home folder, `.env` files and other secrets are hidden;
- **no network** by default — so `uv sync`, `pip install`, `npm install`
  fail inside it. The agent is told to give you the command instead: run it
  yourself in the project folder, then let the agent continue.
- pos's own Python (with the libraries skills use) is available read-only.

`POS_SANDBOX` sets how much network commands get:

| Level | Shell commands can reach |
|---|---|
| `strict` (default) | nothing |
| `local` | only this machine's ports in `POS_SANDBOX_PORTS` (default: LM Studio's) |
| `packages` | PyPI, npm, crates.io, GitHub, and those ports — installs work |
| `network` | everything (the older `POS_SHELL_NETWORK=1` means this) |
| `off` | no sandbox; every command asks for your approval |

`local` and `packages` go through a small proxy inside pos. Tools that use
`HTTP_PROXY`/`HTTPS_PROXY` (pip, uv, npm, curl, git) work; a tool that
ignores them gets no network. A blocked host gets a "403" saying why.

- Inside the sandbox, `localhost` is the sandbox's own, so a server a
  command starts works as usual. This machine is `host.pos.internal`, on
  the ports in `POS_SANDBOX_PORTS=1234,5432` (`none` for none; default 1234
  plus the port in `LMSTUDIO_BASE_URL`). pos's own port is always closed.
- `POS_SANDBOX_DOMAINS=example.com,*.corp.test` adds hosts (`*.` covers
  names under it). Names that resolve to private (LAN) addresses are refused.
- `packages` keeps prompt injections from reaching arbitrary sites, but it
  is not leak-proof: GitHub and npm accept uploads.
- `network` shares the host's whole network namespace: every local
  service, and X11's abstract sockets (a command can talk to your desktop
  session). Use it only when you need it.

`POS_SANDBOX_WRITE=~/.cache/uv` makes more folders writable (comma-separated).
Refused: home itself, `/`, credential folders, `~/.local`, `~/.config`,
toolchain folders, any `bin`, `autostart` or `systemd` folder, and pos's own
Python and data. Secrets in them are blanked and git hooks stay read-only.

`POS_REQUIRE_SANDBOX=1` refuses to run commands at all if bubblewrap is
missing — or if `POS_SANDBOX=off`, which then refuses every command.
**Settings → Safety** shows the level in use.

### On Windows

Windows has no bubblewrap. Run natively (`uv run pos`), commands run
unsandboxed and **every shell command asks for your approval**, in every
mode, Full auto included; the agent is told so, and that it has network.

**For the sandbox, run pos in Docker** ([Docker Desktop](https://www.docker.com/products/docker-desktop/)).
The image includes bubblewrap, so the agent's commands get the same sandbox
as on Linux — only your project writable, `.env` files and the API keys
hidden, no network — and Auto and Full auto work as they do on Linux.

```powershell
# in .env (Docker reads it from there)
WORKSPACE=C:/Users/you/projects   # the folder the agent may work in
POS_DOC_TOOLS=1                   # optional: LibreOffice, poppler, pandoc, tesseract (~600 MB)

docker compose up -d --build      # then open http://127.0.0.1:8000
```

- The workspace is the only folder the agent can see; it appears in pos as
  `/workspace`. There's no folder picker in a container: mount a parent
  folder to switch between projects.
- LM Studio on your machine is `LMSTUDIO_BASE_URL=http://host.docker.internal:1234/v1`
  from inside the container, with **Serve on Local Network** turned on in LM
  Studio. Azure and OpenAI need no change.
- The compose file turns off Docker's seccomp filter, which blocks the user
  namespaces bubblewrap needs, and drops every capability in exchange.
- The image includes Chromium and the browser connector. Settings → **Show
  the browser window** opens it as a real window through WSLg.

Running natively:

- **Shell:** Git Bash if Git for Windows is installed, else PowerShell, else
  `cmd.exe`. `POS_SHELL=bash|powershell|cmd` (or a path to the executable)
  picks one. The system prompt describes whichever is used.
- `python` and `python3` both run pos's own Python, with the libraries the
  skills need; output is UTF-8 throughout.
- A command that times out is stopped with everything it started.

## Permission rules

Rules allow or deny matching actions in every chat. Add them in **Settings →
Safety**, or in `~/.config/pos/permissions.json` (all folders) or
`.pos/permissions.json` (one project):

```json
{
  "allow": ["Bash(pytest *)"],
  "deny": ["Bash(rm -rf *)"]
}
```

Deny always wins. A project's deny rules always apply; its allow rules apply only
once you trust the folder. The same goes for `.claude/settings.local.json` and
`.pos/settings.local.json`: a folder you downloaded can hold one too.

## Hooks

Hooks run your own shell commands on agent events. Put them in
`~/.config/pos/hooks.json`, or in a project's `.pos/hooks.json` (used only once you
trust the folder):

```json
{
  "PostToolUse": [
    { "matcher": "edit_file|write_file", "command": "ruff check --exit-zero .", "timeout": 30 }
  ]
}
```

- **Events:** `PreToolUse` and `PostToolUse` (before and after a tool runs),
  `SessionStart` and `Stop`. Headless runs use only the two tool events.
- `matcher` is a tool name, glob or regular expression; leave it out to match
  every tool. `timeout` is in seconds (default 15, at most 60).
- The command gets the event as JSON on stdin. In `PreToolUse`, exit code 2 blocks
  the tool. What a `PostToolUse` hook prints goes back to the agent if the
  command exits with 0.
- Hooks run **outside the sandbox**, as you. Only add commands you trust.

## Headless runs

`pos -p` runs one prompt without the UI, for scripts:

```bash
uv run pos -p "Summarize this project"
git diff | uv run pos -p "Review this diff" --output-format json
```

- `--output-format` is `text` (default), `json` or `stream-json`.
- `--mode` is `manual`, `auto` (default), `full` or `plan`. Nobody is there to
  approve, so anything that would ask is refused.
- `--max-turns` limits the run (default 25), `--resume <thread id>` continues an
  earlier chat, and `--sandbox-level` sets the [sandbox](#the-sandbox) level.
- The exit code is 0 on success and 1 on failure.

## Scheduled tasks

Run a prompt on its own: daily, on weekdays, weekly, or every few hours. Open
**Scheduled** in the sidebar, start from a template (Daily briefing, Weekly
review, Test check, News digest) or your own prompt, and pick a folder, a
model and when it runs. You can also ask in a chat to "schedule this".

- Each run opens a new chat marked with ⏰ and an unread dot. A run that finds
  nothing to report is marked read on its own.
- **Read-only by default:** a run can read and search, but every write or
  command is refused, because nobody is there to approve it. Choose Auto or
  Full auto per task to allow more. The browser is off unless you switch it on
  for that task.
- **Spending limits:** each task has a token limit per run;
  `POS_SCHEDULE_DAILY_TOKENS` caps all runs together per day.
- **Missed runs:** with *Run when pos opens if missed* on, a run missed while
  pos was closed happens once when it starts again. A failed run isn't
  retried.
- **Email:** set `POS_SMTP_*` in `.env` (see `.env.example`), then turn on
  *Email me the result* for the task.
- Tasks run only while pos is running. `uv run pos autostart` starts pos when
  you sign in to your computer (`--off` undoes it).

## Trace

**Trace** shows a chat as a graph: each model request with tokens in/out,
each tool call and its result, cache hits and speed (tok/s). The panel on the
right totals the whole conversation. Use it to see why a reply was slow or
expensive.

## Settings reference

All settings live in `.env`; [`.env.example`](../.env.example) documents each.

| Setting | What it does |
|---|---|
| `POS_MODEL`, `POS_MODELS` | Default model, and extra models for the picker |
| `POS_CONTEXT_WINDOW` | The model's context size, for a server that doesn't report it |
| `LMSTUDIO_BASE_URL`, `LMSTUDIO_API_KEY` | LM Studio server; the key only if its server requires one |
| `OPENAI_API_KEY` | OpenAI |
| `AZURE_OPENAI_*`, `OPENAI_API_VERSION` | Azure OpenAI (plus optional prices and context window) |
| `LLAMACPP_BASE_URL`, `OLLAMA_BASE_URL` | llama.cpp and Ollama servers; setting the Ollama one turns Ollama on |
| `TAVILY_API_KEY`, `SEARXNG_URL` | Web search connectors |
| `SEARXNG_SECRET` | Secret for the SearXNG service in `docker-compose.yml` |
| `PLAYWRIGHT_BROWSER_PATH` | The browser the browser connector uses, if not found on its own |
| `POS_SMTP_*` | Email for scheduled tasks' results |
| `POS_SCHEDULE_DAILY_TOKENS` | A daily token cap for all scheduled runs together |
| `POS_ROOT_DIR` | Folder the agent uses when none is opened |
| `POS_DATA_DIR` | Where pos keeps chats, settings and snapshots |
| `POS_USER_SKILLS_DIR` | Your personal skills folder (default `~/.config/pos/skills`) |
| `POS_TITLE_MODEL` | The model that names new chats. Not set: a small one of the chat's provider, else the chat's own |
| `POS_SPEECH_IDLE_SECONDS` | Seconds an unused speech model stays in memory (default 600; `0` keeps it loaded) |
| `POS_SANDBOX` | Sandbox level: `strict`, `local`, `packages`, `network`, `off` |
| `POS_SANDBOX_PORTS`, `POS_SANDBOX_DOMAINS` | This machine's ports and extra hosts for `local`/`packages` |
| `POS_SANDBOX_WRITE` | Extra writable folders for shell commands |
| `POS_ALLOWED_HOSTS` | Extra host names pos answers to, if you serve it beyond this machine |
| `POS_REQUIRE_SANDBOX` | Refuse shell commands when they can't be sandboxed |
| `POS_SHELL` | Windows only: the agent's shell (`bash`, `powershell`, `cmd`, or a path) |

## Troubleshooting

**"request exceeds the available context size"** — the model's context window
in LM Studio is too small. Reload it with 32K or more.

**A reply stops with "the model stopped without writing an answer"** — usually
the reasoning budget ran out while thinking. Raise LM Studio's Reasoning
budget, or turn thinking **Off** for that chat.

**"openpyxl / pypdf isn't available in this sandbox"** — update pos (`git
pull && uv sync`); skills use pos's own Python inside the sandbox.

**Installs fail inside the agent** — expected: the sandbox has no network.
Run the command yourself (e.g. `uv add fastapi`), then tell the agent.

**Windows: "running scripts is disabled on this system"** when activating
the venv — PowerShell's execution policy. Use `uv run pos` (no activation
needed), or allow it for this window only:
`Set-ExecutionPolicy -Scope Process RemoteSigned`.

**Windows: the agent's commands fail with bash errors in PowerShell (or the
reverse)** — install Git for Windows for Git Bash, or set `POS_SHELL` and
restart pos.

**Windows: "LibreOffice (soffice) is not installed"** although it is — pos
looks on PATH and in Program Files; for another location, add its `program`
folder to PATH.

**401 / "sign in" after restarting pos** — refresh the page. For another
browser, sign in at `/login` with the password from `uv run pos password`,
or use the link from `uv run pos link`.

**The browser connector says "Not set up"** — run `uv sync`,
then click **Check again** in Settings. If no browser is found, install
Chrome or Chromium, or set `PLAYWRIGHT_BROWSER_PATH`.

**A connector shows "needs sign-in"** — open it in Settings → Plugins and
click **Sign in**. Some services refuse apps they haven't approved; see
[Connectors](#connectors).

Still stuck? [Open an issue](https://github.com/Aakashjammula/pos-harness/issues/new/choose).
