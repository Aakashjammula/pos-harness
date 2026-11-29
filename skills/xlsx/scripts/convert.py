#!/usr/bin/env python3
"""Convert between csv, tsv and xlsx (format chosen by file extension).

Examples:
  convert.py data.csv out.xlsx --sheet-name Data
  convert.py data.csv book.xlsx --sheet-name Raw --into-existing   # add/replace one sheet
  convert.py book.xlsx out.csv --sheet Sales
  convert.py book.xlsx outdir/ --all-sheets                        # one csv per sheet
  convert.py data.tsv data.csv

Values only: formulas in an xlsx source are exported as their cached results.
"""
import _paths  # noqa: E402  -- /file means the open folder's file
_paths.fix_argv()

import argparse
import json
import re
import sys
from pathlib import Path

TEXT = {".csv": ",", ".tsv": "\t", ".txt": "\t"}
BOOK = {".xlsx", ".xlsm"}


def fail(msg):
    print(json.dumps({"error": msg}))
    return 1


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("dst", help="output file, or a directory with --all-sheets")
    ap.add_argument("--sheet", help="sheet to read from an xlsx source (default: first)")
    ap.add_argument("--all-sheets", action="store_true", help="xlsx -> one csv per sheet")
    ap.add_argument("--sheet-name", default="Sheet1", help="sheet name when writing xlsx")
    ap.add_argument("--into-existing", action="store_true",
                    help="write the sheet into an existing xlsx, keeping its other sheets")
    ap.add_argument("--header-row", type=int, default=1,
                    help="1-based header row in the source (default 1; 0 = no header)")
    a = ap.parse_args()

    import pandas as pd
    src, dst = Path(a.src), Path(a.dst)
    if not src.is_file():
        return fail(f"file not found: {src}")
    sext, dext = src.suffix.lower(), dst.suffix.lower()
    header = None if a.header_row == 0 else a.header_row - 1

    try:
        if sext in TEXT:
            frames = {a.sheet_name: pd.read_csv(src, sep=TEXT[sext], header=header,
                                                encoding="utf-8-sig", keep_default_na=False,
                                                na_values=[""])}
        elif sext in BOOK:
            want = None if a.all_sheets else (a.sheet or 0)
            got = pd.read_excel(src, sheet_name=want, header=header, engine="openpyxl",
                                dtype=object, keep_default_na=False, na_values=[""])
            frames = got if isinstance(got, dict) else {a.sheet or "Sheet1": got}
        else:
            return fail(f"unsupported source type {sext}")
    except ValueError as e:
        return fail(f"cannot read {src}: {e}")
    except Exception as e:
        return fail(f"cannot read {src}: {e}")

    if a.all_sheets:
        dst.mkdir(parents=True, exist_ok=True)
        for name, df in frames.items():
            safe = re.sub(r"[^\w.-]+", "_", str(name)) or "sheet"
            p = dst / f"{safe}.csv"
            df.to_csv(p, index=False, header=header is not None)
            print(f"wrote {p} ({len(df)} rows)")
        return 0

    df = next(iter(frames.values()))
    if dext in TEXT:
        df.to_csv(dst, sep=TEXT[dext], index=False, header=header is not None)
    elif dext in BOOK:
        if len(a.sheet_name) > 31 or re.search(r"[\[\]:*?/\\]", a.sheet_name):
            return fail("sheet name must be <=31 chars and not contain []:*?/\\")
        if a.into_existing and dst.exists():
            with pd.ExcelWriter(dst, engine="openpyxl", mode="a",
                                if_sheet_exists="replace") as w:
                df.to_excel(w, sheet_name=a.sheet_name, index=False, header=header is not None)
        else:
            df.to_excel(dst, sheet_name=a.sheet_name, index=False, header=header is not None,
                        engine="openpyxl")
    else:
        return fail(f"unsupported output type {dext or '(none)'}; use .csv .tsv .xlsx")
    print(f"wrote {dst} ({len(df)} rows x {len(df.columns)} cols)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
