# xlsx skill - reference

Read only what you need. `S` = `<skill folder>/scripts`. Every script has `--help`.

## Spec format (make.py / edit.py)

```
## Sheet Name            one section per sheet (no heading = first sheet / "Sheet1")
format: B:C #,##0        number format for columns B..C (rows 2+), or a range: D2:D9 0.0%
from: data.csv           load csv/tsv rows (header first); following tables are appended
at: D1                   place the NEXT table with its top-left cell here
| h1 | h2 |             table; first row bold + frozen when it starts at row 1 or at:
|---|---|
| v | =A2*2 |
B3: 1500                 single cell
D2:D9: =B{r}/C{r}        range; {r} becomes each cell's row number
```

Cell text: `=...` formula (TEXTJOIN etc. get `_xlfn.` and sheet names get quotes
automatically), `**x**` bold, `'x` forced text, `12.5%` -> 0.125 as percent,
`$1,200.50` currency (also EUR/GBP/INR/JPY symbols), `1,200` number with separators,
`2026-01-31` date, `TRUE`/`FALSE`, empty = blank, `\|` literal pipe.
Other lines (prose, `# headings`) are ignored with a warning.

Tables without `at:` go to row 1 of an empty sheet, else below the last used row.
Columns are auto-sized. Formula rows must point at the right rows: header is row 1,
so a 6-row table's data is rows 2-7.

## Output

```
ok: sales.xlsx - 1 sheet, 8 rows, 2 formulas, 0 errors
values: B8=8480, C8=5710            last 6 formula results (spot-check here)
errors: ... 1 error                 exit 1
fix: Sales!E2 #DIV/0! (=B2/0)       cell, error, formula
warn: ...                           unsupported function, lowercase (unknown) function, ignored lines
note: N error cells were already in the file   (edit.py: not caused by this edit)
```

`(NOT recalculated: ...)` means LibreOffice was missing or failed: values are empty
until it runs. edit.py refuses workbooks with external links that would break; `--force`
only if the user agrees. edit.py `-o new.xlsx` keeps the original. `.xlsm` macros are kept.

## Building-block scripts (when the main commands are not enough)

| Need | Command |
|---|---|
| Formulas AND values with addresses, number formats, colours | `python S/cells.py book.xlsx --sheet M --range A1:H40` |
| Input cells marked by colour | `python S/cells.py book.xlsx --inputs` |
| All formulas | `python S/cells.py book.xlsx --formulas-only` |
| Sheet as csv/json/md, header not on row 1 | `python S/read_sheet.py f.xlsx --header-row auto --format csv` |
| Full JSON summary | `python S/inspect_xlsx.py book.xlsx` |
| Formula text check / auto-fix | `python S/lint_formulas.py book.xlsx [--fix]` |
| Recalculate a file you wrote yourself, JSON error report | `python S/recalc.py book.xlsx` |
| Add a csv as a sheet | `python S/convert.py data.csv book.xlsx --sheet-name Raw --into-existing` |
| Every sheet to csv | `python S/convert.py book.xlsx outdir/ --all-sheets` |
| LibreOffice for anything else (pdf ...) | `python S/soffice_run.py --convert-to pdf --outdir out book.xlsx` |

For styling beyond bold/number formats (colours, fills, comments, merged cells, charts),
write openpyxl code yourself, then run `python S/recalc.py file.xlsx` once.

## Rules

- Derived numbers are formulas. Python-computed values only for raw inputs or for
  sorted / filtered / de-duplicated lists (do those in pandas, then `from:` a csv).
- Avoid XLOOKUP, XMATCH, FILTER, UNIQUE, SORT, SEQUENCE, LET, LAMBDA.
- Sheet names with spaces need quotes in formulas: `='Q1 Sales'!B2` (auto-added).
- `[1]Sheet!A1` means another FILE (external link), not a sheet here.
- When editing, change only input cells; leave existing formulas alone; the file's own
  style beats every rule here. Never add sample rows to a file you were asked to edit.
- Every hard-coded number gets a note of its source (comment or next-cell note).
- Templates for others: a short legend of editable cells and one realistic sample row.

## openpyxl traps (own code)

- openpyxl never computes formulas; values stay empty until recalc.
- `load_workbook(path, data_only=True)` has no formulas: NEVER save a workbook opened that way.
- `.xlsm`: `keep_vba=True`. Merged range: write only the top-left cell.
- After recalc, a lowercase formula (`=nosuchfn(1)`) is one LibreOffice could not parse.
- An error you think was already there: check the ORIGINAL file with `cells.py`.

## Financial model defaults (unless the user or the file says otherwise)

- Font colour: blue = typed inputs, black = formulas, green = links to other sheets,
  red = links to other files. Yellow fill = key assumptions.
- Each assumption in its own labelled cell; formulas use `$B$3`, never the constant.
- Same formula pattern across every period column.
- Formats: currency `#,##0;(#,##0);"-"` (unit in header, "Revenue ($m)"),
  percent `0.0%;(0.0%);"-"`, multiples `0.0"x"`. Years as text (`'2026`).

```python
from openpyxl.styles import Font, PatternFill
from openpyxl.comments import Comment
c = ws["B3"]; c.value = 0.05
c.font = Font(name="Arial", color="0000FF")
c.fill = PatternFill("solid", fgColor="FFFF00")
c.number_format = '0.0%;(0.0%);"-"'
c.comment = Comment("Source: provided by user", "pos")
```
