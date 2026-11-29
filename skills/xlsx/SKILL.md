---
name: xlsx
description: Use when the deliverable is a spreadsheet file (.xlsx, .xlsm, .csv) - creating, reading, editing or converting one, or recalculating formulas and fixing errors.
source: pos (original, written from library documentation)
---

# Spreadsheets

`S` = `<skill folder>/scripts`. Each command does the whole job (write, recalculate with
LibreOffice, check every formula) and prints 1-3 lines. Write outputs in the open folder.

| Task | One command |
|---|---|
| Create a workbook | `python S/make.py - out.xlsx <<'EOF'` + spec + `EOF` |
| Look inside a workbook / csv | `python S/read.py book.xlsx [--sheet S] [--range A1:F30] [--full]` |
| Change cells, add columns/rows/sheets | `python S/edit.py book.xlsx - <<'EOF'` + spec + `EOF` |
| csv/tsv <-> xlsx | `python S/convert.py in.csv out.xlsx` (or `book.xlsx out.csv --sheet S`) |

Spec (`## Sheet`, then a Markdown table; first row = bold header). The `<...>` parts are
placeholders: use exactly the sheet names, columns and rows the user asked for.

```
## <Sheet>
format: B:B $#,##0
| <Label column> | <Value column> |
|---|---|
| <row> | 1200 |
| <row> | 1350 |
| **Total** | =SUM(B2:B3) |
```
Money: `format:` a currency format as above, or write cells as `$1,200`.

edit.py also takes cell lines: `B3: 1500`, `D2:D7: =B{r}-C{r}` ({r} = row number).
Cells: `=formula`, `**bold**`, `12.5%`, `$1,200`, `2026-01-31`, `'2026` (text).

- Options: run the command with `-h`. Never read the scripts' source.
- `ok:` means done: do not re-read or re-check the file. `errors:` lists cell, error, formula: fix those cells with one edit.py call.
- Totals and derived numbers are formulas, not numbers computed in Python.
- Guard divisions: `=IF(B2=0,0,A2/B2)`. No XLOOKUP/FILTER/UNIQUE/LET: use INDEX/MATCH, SUMIFS.
- Follow the user's sheet names, headers and layout exactly; when editing, touch only what was asked.

**Financial model, budget, forecast or styled report: read `skill("xlsx", file="reference.md")` first.**
Also there: macros, external links, building-block scripts.
