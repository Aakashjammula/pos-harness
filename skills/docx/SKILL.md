---
name: docx
description: Word documents (.docx/.doc/.odt) - write from Markdown, read as Markdown, convert to PDF; tracked changes and comments via reference.md.
source: pos (original, written from library documentation)
---

# Word documents
`S` = `<Skill folder>/scripts` (path printed below). Each command prints one short line (or the text).

| Task | Command |
|---|---|
| New document (memo, report, letter) | write `doc.md`, then `python S/make.py doc.md out.docx` |
| New document + PDF copy | `python S/make.py doc.md out.docx --pdf` |
| ...in a company/house style | `python S/make.py doc.md out.docx --template ref.docx` |
| Read .docx/.doc/.odt | `python S/read.py in.docx` (`--full` for everything) |
| Convert (docx/doc/odt <-> pdf/docx/odt) | `python S/convert.py in.docx --to pdf` |

doc.md (front matter optional; `\pagebreak` on its own line = new page):
The `<...>` parts are placeholders; headings, text and tables come from the user's request.
```markdown
---
title: <Title>
author: <Author>
---
# <Heading>
<Paragraph with **bold** and *italic*.>
- <point>
  - <sub-point>

| <Column> | <Column> |
|---|---:|
| <cell> | <cell> |

![<caption>](<image.png>){width=60%}
```

- Options: run the command with `-h`. Never read the scripts' source.
- Write the whole document in one doc.md and run make.py once; its summary line is the check.
- Leave a blank line before and after tables and images. Save outputs in the user's folder.
- Editing an existing document: never rebuild it with make.py; see reference.md.
- **In-place edits vs. tracked changes:** use `redline.py` (tracked changes) ONLY when the user asks for tracked changes, redlines, or review markup; for normal in-place edits ("replace X with Y", "add a section"), edit directly with `python-docx` so plain paragraph text reflects the changes.
- Never render pages to images; check with read.py (text) and the PDF page count.
- **Editing an existing document, tracked changes, comments or a house template: read `skill("docx", file="reference.md")` first.**
