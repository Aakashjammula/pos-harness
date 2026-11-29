#!/usr/bin/env python3
"""Create an .xlsx from a Markdown spec, recalculate it, check every formula. One line out.

  make.py spec.md out.xlsx
  make.py - out.xlsx <<'EOF'      # spec on stdin
  ## Sales
  format: B:C #,##0
  | Month | Revenue | Cost |
  |---|---|---|
  | Jan | 1200 | 800 |
  | **Total** | =SUM(B2:B2) | =SUM(C2:C2) |
  EOF

Each `## Name` is a sheet; its first table row is the bold, frozen header.
Cells: =formula, **bold**, 'text, 12.5%, $1,200, 2026-01-31, TRUE. `from: data.csv` loads rows
before the table. Prints `ok: ...` (exit 0) or `errors: ...` + `fix:` lines (exit 1).
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sheetspec as sp  # noqa: E402


def build(sections, out):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    names = [s["name"] for s in sections]
    if len({n.lower() for n in names}) != len(names):
        raise sp.SpecError("duplicate sheet name")
    for s in sections:
        wb.create_sheet(s["name"])
    for s in sections:
        ws = wb[s["name"]]
        formats = []
        for item in s["items"]:
            kind = item[0]
            if kind == "from":
                rows = sp.read_delimited(item[1])
                sp.write_table(ws, rows, ws.max_row + 1 if ws.max_row > 1 or ws["A1"].value else 1,
                               1, names, header=ws["A1"].value is None)
            elif kind == "table":
                rows, at = item[1], item[2]
                if at:
                    m = sp.ADDR.match(at)
                    top, left = int(m.group(2)), sp.col_index(m.group(1))
                else:
                    top, left = (ws.max_row + 1 if ws["A1"].value is not None else 1), 1
                sp.write_table(ws, rows, top, left, names, header=top == 1 or bool(at))
            elif kind == "cell":
                sp.write_cells(ws, item[1], item[2], names)
            elif kind == "format":
                formats.append(item[1:])
        for target, fmt in formats:
            sp.apply_format(ws, target, fmt)
        if ws["A1"].value is not None and ws.max_row > 1:
            ws.freeze_panes = "A2"
        sp.autosize(ws)
    wb.save(out)


def main():
    if len(sys.argv) != 3 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if len(sys.argv) == 2 else 2
    out = Path(sys.argv[2])
    if out.suffix.lower() != ".xlsx":
        print("error: output must end in .xlsx")
        return 2
    try:
        sections = sp.parse(sp.load_spec(sys.argv[1]))
        out.parent.mkdir(parents=True, exist_ok=True)
        build(sections, out)
    except (sp.SpecError, OSError) as e:
        print(f"error: {e}")
        return 2
    return sp.finish(out, "ok")


if __name__ == "__main__":
    sys.exit(main())
