# Contributing to pos

Thanks for wanting to help. pos is maintained by one person, so contributions
follow a simple rule: **talk first, code second.** It keeps your time from
going into a change that can't be merged, and keeps review manageable.

## The short version

1. **Open an issue** — a bug report or a feature request (templates provided).
2. **Ask to work on it** — comment on the issue with how you'd approach it.
3. **Wait for approval** — the maintainer agrees on the approach and **assigns
   the issue to you**. The assignment is your go-ahead.
4. **Open a pull request** that links the assigned issue (`Fixes #123`).

Pull requests without an issue assigned to their author are **closed
automatically** by a GitHub Action. That isn't personal — it's the only way a
small project stays reviewable.

**Exception:** typo and documentation-only fixes (changes to `*.md` files or
`docs/`) can go straight to a pull request.

## Reporting bugs

Use the **Bug report** template. Include:

- what you did, what you expected, and what happened instead;
- your OS, how you run pos (from a clone, `uvx`, Docker), and the model and
  provider (e.g. `lmstudio:spark-x2.6-4b`, Azure, OpenAI);
- the error text or a screenshot, and the Trace view if it's about the agent.

Please validate a bug yourself before filing it — reports produced by
automated code scanners with no real-world reproduction will be closed.

**Security problems:** do *not* open a public issue. See
[SECURITY.md](SECURITY.md).

## Suggesting features

Use the **Feature request** template. Say what problem it solves for you; a
use case is worth more than a proposed implementation. See
[ROADMAP.md](ROADMAP.md) for what's already planned.

## AI-assisted contributions

Using AI tools is fine. You are responsible for every line: you must have read
it, run it, and tested it yourself. Low-effort, unreviewed AI-generated issues
or pull requests are closed without discussion.

## Once your issue is assigned

### Set up

```bash
git clone https://github.com/<you>/pos-harness && cd pos-harness
uv sync                       # Python dependencies
cd frontend && npm install    # UI dependencies (only if you change the UI)
```

See [docs/USAGE.md](docs/USAGE.md) for running pos and configuring a model.

### Make the change

- **Tests first.** Add a test that fails without your change, then make it
  pass. Run the whole suite before pushing:
  ```bash
  .venv/bin/python -m pytest -q tests
  ```
- **UI changes:** `cd frontend && npx tsc --noEmit && npm run lint`, then
  `npm run build:app` (the built UI in `src/pos/static/` is committed).
- Keep changes focused: one issue, one pull request. No drive-by refactors.
- Match the style around you; comments say *why*, not *what*.

### Commit

Sign off every commit (the [Developer Certificate of Origin](https://developercertificate.org/)):

```bash
git commit -s -m "fix: what changed, in plain words"
```

The sign-off certifies you wrote the change (or have the right to submit it)
under the project's license.

### Pull request

- Link the assigned issue: `Fixes #123`.
- Describe what changed and how you tested it; screenshots for UI changes.
- Keep CI green. The maintainer may ask for changes before merging.

## License

pos is licensed under the [Apache License 2.0](LICENSE). By contributing, you
agree that your contributions are licensed under the same terms (Apache 2.0,
section 5).
