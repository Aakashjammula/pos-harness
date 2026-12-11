# Roadmap

pos is **stable** today (v0.6). The focus now is making what exists better,
then adding features people ask for. Have an idea? [Open a feature
request](https://github.com/Aakashjammula/pos-harness/issues/new/choose).

## Now — keep improving the current version

- **Quality** — fix rough edges found in daily use; more tests around the
  agent loop, plan mode and the sandbox.
- **Small optimizations** — fewer tokens per request, faster replies, and
  better behaviour from small local models (4B–9B).
- **Skills** — improve the built-in skills and add more, tested on small
  local models.

## Next — more helpful features

- **Lifecycle hooks** — `PreToolUse`, `PostToolUse`, `SessionStart`, and `Stop` hooks (e.g., auto-lint after edits, deterministic guardrails, turn-complete notifications).
- **Headless CLI (`pos -p`)** — scriptable non-interactive runs, stdin piping (`git diff | pos -p`), `--output-format json`, and `--resume`.
- **Background shell / dev server runner** — run dev servers and watchers in the background with live log tailing and stop controls.
- **Granular persistent permission rules** — allow/deny command patterns (e.g., `Allow(Bash(pytest *))`, `Deny(Bash(rm -rf *))`).
- **Custom slash commands & `/review`** — file-based `.pos/commands/*.md` with `$ARGUMENTS`, plus a built-in `/review` diff workflow and unified `/rewind` timeline.
- **Evals & insights** — session friction signals and cached local-model facet analysis to spot where the harness can improve.
- **`/rc` (idea)** — remote control: drive a pos running at home from another device.

## Later

Bigger ideas gathered from issues and real use. Nothing here is promised;
the roadmap changes as pos does.
