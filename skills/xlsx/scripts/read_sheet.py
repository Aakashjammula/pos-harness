#!/usr/bin/env python3
"""Read a sheet (or a range of it) as a table and print CSV, JSON or Markdown.

Values are the cached results of formulas. If the file was just written by openpyxl,
run recalc.py first or formula cells will be empty.

Examples:
  read_sheet.py book.xlsx                         # first sheet, CSV to stdout
  read_sheet.py book.xlsx --sheet Sales --format json --rows 20
  read_sheet.py book.xlsx --range B3:F50 --header-row auto
  read_sheet.py data.csv --format md              # csv/tsv work too
"""
import argparse
import json
import sys
from pathlib import Path


def detect_header(rows):
    """First row (0-based) among the first 30 where >=60% of the widest row is filled
    and most filled cells are text."""
    width = max((sum(v not in (None, "") for v in r) for r in rows[:30]), default=0)
    for i, r in enumerate(rows[:30]):
        filled = [v for v in r if v not in (None, "")]
        if width and len(filled) >= 0.6 * width and \
                sum(isinstance(v, str) for v in filled) >= 0.6 * len(filled):
            return i
    return 0


def num(v):
    """CSV text -> int/float when it looks numeric, None when empty."""
    if v == "":
        return None
    try:
        return int(v) if v.lstrip("-").isdigit() else float(v) if v.strip() else v
    except ValueError:
        return v


def load_rows(path, sheet, rng):
    ext = path.suffix.lower()
    if ext in (".csv", ".tsv", ".txt"):
        import csv
        sep = "\t" if ext == ".tsv" else ","
        with open(path, newline="", encoding="utf-8-sig") as f:
            return [[num(v) for v in r] for r in csv.reader(f, delimiter=sep)], None
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=rng is None)
    name = sheet or wb.sheetnames[0]
    if name not in wb.sheetnames:
        raise SystemExit(json.dumps({"error": f"no sheet {name!r}; sheets are {wb.sheetnames}"}))
    ws = wb[name]
    if rng:
        cells = ws[rng]
        if not isinstance(cells, tuple):
            cells = ((cells,),)
        elif cells and not isinstance(cells[0], tuple):
            cells = (cells,)
        rows = [[c.value for c in r] for r in cells]
    else:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    return rows, name


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help=".xlsx/.xlsm/.csv/.tsv")
    ap.add_argument("--sheet", help="sheet name (default: first sheet)")
    ap.add_argument("--range", help="cell range like A1:F30")
    ap.add_argument("--header-row", default="1",
                    help="1-based header row inside the data, 'auto' to detect, or 'none'")
    ap.add_argument("--rows", type=int, help="max data rows to output")
    ap.add_argument("--format", choices=["csv", "json", "md"], default="csv")
    ap.add_argument("--out", help="write to this file instead of stdout")
    a = ap.parse_args()

    path = Path(a.file)
    if not path.is_file():
        print(json.dumps({"error": f"file not found: {path}"}))
        return 1
    try:
        rows, _ = load_rows(path, a.sheet, a.range)
    except SystemExit as e:
        print(e.code)
        return 1
    except Exception as e:
        print(json.dumps({"error": f"cannot read {path}: {e}"}))
        return 1

    # drop fully empty rows and trailing empty columns
    rows = [r for r in rows if any(v not in (None, "") for v in r)]
    if not rows:
        print(json.dumps({"error": "no data found"}))
        return 1
    width = max(max((i + 1 for i, v in enumerate(r) if v not in (None, "")), default=0)
                for r in rows)
    rows = [list(r[:width]) + [None] * (width - len(r[:width])) for r in rows]

    import pandas as pd
    if a.header_row == "none":
        from openpyxl.utils import get_column_letter
        df = pd.DataFrame(rows, columns=[get_column_letter(i + 1) for i in range(width)],
                          dtype=object)
    else:
        h = detect_header(rows) if a.header_row == "auto" else int(a.header_row) - 1
        if not 0 <= h < len(rows):
            print(json.dumps({"error": f"header row {a.header_row} is outside the data"}))
            return 1
        header, seen = [], {}
        for i, v in enumerate(rows[h]):
            name = str(v).strip() if v not in (None, "") else f"col{i + 1}"
            seen[name] = seen.get(name, 0) + 1
            header.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
        df = pd.DataFrame(rows[h + 1:], columns=header, dtype=object)
    if a.rows is not None:
        df = df.head(a.rows)

    if a.format == "csv":
        text = df.to_csv(index=False)
    elif a.format == "json":
        recs = json.loads(df.to_json(orient="records", date_format="iso"))
        text = "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n]\n"
    else:
        cols = [str(c) for c in df.columns]
        lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for r in df.itertuples(index=False):
            lines.append("| " + " | ".join("" if v is None or v != v else str(v) for v in r) + " |")
        text = "\n".join(lines) + "\n"

    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {len(df)} rows x {len(df.columns)} cols to {a.out}")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
