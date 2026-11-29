# docx reference (advanced building blocks)

`S` = `<Skill folder>/scripts`. Every script has `--help` and exits 1 with a clear message on error.
Common tasks (write from Markdown, read, convert) are in SKILL.md; this file is for the rest.

## Commands

| Task | Command |
|---|---|
| Read with revisions shown | `python S/read.py in.docx --track-changes all` |
| Read as plain text / to a file | `python S/read.py in.docx --format text` / `-o out.md` |
| Fine-grained new document (JSON) | `python S/create_docx.py spec.json out.docx [--template t.docx]` |
| Change text, tracked (redline) | `python S/redline.py in.docx out.docx --author "Name" --edits edits.json` |
| Quick tracked replace | `python S/redline.py in.docx out.docx --author "Name" --replace "old" "new"` |
| Accept all changes (clean copy) | `python S/accept_changes.py in.docx clean.docx` |
| Reject all changes | `python S/accept_changes.py in.docx out.docx --reject` |
| Add a comment | `python S/comment.py in.docx out.docx --anchor "exact text" --text "..." --author "Name"` |
| Reply to comment N | `python S/comment.py in.docx out.docx --reply-to N --text "..." --author "Name"` |
| Raw XML edit | `python S/pack.py unpack in.docx work/` -> edit `work/word/document.xml` -> `python S/pack.py pack work/ out.docx` |
| Text not found / split runs | `python S/merge_runs.py in.docx -o merged.docx` |
| Check before delivering | `python S/validate.py out.docx --original in.docx` |
| Other formats | `python S/convert.py in.docx --to odt` (or doc, rtf, txt, html, md) |

## make.py details

- Front matter keys: `title subtitle author date toc` (toc: true adds a table of contents).
- Page break: a line `\pagebreak`, `\newpage` or `---pagebreak---`.
- Image size: `![Caption](img.png){width=50%}` or `{width=3in}`; paths are relative to the .md file.
- `--template ref.docx` (or .dotx) takes fonts, heading styles, margins, header/footer
  from that file; its body text is not copied. Without it, a clean Calibri style is used
  and tables get light grid lines with a bold header row.
- `--engine python-docx` forces the fallback (used automatically when pandoc is missing).
- `-` as the input reads Markdown from stdin.

## create_docx.py spec (JSON)

```json
{"page": {"size": "letter", "orientation": "portrait", "margin_in": 1},
 "font": {"name": "Calibri", "size": 11},
 "header": "ACME", "footer": "Confidential", "page_numbers": true,
 "blocks": [
  {"type": "title", "text": "Report"},
  {"type": "toc"},
  {"type": "heading", "text": "Intro", "level": 1},
  {"type": "paragraph", "text": "Plain text.", "align": "justify"},
  {"type": "paragraph", "runs": [{"text": "Bold ", "bold": true}, {"text": "site", "link": "https://x.org"}]},
  {"type": "bullets", "items": ["one", {"text": "nested", "level": 2}]},
  {"type": "numbered", "items": ["first", "second"]},
  {"type": "table", "rows": [["Name", "Qty"], ["Pens", "4"]], "widths_in": [3, 1]},
  {"type": "image", "path": "chart.png", "width_in": 5, "caption": "Figure 1"},
  {"type": "hr"}, {"type": "page_break"}]}
```
Run options: `bold italic underline size font color`. Size `a4` or `letter`.
`--template base.docx` reuses that file's styles. Each `numbered` block restarts at 1.

## redline.py edits (JSON list, applied in order)

```json
[{"replace": "30 days", "with": "45 days"},
 {"delete": "unless agreed otherwise"},
 {"insert": " (revised)", "after": "Section 2"},
 {"insert": "Note: ", "before": "Payment"},
 {"delete_paragraph": "text inside the paragraph"},
 {"insert_paragraph": "New paragraph.", "after": "text in the paragraph before"},
 {"replace": "Acme", "with": "Acme Ltd", "all": true}]
```
Add `"occurrence": N` (0-based) to pick a later match. Text is matched on what
the reader sees. If an edit fails, nothing is written.

## Rules for editing existing documents

1. Existing document: never rebuild it with make.py/create_docx.py - that loses formatting.
   Use redline.py / comment.py, or unpack and edit the XML.
2. Asked to "suggest", "mark up", "redline" or "track" changes: use redline.py
   with the user's name as `--author`. Otherwise plain edits are fine.
3. Only change the exact words that change. Replace "30 days" with "45 days",
   not the whole sentence.
4. Never edit text inside someone else's `<w:ins>`/`<w:del>` by hand. redline.py
   handles it (a deletion nested in their insertion rejects it).
5. After any edit run `validate.py out.docx --original in.docx` (add
   `--author "Name"` if the original already had revisions). Fix every ERROR.
   "text changed outside tracked revisions" means an untracked edit slipped in.
6. Then read the result back with read.py to confirm the words are right.
7. Raw XML editing: edit `word/document.xml` as text; do not pretty-print it.
   Text is in `<w:t>`; deleted text must be `<w:delText>` inside `<w:del>`;
   `<w:t>` with leading/trailing spaces needs `xml:space="preserve"`
   (`validate.py work/ --fix` adds it). Every `<w:ins>`/`<w:del>` needs unique
   `w:id`, `w:author`, `w:date` (e.g. `2026-01-31T12:00:00Z`).
8. A phrase that is visible but "not found" is split across runs: run merge_runs.py first.
9. .doc files: convert to .docx first. .dotx/.docm read fine.
10. pandoc's accept view may not join paragraphs whose mark was deleted;
    accept_changes.py does (like Word). Trust accept_changes.py for clean copies.
11. LibreOffice runs headless with a throwaway profile; if it times out, retry
    with `--timeout 300`. `accept_changes.py --engine soffice` uses LibreOffice instead.
