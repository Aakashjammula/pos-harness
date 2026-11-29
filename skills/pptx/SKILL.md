---
name: pptx
description: Make, read, check or edit PowerPoint decks (.pptx/.potx). Build a whole deck from simple Markdown in one command.
source: pos (original, written from library documentation)
---

# PowerPoint decks

`S` = this skill's `scripts/` folder. Run with the project's Python. Each command prints a few lines.

| Task | Command |
|---|---|
| New deck from notes | write `deck.md`, then `python S/make.py deck.md out.pptx` |
| Same, in a company template | `python S/make.py deck.md out.pptx --template brand.pptx` |
| Read a deck (as Markdown) | `python S/read.py deck.pptx` (`--full` for everything) |
| Check a deck (text only) | `python S/check.py deck.pptx` |
| Edit slides / fill a template / convert | see `reference.md` |

Format (the `<...>` parts are placeholders; the content comes from the user):
```markdown
# <Deck title>
<subtitle line>
## <Slide title>
- <point>
  - <sub-point>
- **<key term>** <point>
> <speaker note>
## <Slide title>
![<caption>](<image.png>)
```
Also: `### A` + `### B` = two columns, `| a | b |` rows = table slide, `---` before a `##` = section divider.

- Options: run the command with `-h`. Never read the scripts' source.
- One idea per slide: 3-6 bullets, ~12 words each. Split dense slides rather than shrink them.
- Every `warn:` line from make.py is a real problem: fix deck.md and run make.py again.
- Charts: save a PNG first (e.g. matplotlib), then `![caption](chart.png)`.
- Put details in `> notes`, not on the slide.

**Company template, editing an existing deck, or replacing text in one: read `skill("pptx", file="reference.md")` first.**
Also there: JSON outlines, stats slides, rendering.
