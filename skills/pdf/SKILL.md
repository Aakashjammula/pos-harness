---
name: pdf
description: Any PDF task - extract text/tables to Markdown, OCR scans, fill forms, merge/split/rotate, create a PDF from Markdown.
source: pos (original, written from library documentation)
---

# PDF

Everything is one script: `python <Skill folder>/scripts/pdf.py <command> ...`
(below, `pdf.py` means that full path). It writes the result to a file and prints
one summary line. Write outputs into the open folder, never into the skill folder.

| Task | Command (one call is enough) |
|---|---|
| Text + tables -> Markdown | `pdf.py to-md in.pdf -o out.md [--pages 1-3]` |
| Plain text only | `pdf.py text in.pdf -o out.txt [--pages 2-]` |
| Tables only | `pdf.py tables in.pdf -o t.md` (or `.csv` / `.xlsx` / `.json`) |
| Scanned PDF (OCR) | `pdf.py ocr in.pdf -o out.txt` (`-o out.pdf` = searchable PDF) |
| Fill a form | `pdf.py fields form.pdf`, then `pdf.py fill form.pdf -o filled.pdf name="Jane" agree=yes` |
| Merge / split / rotate | `pdf.py merge a.pdf b.pdf:1-3 -o m.pdf` / `split in.pdf -o parts/` / `rotate in.pdf -o r.pdf --degrees 90` |
| New PDF from Markdown | `pdf.py create report.md -o report.pdf` |
| What is this PDF? | `pdf.py info in.pdf` |

Rules:
- `to-md` already finds tables (with or without ruled lines): one call; don't also run `tables`.
- Options: `pdf.py <command> -h`. Never read the scripts' source.
- Do not read the output file back unless you need its content; the summary line says what was written.
- `to-md` and `text` OCR pages that have no text by themselves; a separate `ocr` call is rarely needed.
- `fill` takes a values.json/.yaml or `field=value` pairs; checkboxes take yes/no. It checks every value and writes nothing on error.
- Add `--print` to also show the content; `--password PW` for encrypted files.
- **Form with no fillable fields (`fields` finds none), crop, watermark, lock/unlock, shrink, embedded images or Office->PDF: read `skill("pdf", file="reference.md")` first.**
