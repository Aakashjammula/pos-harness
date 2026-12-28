# Shell sandbox: now works like Claude Code's

Branch `fix/claude-sandbox`. pos's shell sandbox (bubblewrap plus the allowlisting proxy) now follows Claude Code's Bash sandbox: it is **off by default**, and once on it takes its rules from the same settings files Claude Code reads.

## What changed

- **Off by default.** If `POS_SANDBOX` is unset, the sandbox is off and the permission mode decides about each command. Ways to turn it on:
  - `POS_SANDBOX=on`;
  - `"sandbox": {"enabled": true}` in `~/.claude/settings.json`, `~/.config/pos/settings.json`, or a project's `.claude/settings[.local].json`. A project file can turn it on but never off;
  - a chat's own `sandbox_level` (`on`/`off`);
  - `POS_REQUIRE_SANDBOX=1`.
- **Which one wins:** the chat's level, then `POS_SANDBOX` (when set, like a command-line flag), then `sandbox.enabled`, then off.
- **Old levels still work** as aliases:
  - `strict` is on, with no hosts;
  - `local` is on, plus this machine's ports (`POS_SANDBOX_PORTS`, default LM Studio's);
  - `packages` is on, plus the package registries and local ports;
  - `network` is on, with any public host allowed (through the proxy);
  - `off` is off;
  - an unknown value means `on`, with a warning.
- **Filesystem when on:**
  - Writable: the working folder, the chat's `/tmp`, `permissions.additionalDirectories`, `sandbox.filesystem.allowWrite`, folder paths in `Edit(...)` allow rules, and `POS_SANDBOX_WRITE`. Each is checked by `check_write_dir`.
  - Read-only: `sandbox.filesystem.denyWrite` and `Edit(...)` deny paths.
  - Hidden: `sandbox.filesystem.denyRead`, `Read(...)` deny paths, and `sandbox.credentials.files` entries in deny mode.
  - Secrets, the home folder, pos's data and git hooks/config stay hidden or read-only, as before.
- **Network when on:** every sandboxed command now goes through the proxy, including on `strict`, so a refused host gets a clear 403.
  - Allowlist: `sandbox.network.allowedDomains`, plus the domains of `WebFetch(domain:…)` allow rules, plus `POS_SANDBOX_DOMAINS`, plus the legacy level's hosts.
  - A bare `WebFetch` adds no host. `WebFetch(domain:*)` allows any host.
  - `deniedDomains` and `WebFetch(domain:…)` deny rules always win, even inside an allowed wildcard or with any host open.
  - Entries take `*.example.com` and `host:port`. An entry without a port opens every port, as in Claude Code; before, only 80 and 443 were open.
  - `strictAllowlist` keeps bypass mode from opening hosts.
- **Trust:** an untrusted project's files can only restrict. Its `allowedDomains`/`WebFetch` allow rules (dropped by settings_files), `excludedCommands`, `autoAllowBashIfSandboxed` and `filesystem.allowWrite` are ignored; those keys then come from user settings only. Untrusted folders are still forced to sandbox `on`, which used to be `strict`.
- **API/CLI:**
  - `ChatRequest.sandbox_level`, `pos -p --sandbox-level` and `run_headless(sandbox_level=)` accept `on`/`off` plus the old values.
  - `GET /tools` → `sandbox` is `{ok, available, level: "on"|"off", reason, detail, network, required}`. Here `ok` == `available` (bubblewrap works), as the new frontend switch needs.
  - `/status`'s `sandbox` reports `available`, `enabled` and `sandboxed`.
- **Prompt:** the system prompt's shell line comes from the chat's config (`sandbox.prompt_note(cfg)`). The model is told which hosts are reachable and that others are refused with a 403 explaining how to allow them.

## Public API (src/pos/sandbox.py)

```python
@dataclass(frozen=True)
class SandboxConfig:
    enabled: bool                 # commands run sandboxed (on AND bubblewrap works)
    auto_allow: bool              # autoAllowBashIfSandboxed in effect; False in auto/plan/read_only
    excluded_commands: tuple[str, ...]
    allowed_domains: tuple[str, ...]   # minus denied; "host", "*.host", optional ":port"
    level: str                    # legacy label: off | strict | local | packages | network
    reason: str                   # why off/unavailable ("" when enabled)
    requested: bool               # turned on, even if it can't run
    available: bool               # bubblewrap works
    mode: str                     # normalized permission mode
    source: str                   # chat | POS_SANDBOX | settings | default
    denied_domains: tuple[str, ...]
    any_host: bool                # bypassPermissions (unless strictAllowlist), WebFetch(domain:*), legacy network
    ports: frozenset[int]         # this machine's ports, as host.pos.internal
    write: tuple[str, ...]; deny_read: tuple[str, ...]; deny_write: tuple[str, ...]
    allow_unsandboxed: bool       # sandbox.allowUnsandboxedCommands (default True)
    fail_if_unavailable: bool     # sandbox.failIfUnavailable or POS_REQUIRE_SANDBOX
    def allowlist(self) -> netproxy.Allowlist

def config_for(folder: str | None, *, trusted: bool, mode: str, chat_level: str | None) -> SandboxConfig
def runs_sandboxed(cfg: SandboxConfig, command: str) -> bool   # False if disabled/unavailable or excluded
def is_excluded(patterns, command: str) -> bool               # excludedCommands matching (Claude's shapes)
def level_config(level: str | None, mode="default") -> SandboxConfig   # level only, no settings files
def status() -> SandboxStatus   # cached; ok = sandboxed by default; .available = bubblewrap works; .enabled
def available() -> bool         # bubblewrap works here
```

