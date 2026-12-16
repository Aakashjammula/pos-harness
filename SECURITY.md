# Security policy

pos runs an AI agent on your machine, so security reports are taken
seriously.

## Reporting a vulnerability

**Please don't open a public issue.** Report it privately through GitHub:
[Report a vulnerability](https://github.com/Aakashjammula/pos-harness/security/advisories/new).

Include what you found, how to reproduce it, and its impact (for example: the
agent escaping the sandbox, reading secrets, or approving its own actions).
You'll get a reply as soon as possible, and credit in the release notes if
you'd like it.

## Supported versions

Security fixes go into the latest release only. Update with `git pull && uv sync`.

## How pos protects you

- On Linux and in Docker, shell commands run in a bubblewrap sandbox: only the
  open folder is writable, no network by default, home folder and secrets
  hidden. Run natively on Windows there is no sandbox, so every shell command
  asks first.
- File tools can't reach outside the open folder or read secret files.
- Risky actions ask first (except in Full auto, which you turn on yourself);
  files that run later outside the sandbox always ask.
- A folder's own hooks and allow rules are used only once you trust the folder.
- The local API needs a per-install token and refuses other websites' requests.
