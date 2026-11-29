# pptx skill: reference

`S` = this skill's `scripts/` folder. Every script has `--help` and exits 1 on failure.
For a new deck, `make.py` (see SKILL.md) is almost always enough. Read on only when it is not.

## make.py details

- `# Title` + the next plain line(s) = title slide and subtitle. `>` lines before the first `##` = its notes.
- `## Title` starts a slide. Bullets: `-`, `*`, `+` or `1.`; indent 2+ spaces per level (max 4 levels).
  Plain lines become bullets too. `**bold**` works inside bullets and table cells.
- `![caption](path)`: image only -> full image slide with caption; with bullets -> text left, image right.
  Paths are relative to deck.md. Missing image = warning, the slide is still made.
- Exactly two `### Heading` blocks -> two columns. One or 3+ become bold lines in the bullet list.
- `| a | b |` rows -> table slide (first row = header, `|---|` rows ignored). More than ~10 rows: split.
- `---` then `## Title` (+ optional plain line) -> dark section divider. A `##` with no content
  and no `---` before it still becomes a divider, with an "empty slide" warning.
- Text starts at 28 pt (sparse) or 24 pt and shrinks to 14 pt to fit; titles 36 pt (title slide 48).
  Below that it warns: split the slide.
- `--theme 14342B/F2A541` = dark/accent colours. Palettes: `1B2A41/E4572E` navy-coral (default),
  `14342B/F2A541` forest-gold, `2D1E2F/F7B267` plum-apricot, `0F3D3E/5FB49C` teal-mint.
- `--template brand.pptx`: its slides are dropped, its layouts, fonts and colours are used;
  text only shrinks when it would overflow the template's box.
- `--size 4:3` for old projectors. `-` as the input reads Markdown from stdin.

## JSON outlines (build_deck.py): stats cards, exact template layouts

`python S/build_deck.py outline.json out.pptx [--template T.pptx]`
```json
{"theme": {"dark": "1B2A41", "accent": "E4572E", "font": "Arial"},
 "slides": [
  {"type": "title", "title": "Q3 Review", "subtitle": "Sales, Oct 2026", "notes": "..."},
  {"type": "bullets", "title": "Highlights", "bullets": ["Point", ["sub point"]], "image": "c.png"},
  {"type": "two_column", "title": "A vs B", "left_heading": "A", "left": ["..."],
   "right_heading": "B", "right": ["..."]},
  {"type": "stats", "title": "In numbers", "stats": [{"value": "42%", "label": "growth"}]},
  {"type": "table", "title": "Budget", "rows": [["Item", "Cost"], ["Panels", "$120k"]]},
  {"type": "image", "title": "Photo", "image": "site.jpg", "caption": "North gate"},
  {"type": "section", "title": "Part 2"},
  {"layout": "Exact Layout Name", "placeholders": {"0": "Title", "1": ["a", "b"]}}
 ]}
```
Layout names and placeholder idx numbers: `python S/inventory.py T.pptx --layouts-only`.

## Editing an existing deck or template

| Task | Command |
|---|---|
| Layouts, shapes, positions (JSON) | `python S/inventory.py deck.pptx` (`--layouts-only`, `--slides 2-4`) |
| Fill `{{placeholders}}` / change words | `python S/replace_text.py in.pptx out.pptx --set "{{client}}=Acme"` (`--map v.json`, `--notes`) |
| Duplicate / delete / reorder | `python S/edit_slides.py deck.pptx duplicate 3` / `delete 2,5` / `move 6 --to 2` |
| Pick and order template slides | `python S/edit_slides.py tmpl.pptx keep 1,4,4,7 -o out.pptx` |
| Rewrite one text box | `python S/edit_slides.py deck.pptx set-text 3 --shape "Title 1" --text "New"` |
| Bullets into a box | `... set-text 3 --shape 5 --bullets '["one", ["sub"], "two"]'` |
| Remove an unused shape | `python S/edit_slides.py deck.pptx delete-shape 3 --shape 7` |
| Speaker notes | `python S/edit_slides.py deck.pptx notes 3 --text "Say this"` |
| Hide / add a slide | `edit_slides.py deck.pptx hide 4` / `add --layout "Title and Content" --after 3` |
| Legacy .ppt -> .pptx, deck -> PDF | `python S/convert.py old.ppt` / `python S/convert.py deck.pptx --to pdf` |

Order: structure first (keep/duplicate/delete/move), then text, then `check.py`.
Slide numbers are 1-based and change after delete/move (`edit_slides.py deck.pptx list`).
Without `-o`, edit_slides.py overwrites its input: work on a copy. Save as .potx to keep a template.
A duplicated slide shares charts with the original (a warning says so); images are fine.

## check.py

Text only. Errors: broken package (bad XML, missing parts, duplicate ids). Warnings: text overflow
(an estimate), shapes off the slide, empty slides, empty placeholders, leftover text
(lorem ipsum, xxxx, TODO, `{{...}}`), fonts under 10 pt, overlapping text boxes.
`--json` for structured output, `--strict` to fail on warnings. make.py already runs these checks.

## Rendering slides to PNG (only for models that can view images)

`python S/render.py deck.pptx out/` -> `out/deck-01.png` ... (`--slides 3,5`, `--grid` contact
sheet, `--dpi 60` for smaller files). Needs LibreOffice (`soffice`) and `pdftoppm`.
Images cost many tokens: render only when the text checks are not enough, and only changed slides.
Grid thumbnails make text look smaller than it is; open a single slide to judge sizes.
