#!/usr/bin/env python3
"""Check formula TEXT for problems LibreOffice/Excel will choke on. Run before recalc.py.

Finds:
  - dynamic-array / modern functions that must not be used (XLOOKUP, FILTER, UNIQUE, ...)
  - newer functions missing the required _xlfn. prefix (TEXTJOIN, CONCAT, IFS, ...)
  - references to sheets that do not exist
  - sheet names with spaces/symbols used without 'single quotes'
  - lowercase function names (LibreOffice writes unparseable formulas back in lowercase)
--fix adds missing _xlfn. prefixes and quotes, then saves the file (other issues need a human).
Prints JSON. Exit 0 always when the file could be read; check "issue_count".
"""
import argparse
import json
import re
import sys
from pathlib import Path

AVOID = {"XLOOKUP", "XMATCH", "SORT", "SORTBY", "FILTER", "UNIQUE", "SEQUENCE",
         "RANDARRAY", "LET", "LAMBDA", "MAP", "REDUCE", "SCAN", "BYROW", "BYCOL",
         "MAKEARRAY", "TEXTSPLIT", "TEXTBEFORE", "TEXTAFTER", "VSTACK", "HSTACK",
         "TOCOL", "TOROW", "WRAPROWS", "WRAPCOLS", "TAKE", "DROP", "CHOOSECOLS",
         "CHOOSEROWS", "EXPAND", "GROUPBY", "PIVOTBY"}
NEED_PREFIX = {"TEXTJOIN", "CONCAT", "IFS", "SWITCH", "MAXIFS", "MINIFS", "IFNA",
               "XOR", "DAYS", "ISOWEEKNUM", "STDEV.S", "STDEV.P", "VAR.S", "VAR.P",
               "FORECAST.LINEAR", "CEILING.MATH", "FLOOR.MATH", "NORM.DIST", "NORM.INV",
               "PERCENTILE.INC", "PERCENTILE.EXC", "QUARTILE.INC", "RANK.EQ", "MODE.SNGL"}

STRING = re.compile(r'"(?:[^"]|"")*"')
FUNC = re.compile(r"(?<![\w.])((?:_xlfn\.|_xlws\.)?[A-Za-z][A-Za-z0-9.]*)\s*\(")
QUOTED_REF = re.compile(r"'((?:[^']|'')+)'!")
BARE_REF = re.compile(r"(?<!['\w.\]])([A-Za-z_À-￿][\w.À-￿]*)!")


def needs_quotes(name):
    return not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name)


def check(formula, sheets):
    issues = []
    body = STRING.sub('""', formula)
    for m in FUNC.finditer(body):
        raw = m.group(1)
        name = re.sub(r"^_xl(fn|ws)\.", "", raw, flags=re.I).upper()
        if name in AVOID:
            issues.append(f"{name}() not supported reliably; compute in Python or use "
                          "INDEX/MATCH, SUMIFS, etc.")
        elif name in NEED_PREFIX and not raw.lower().startswith("_xlfn."):
            issues.append(f"{name}() must be written as _xlfn.{name}()")
        elif raw != raw.upper() and not raw.lower().startswith(("_xlfn.", "_xlws.")):
            issues.append(f"lowercase function {raw}(): misspelt or unknown? (LibreOffice lowercases what it cannot parse)")
    lower = {s.lower() for s in sheets}
    for m in QUOTED_REF.finditer(body):
        n = m.group(1).replace("''", "'")
        if not n.startswith("[") and n.lower() not in lower:
            issues.append(f"sheet '{n}' does not exist")
    for m in BARE_REF.finditer(body):
        n = m.group(1)
        if n.lower() not in lower:
            # maybe the tail of an unquoted name with spaces, e.g. =My Sheet!A1
            hit = [s for s in sheets if needs_quotes(s) and body.find(s + "!") >= 0]
            if hit:
                issues.append(f"sheet name {hit[0]!r} must be quoted: '{hit[0]}'!")
            else:
                issues.append(f"sheet {n!r} does not exist")
    return sorted(set(issues))


def fix(formula, sheets):
    parts = re.split(r'("(?:[^"]|"")*")', formula)
    for i in range(0, len(parts), 2):
        p = parts[i]
        p = re.sub(r"(?<![\w.])(" + "|".join(re.escape(n) for n in sorted(NEED_PREFIX, key=len, reverse=True))
                   + r")\s*\(", lambda m: "_xlfn." + m.group(1).upper() + "(", p, flags=re.I)
        for s in sorted(sheets, key=len, reverse=True):
            if needs_quotes(s):
                p = re.sub(r"(?<!')" + re.escape(s) + "!", "'" + s.replace("'", "''") + "'!", p)
        parts[i] = p
    return "".join(parts).replace("_xlfn._xlfn.", "_xlfn.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workbook")
    ap.add_argument("--fix", action="store_true", help="auto-fix prefixes/quotes and save")
    a = ap.parse_args()
    path = Path(a.workbook)
    if not path.is_file():
        print(json.dumps({"error": f"file not found: {path}"}))
        return 1
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, keep_vba=path.suffix.lower() == ".xlsm")
    except Exception as e:
        print(json.dumps({"error": f"cannot open workbook: {e}"}))
        return 1

    sheets = wb.sheetnames
    issues, fixed, count = [], 0, 0
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                f = c.value
                if not (isinstance(f, str) and f.startswith("=")):
                    continue
                count += 1
                if a.fix:
                    nf = fix(f, sheets)
                    if nf != f:
                        c.value, f = nf, nf
                        fixed += 1
                for msg in check(f, sheets):
                    issues.append({"cell": f"{ws.title}!{c.coordinate}", "formula": f,
                                   "issue": msg})
    if a.fix and fixed:
        wb.save(path)
    print(json.dumps({"formula_count": count, "issue_count": len(issues),
                      "fixed": fixed}, ensure_ascii=False))
    for i in issues[:200]:
        print(json.dumps(i, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