`status().ok` still means "commands are sandboxed by default", not just "bubblewrap works". It now covers the sandbox being on as well as bubblewrap working. The existing `_must_ask`/`_looks_unsafe` treat `ok` as "this command is sandboxed", so with the sandbox off they keep asking. Use `status().available` or `available()` to check bubblewrap alone, and `config_for`/`runs_sandboxed` for the per-chat answer.

`excludedCommands` takes a command out of the sandbox only when the patterns cover every command in the line. These shapes stay inside even then, following Claude's list:
- `cd`/`pushd`/`popd`, `sudo`, `eval`, `xargs`, `unshare` (and `env`/`sh -c` wrappers);
- substitutions, subshells, `if`/`for`/`while` blocks, and redirections other than fd dups like `2>&1`;
- a leading `VAR=…` assignment, or a command name that comes from a variable;
- `git clone`/`init`/`worktree add|move`/`bundle create` into an absolute, `~` or `..` path.

## Hosts outside the allowed list, by permission mode

| Mode | Claude Code | pos |
| --- | --- | --- |
| Manual (`default`), `acceptEdits` | asks | **refused** with a 403 that names the host and the fix (`WebFetch(domain:host)` allow rule or `sandbox.network.allowedDomains`); says Claude Code would have asked |
| `auto` | the model names hosts in `allowed_domains`; the classifier reviews; unnamed hosts can be blocked | **refused** (403, allow ahead of time) |
| `plan` | connects if bypass is available, else asks | **refused** (403) |
| `dontAsk` | blocked | **refused** (403) |
| `bypassPermissions` | connects, no prompt | **connects** (any public host), unless `strictAllowlist` |
| any mode, denied host | blocked | **refused** (403 "denied host") |

## Not replicated, and why

- **Asking about a new host mid-command** (Manual/acceptEdits/plan): the proxy works below a running command, and pos's approval flow only works between tool calls. Instead the 403 says how to allow the host, and the model is told to pass that on.
- **auto mode's per-command `allowed_domains` parameter + classifier review:** needs a tool parameter and the classifier. That belongs to the permission engine (agent.py), not built here.
- **Unsandboxed retry (`dangerouslyDisableSandbox`):** pos's `execute` tool has no such parameter. `SandboxConfig.allow_unsandboxed` is there for the permission engine to use when it adds one.
- **Reads:** Claude lets sandboxed commands read most of the home folder and hides a credential list. pos keeps its stricter default: all of `/home` is hidden apart from the working folder(s), toolchains and skills. Changing that would weaken the existing protection, and the brief said "as today".
- **Allowed-domain entries that are IP literals or `localhost`:** dropped with a warning. In pos the sandbox's localhost is its own, and this machine is `host.pos.internal`, opened by `POS_SANDBOX_PORTS`. Private and loopback addresses are still refused for every host.
- **Permission-rule path forms:** `Read(...)`/`Edit(...)` paths are read as `//abs`, `~/…`, `/x` or `x` (relative to the working folder). Claude reads `/x` relative to the settings file. Only literal paths, or paths ending in `/**`, are used. Other globs are skipped.
- **Not read yet:** `sandbox.credentials.envVars`/`preset`, `filesystem.allowRead`/`ask`/`disabled`, `network.allowLocalBinding`/`httpProxyPort`/`socksProxyPort`/`tlsTerminate`, `allowManagedDomainsOnly` and managed settings. Commands already get a curated environment without pos's API keys.
- **Untrusted-folder approximation:** a non-tracked `settings.local.json` in an untrusted folder also loses its capability keys (`excludedCommands`, `autoAllowBashIfSandboxed`, `allowWrite`). Only the merged view is available, apart from user settings.
- **Domain fronting:** as in Claude Code, the proxy checks host names (CONNECT target / absolute URL), not TLS SNI.
- **Frontend:** this branch doesn't change the UI. `/tools` now returns what the on/off switch on `fix/claude-modes-frontend` expects.

## Notes for the permission-engine owner

- `build_agent` now calls `sandbox.config_for(folder, trusted=, mode=permission_mode, chat_level=sandbox_level)` once. It passes the result to `SandboxedShellBackend(config=...)`, `NetworkHintMiddleware`, `_tmp_route` and the prompt. The permission logic should use the same object, via `runs_sandboxed(cfg, command)` and `cfg.auto_allow`.
- Until then, `_must_ask`/`_looks_unsafe` keep using `status().ok`, the global default. Two cases are imperfect:
  - A chat that turns the sandbox on while the default is off still asks for every command. That's safe.
  - When the default is on, a chat set to `off`, or a command in `excludedCommands`, runs unsandboxed without the extra approval. `excludedCommands` is empty unless the user configures it.
- Tests: `tests/conftest.py` now points `CLAUDE_CONFIG_DIR` and `POS_SETTINGS_FILE` at an empty temporary folder, so the developer's real settings never leak in. It also sets `POS_SANDBOX=on`, because most tests exercise the sandbox. `tests/test_sandbox_config.py` covers the default-off cases.
