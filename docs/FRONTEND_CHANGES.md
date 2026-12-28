# Frontend: Claude Code-style permission modes and sandbox switch

Branch `fix/claude-modes-frontend`. Frontend only; no Python changed.

## What changed

- **New `frontend/src/lib/modes.ts`**: the mode list (names, labels, descriptions),
  `DEFAULT_PERMISSION_MODE = "auto"`, `normalizePermissionMode` (old names to new),
  `restrictMode` (untrusted folders), `SandboxSetting = "on" | "off"` and
  `normalizeSandbox` (old levels to on/off).
- **Permission picker** (`PermissionPicker.tsx`): six modes, as in Claude Code:

  | Value sent | Label | Description in the picker |
  | --- | --- | --- |
  | `default` | Manual | Asks before edits, shell commands and network requests. |
  | `acceptEdits` | Accept edits | File edits and mkdir/touch/mv/cp in the project run without asking; other commands ask. |
  | `plan` | Plan | Reads and explores, makes no changes until you approve a plan. |
  | `auto` | Auto | Runs without routine prompts; a safety-check model reviews risky actions first. |
  | `dontAsk` | Don't ask | Only pre-approved actions run; anything that would ask is denied. |
  | `bypassPermissions` | Bypass permissions | Runs everything without asking. Only for isolated environments. |

  Turning on Bypass permissions still asks for confirmation every time (it replaces the
  old "Full auto" confirmation).
- **Default mode**: new chats start in `auto` when nothing is saved. The last mode
  picked is still remembered in `localStorage["pos.permissionMode"]`, apart from
  Bypass permissions (never remembered: a reload goes back to the last other mode).
- **Migration of saved values**: on load, `pos.permissionMode` is normalized and
  written back (`manual` → `default`; `auto`/`plan` unchanged). An unknown value, or
  one that maps to `bypassPermissions` (`full`), is removed, so the chat starts in `auto`.
- **Sandbox** (`SandboxPicker.tsx`): the 5-level menu (Offline/Localhost/Trusted/Full
  internet) is replaced by one **Sandbox** on/off switch beside the mode picker.
  Shown value = the chat's own pick, else pos's default from `GET /tools` (`sandbox.level`,
  normalized to on/off; `"off"` until `/tools` answers). When the sandbox is unavailable
  the switch is disabled and its tooltip gives the backend's `sandbox.reason`.
- **Saved chats**: `sandbox_level` from `GET /sessions/{id}` is normalized:
  `off` → `"off"`, any other non-empty value (`strict`, `local`, `packages`, `network`, `on`) → `"on"`,
  empty/null → not picked (pos's default).
- **Untrusted (restricted) folders**: `auto`, `acceptEdits` and `bypassPermissions`
  fall back to `default`; `plan` and `dontAsk` are kept (stricter already). Sandbox is
  sent as `"on"` (was `"strict"`). The plan card's "Build it (ask each step)" switches to
  `default` (was `manual`); "Build it (Auto)" to `auto`. The plan review flow is unchanged.
- **Wording**: trust banner and Settings › Safety say "Manual with the sandbox on" instead of
  "Manual + Offline"; Safety shows "Available · new chats on/off" and drops the
  POS_SANDBOX level hint; /doctor shows "New chats: sandbox on/off".
- Approval cards (including "always allow") are untouched.
- Rebuilt `src/pos/static/` with `npm run build:app`.

## Exactly what is sent to the backend

- `POST /chat`: `permission_mode` is one of `default`, `acceptEdits`, `plan`, `auto`,
  `dontAsk`, `bypassPermissions` (always sent; defaults to `auto`).
  `sandbox_level` is `"on"` or `"off"`, sent only when the chat has a value (picked in the
  switch, loaded from the saved chat, or `"on"` for an untrusted folder); left out, the
  chat keeps its saved setting / pos's default. `resume.plan` is still
  `approve_auto` | `approve_manual` | `revise`.
- `POST /bubble/start` (Desktop bar): `permission_mode` uses the same six names.
- Scheduled tasks are **unchanged**: they still send `permission` = `read_only` | `auto` | `full`
  (their own API, `routes_schedules.py`).

## What the backend has to accept (not done here; Python is owned by others)

On the base commit (`1a37c04`) these are still the old literals, so until the backend
changes land, requests with the new values get a 422:

- `src/pos/app.py` `ChatRequest.permission_mode: Literal["manual", "auto", "full", "plan"]`
  → must accept the six names (plus the old aliases); `sandbox_level:
  Literal["strict", "local", "packages", "network"]` → must accept `"on"` / `"off"`.
- `src/pos/routes_bubble.py` `permission_mode: Literal["manual", "auto", "full", "plan"]` → same.
- Optional but recommended: `GET /tools` `sandbox` could add `available: bool` (bubblewrap
  works here) separate from the default (`level: "on" | "off"`). The UI uses `available` if
  present, else `ok`. Today `POS_SANDBOX=off` makes `ok` false, which the UI shows as
  "unavailable" (switch disabled, warning banner); with sandbox off by default that would
  hide the switch for everyone, so the backend should report `ok`/`available` = true when
  bubblewrap works, whatever the default is.
